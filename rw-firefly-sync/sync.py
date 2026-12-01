"""
rw-firefly-sync: synchronises receipts from Receipt Wrangler into Firefly III.

Every SYNC_INTERVAL_MINUTES minutes the service:
  1. fetches receipts from all Receipt Wrangler groups (read-only API key);
  2. creates a Firefly III transaction for every new receipt;
  3. updates the existing transaction when a receipt was modified after the last sync.

The receipt -> transaction mapping is stored in state/state.json. Every Firefly
transaction also carries an external_id of the form rw-<id>, so no duplicates
are created even if the state file is lost.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests

log = logging.getLogger("rw-firefly-sync")


# ---------------------------------------------------------------- configuration
class Config:
    def __init__(self, env: dict | None = None):
        e = env if env is not None else os.environ
        self.rw_url = e.get("RW_URL", "http://host.docker.internal:8080").rstrip("/")
        self.rw_public_url = e.get("RW_PUBLIC_URL", "http://localhost:8080").rstrip("/")
        self.rw_api_key = e.get("RW_API_KEY", "").strip()
        self.ff_url = e.get("FIREFLY_URL", "http://host.docker.internal:8081").rstrip("/")
        self.ff_token = e.get("FIREFLY_TOKEN", "").strip()
        self.ff_account = e.get("FIREFLY_ASSET_ACCOUNT", "").strip()
        self.ff_cash_account = e.get("FIREFLY_CASH_ACCOUNT", "").strip()
        self.cash_tag = e.get("CASH_TAG", "Cash").strip()
        self.currency = e.get("CURRENCY", "DKK").strip()
        self.statuses = {s.strip().upper() for s in e.get("SYNC_STATUSES", "OPEN,RESOLVED").split(",") if s.strip()}
        self.since = e.get("SYNC_SINCE", "").strip()  # YYYY-MM-DD; empty = all receipts
        self.interval = int(e.get("SYNC_INTERVAL_MINUTES", "15"))
        self.extra_tag = e.get("FIREFLY_TAG", "receipt-wrangler").strip()
        self.state_file = Path(e.get("STATE_FILE", "/app/state/state.json"))
        self.dry_run = e.get("DRY_RUN", "false").lower() in ("1", "true", "yes")

    def validate(self) -> list[str]:
        missing = [n for n, v in (
            ("RW_API_KEY", self.rw_api_key),
            ("FIREFLY_TOKEN", self.ff_token),
            ("FIREFLY_ASSET_ACCOUNT", self.ff_account),
        ) if not v]
        return missing


# ---------------------------------------------------------------- state
class State:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict = {"receipts": {}}
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
                self.data.setdefault("receipts", {})
            except (OSError, json.JSONDecodeError) as exc:
                log.warning("Could not read %s (%s); starting with an empty state", path, exc)

    def get(self, receipt_id) -> dict | None:
        return self.data["receipts"].get(str(receipt_id))

    def put(self, receipt_id, entry: dict) -> None:
        self.data["receipts"][str(receipt_id)] = entry

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)


# ---------------------------------------------------------------- Receipt Wrangler
class ReceiptWrangler:
    def __init__(self, cfg: Config, session=None):
        self.cfg = cfg
        self.s = session or requests.Session()
        # Receipt Wrangler expects the raw API key, without a "Bearer" prefix
        self.headers = {"Authorization": cfg.rw_api_key, "Content-Type": "application/json"}

    def groups(self) -> list[dict]:
        r = self.s.get(f"{self.cfg.rw_url}/api/group/", headers=self.headers, timeout=30)
        r.raise_for_status()
        # The "All" group duplicates receipts from the other groups, so skip it
        return [g for g in r.json() if not g.get("isAllGroup")]

    def receipts(self, group_id) -> list[dict]:
        body = {"page": 1, "pageSize": -1, "orderBy": "date", "sortDirection": "asc",
                "fullReceipts": True, "filter": {}}
        r = self.s.post(f"{self.cfg.rw_url}/api/receipt/group/{group_id}",
                        headers=self.headers, json=body, timeout=60)
        r.raise_for_status()
        return r.json().get("data") or []

    def all_receipts(self) -> list[dict]:
        seen: dict = {}
        for g in self.groups():
            for rc in self.receipts(g["id"]):
                seen[rc["id"]] = rc
        return list(seen.values())


# ---------------------------------------------------------------- Firefly III
class Firefly:
    def __init__(self, cfg: Config, session=None):
        self.cfg = cfg
        self.s = session or requests.Session()
        self.headers = {
            "Authorization": f"Bearer {cfg.ff_token}",
            "Accept": "application/vnd.api+json",
            "Content-Type": "application/json",
        }

    def asset_account_names(self) -> list[str]:
        names, page = [], 1
        while True:
            r = self.s.get(f"{self.cfg.ff_url}/api/v1/accounts", headers=self.headers,
                           params={"type": "asset", "page": page}, timeout=30)
            r.raise_for_status()
            js = r.json()
            names += [a["attributes"]["name"] for a in js.get("data", [])]
            pag = js.get("meta", {}).get("pagination", {})
            if page >= pag.get("total_pages", 1):
                return names
            page += 1

    def find_by_external_id(self, external_id: str) -> dict | None:
        r = self.s.get(f"{self.cfg.ff_url}/api/v1/search/transactions", headers=self.headers,
                       params={"query": f'external_id_is:"{external_id}"'}, timeout=30)
        r.raise_for_status()
        for group in r.json().get("data", []):
            for split in group["attributes"]["transactions"]:
                if split.get("external_id") == external_id:
                    return {"group_id": group["id"], "journal_id": split["transaction_journal_id"]}
        return None

    def create(self, split: dict) -> dict:
        body = {"error_if_duplicate_hash": False, "apply_rules": True, "transactions": [split]}
        r = self.s.post(f"{self.cfg.ff_url}/api/v1/transactions", headers=self.headers, json=body, timeout=30)
        if r.status_code >= 400:
            raise RuntimeError(f"Firefly {r.status_code}: {r.text[:500]}")
        data = r.json()["data"]
        return {"group_id": data["id"],
                "journal_id": data["attributes"]["transactions"][0]["transaction_journal_id"]}

    def update(self, group_id, journal_id, split: dict) -> None:
        body = {"apply_rules": True, "transactions": [dict(split, transaction_journal_id=str(journal_id))]}
        r = self.s.put(f"{self.cfg.ff_url}/api/v1/transactions/{group_id}", headers=self.headers, json=body, timeout=30)
        if r.status_code >= 400:
            raise RuntimeError(f"Firefly {r.status_code}: {r.text[:500]}")


# ---------------------------------------------------------------- mapping
def to_decimal(value) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError):
        return None


def receipt_to_split(rc: dict, cfg: Config) -> dict | None:
    """Convert a Receipt Wrangler receipt into a single Firefly split. Returns None if the receipt is not usable."""
    amount = to_decimal(rc.get("amount"))
    date = (rc.get("date") or "")[:10]
    if amount is None or amount == 0 or len(date) != 10:
        return None

    store = (rc.get("name") or "").strip() or "Unknown merchant"
    categories = [c.get("name") for c in rc.get("categories") or [] if c.get("name")]
    tags = [t.get("name") for t in rc.get("tags") or [] if t.get("name")]
    # Firefly supports a single category per transaction; additional categories become tags
    tags += categories[1:]
    if cfg.extra_tag:
        tags.append(cfg.extra_tag)

    split = {
        "date": date,
        "amount": str(abs(amount).quantize(Decimal("0.01"))),
        "description": store,
        "currency_code": cfg.currency,
        "external_id": f"rw-{rc['id']}",
        "tags": list(dict.fromkeys(tags)),  # de-duplicate while preserving order
        "notes": f"Receipt Wrangler #{rc['id']}: {cfg.rw_public_url}/receipts/{rc['id']}/view",
    }
    if categories:
        split["category_name"] = categories[0]

    # Receipts tagged with CASH_TAG are booked against the cash account, if configured
    account = cfg.ff_account
    if cfg.ff_cash_account and cfg.cash_tag and cfg.cash_tag in tags:
        account = cfg.ff_cash_account

    if amount > 0:   # purchase: asset account -> merchant
        split.update(type="withdrawal", source_name=account, destination_name=store)
    else:            # refund: merchant -> asset account
        split.update(type="deposit", source_name=store, destination_name=account)
    return split


def should_sync(rc: dict, cfg: Config) -> bool:
    if cfg.statuses and (rc.get("status") or "").upper() not in cfg.statuses:
        return False
    if cfg.since and (rc.get("date") or "")[:10] < cfg.since:
        return False
    return True


# ---------------------------------------------------------------- sync pass
def sync_once(cfg: Config, rw: ReceiptWrangler, ff: Firefly, state: State) -> dict:
    stats = {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0, "errors": 0}
    for rc in sorted(rw.all_receipts(), key=lambda x: x.get("id", 0)):
        rid = rc.get("id")
        try:
            if not should_sync(rc, cfg):
                stats["skipped"] += 1
                continue
            split = receipt_to_split(rc, cfg)
            if split is None:
                log.warning("Receipt #%s skipped: missing amount or date", rid)
                stats["skipped"] += 1
                continue

            entry = state.get(rid)
            if entry is None:
                # The state file may have been lost: look the transaction up in Firefly first
                found = ff.find_by_external_id(split["external_id"])
                if found:
                    entry = dict(found, updated_at=None)
                    log.info("Receipt #%s already exists in Firefly (transaction %s); linking", rid, found["group_id"])

            if entry is None:
                if cfg.dry_run:
                    log.info("[DRY RUN] would create: %s %s %s %s", split["date"], split["description"], split["amount"], split.get("category_name", ""))
                    stats["created"] += 1
                    continue
                ids = ff.create(split)
                state.put(rid, dict(ids, updated_at=rc.get("updatedAt")))
                log.info("Created transaction %s: %s, %s %s, %s", ids["group_id"], split["description"], split["amount"], cfg.currency, split.get("category_name", "uncategorised"))
                stats["created"] += 1
            elif entry.get("updated_at") != rc.get("updatedAt"):
                if cfg.dry_run:
                    log.info("[DRY RUN] would update transaction %s for receipt #%s", entry["group_id"], rid)
                    stats["updated"] += 1
                    continue
                ff.update(entry["group_id"], entry["journal_id"], split)
                state.put(rid, dict(entry, updated_at=rc.get("updatedAt")))
                log.info("Updated transaction %s for receipt #%s", entry["group_id"], rid)
                stats["updated"] += 1
            else:
                stats["unchanged"] += 1
        except Exception as exc:  # a single faulty receipt must not abort the whole pass
            log.error("Receipt #%s: %s", rid, exc)
            stats["errors"] += 1
        finally:
            if not cfg.dry_run:
                state.save()
    return stats


def preflight(cfg: Config, ff: Firefly) -> bool:
    try:
        names = ff.asset_account_names()
    except Exception as exc:
        log.error("Cannot connect to Firefly III (%s): %s", cfg.ff_url, exc)
        return False
    ok = True
    for var, name in (("FIREFLY_ASSET_ACCOUNT", cfg.ff_account), ("FIREFLY_CASH_ACCOUNT", cfg.ff_cash_account)):
        if name and name not in names:
            log.error("Asset account '%s' not found in Firefly. Available: %s. Create the account or update %s.",
                      name, ", ".join(names) or "(none)", var)
            ok = False
    return ok


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    cfg = Config()
    missing = cfg.validate()
    if missing:
        log.error("Missing required variables: %s (see .env)", ", ".join(missing))
        return 2

    rw, ff, state = ReceiptWrangler(cfg), Firefly(cfg), State(cfg.state_file)
    once = "--once" in sys.argv
    log.info("Starting: %s -> %s, account '%s', every %s min%s", cfg.rw_url, cfg.ff_url, cfg.ff_account,
             cfg.interval, " (DRY RUN)" if cfg.dry_run else "")
    while True:
        if preflight(cfg, ff):
            try:
                stats = sync_once(cfg, rw, ff, state)
                log.info("Sync complete: created %(created)s, updated %(updated)s, unchanged %(unchanged)s, "
                         "skipped %(skipped)s, errors %(errors)s", stats)
            except requests.HTTPError as exc:
                code = exc.response.status_code if exc.response is not None else "?"
                hint = " (check RW_API_KEY)" if code in (401, 403) else ""
                log.error("Receipt Wrangler returned HTTP %s%s", code, hint)
            except requests.RequestException as exc:
                log.error("Receipt Wrangler is unreachable (%s): %s", cfg.rw_url, exc)
        if once:
            return 0
        time.sleep(cfg.interval * 60)


if __name__ == "__main__":
    sys.exit(main())
