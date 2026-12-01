"""
rw-share-import: imports receipt files from a watched folder into Receipt Wrangler.

Every INTERVAL_MINUTES minutes the service:
  1. scans the folder for images and PDFs (top level only);
  2. checks whether each file already exists in Receipt Wrangler, either by the
     stored file name (<hash>_<original name>) or by original name + size;
  3. deletes the file from the folder if it is already imported;
  4. otherwise uploads it via Quick Scan (at most MAX_UPLOADS_PER_RUN per pass,
     with UPLOAD_PAUSE_SECONDS between files to stay within AI provider rate limits);
  5. on a later pass (no earlier than VERIFY_AFTER_MINUTES) verifies that the
     receipt was created. If it was, the file is deleted; if not, the upload is
     retried up to MAX_ATTEMPTS times, after which the file is left in place and
     a warning is logged.

Upload progress is stored in state/state.json. The state file is safe to delete:
the presence of a receipt is always verified against Receipt Wrangler.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path

import requests

log = logging.getLogger("rw-share-import")

EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".pdf"}


# ---------------------------------------------------------------- configuration
class Config:
    def __init__(self, env: dict | None = None):
        e = env if env is not None else os.environ
        self.rw_url = e.get("RW_URL", "http://host.docker.internal:8080").rstrip("/")
        self.rw_api_key = e.get("RW_API_KEY", "").strip()
        self.group_id = e.get("RW_GROUP_ID", "").strip()          # empty = first regular group
        self.paid_by_user_id = e.get("RW_PAID_BY_USER_ID", "").strip()  # empty = group default
        self.status = e.get("RW_STATUS", "OPEN").strip().upper()
        self.share_dir = Path(e.get("SHARE_DIR", "/share"))
        self.state_file = Path(e.get("STATE_FILE", "/app/state/state.json"))
        self.interval = int(e.get("INTERVAL_MINUTES", "60"))
        self.verify_after = int(e.get("VERIFY_AFTER_MINUTES", "30"))
        self.min_file_age = int(e.get("MIN_FILE_AGE_SECONDS", "120"))
        self.max_uploads = int(e.get("MAX_UPLOADS_PER_RUN", "5"))
        self.upload_pause = int(e.get("UPLOAD_PAUSE_SECONDS", "20"))
        self.max_attempts = int(e.get("MAX_ATTEMPTS", "3"))
        self.delete_files = e.get("DELETE_AFTER_IMPORT", "true").lower() in ("1", "true", "yes")
        self.dry_run = e.get("DRY_RUN", "false").lower() in ("1", "true", "yes")

    def validate(self) -> list[str]:
        return [] if self.rw_api_key else ["RW_API_KEY"]


# ---------------------------------------------------------------- state
class State:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict = {"files": {}}
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
                self.data.setdefault("files", {})
            except (OSError, json.JSONDecodeError) as exc:
                log.warning("Could not read %s (%s); starting with an empty state", path, exc)

    def get(self, key: str) -> dict:
        return self.data["files"].setdefault(key, {})

    def drop(self, key: str) -> None:
        self.data["files"].pop(key, None)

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
        self.auth = {"Authorization": cfg.rw_api_key}

    def groups(self) -> list[dict]:
        r = self.s.get(f"{self.cfg.rw_url}/api/group/", headers=self.auth, timeout=30)
        r.raise_for_status()
        return [g for g in r.json() if not g.get("isAllGroup")]

    def receipts(self, group_id) -> list[dict]:
        body = {"page": 1, "pageSize": -1, "orderBy": "date", "sortDirection": "asc",
                "fullReceipts": True, "filter": {}}
        r = self.s.post(f"{self.cfg.rw_url}/api/receipt/group/{group_id}",
                        headers={**self.auth, "Content-Type": "application/json"}, json=body, timeout=120)
        r.raise_for_status()
        return r.json().get("data") or []

    def image_index(self) -> tuple[set[str], set[tuple[str, int]]]:
        """Collect image file names across all receipts as a set of names and a set of (name, size) pairs."""
        names: set[str] = set()
        name_size: set[tuple[str, int]] = set()
        for g in self.groups():
            for rc in self.receipts(g["id"]):
                for f in rc.get("imageFiles") or []:
                    n = f.get("name") or ""
                    names.add(n)
                    name_size.add((n, int(f.get("size") or 0)))
        return names, name_size

    def default_group_id(self) -> str:
        groups = self.groups()
        if not groups:
            raise RuntimeError("No groups found in Receipt Wrangler")
        return str(groups[0]["id"])

    def resolve_group_id(self, value: str) -> str:
        """Empty -> first group; numeric -> used as is; otherwise look the group up by name."""
        if not value:
            return self.default_group_id()
        if value.isdigit():
            return value
        for g in self.groups():
            if (g.get("name") or "").strip().lower() == value.lower():
                return str(g["id"])
        raise RuntimeError(f"Group '{value}' not found (RW_GROUP_ID)")

    def resolve_user_id(self, value: str) -> str:
        """Empty -> group default; numeric -> used as is; otherwise look the user up by username or display name."""
        if not value or value.isdigit():
            return value
        r = self.s.get(f"{self.cfg.rw_url}/api/user", headers=self.auth, timeout=30)
        r.raise_for_status()
        for u in r.json():
            if value.lower() in ((u.get("username") or "").lower(), (u.get("displayName") or "").lower()):
                return str(u["id"])
        raise RuntimeError(f"User '{value}' not found (RW_PAID_BY_USER_ID)")

    def quick_scan(self, path: Path, upload_name: str, group_id: str, paid_by: str = "") -> None:
        data = {
            "groupIds": group_id,
            "statuses": self.cfg.status,
            "paidByUserIds": paid_by,  # empty = group default
        }
        with path.open("rb") as fh:
            files = {"files": (upload_name, fh, "application/octet-stream")}
            r = self.s.post(f"{self.cfg.rw_url}/api/receipt/quickScan",
                            headers=self.auth, data=data, files=files, timeout=300)
        if r.status_code >= 400:
            raise RuntimeError(f"Quick Scan {r.status_code}: {r.text[:300]}")


# ---------------------------------------------------------------- import logic
def sha12(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def candidate_files(cfg: Config, now: float) -> list[Path]:
    out = []
    for p in sorted(cfg.share_dir.iterdir()):
        if not p.is_file() or p.name.startswith((".", "~")):
            continue
        if p.suffix.lower() not in EXTENSIONS:
            continue
        if now - p.stat().st_mtime < cfg.min_file_age:
            continue  # the file may still be copying or syncing
        out.append(p)
    return out


def remove(cfg: Config, path: Path) -> bool:
    if not cfg.delete_files:
        return False
    if cfg.dry_run:
        log.info("[DRY RUN] would delete %s", path.name)
        return True
    try:
        path.unlink()
        return True
    except OSError as exc:
        log.error("Failed to delete %s: %s", path.name, exc)
        return False


def run_once(cfg: Config, rw: ReceiptWrangler, state: State, now: float | None = None,
             sleep=time.sleep) -> dict:
    now = time.time() if now is None else now
    stats = {"found": 0, "uploaded": 0, "imported": 0, "waiting": 0, "gave_up": 0, "errors": 0}

    files = candidate_files(cfg, now)
    if not files:
        return stats

    names, name_size = rw.image_index()
    group_id = rw.resolve_group_id(cfg.group_id)
    paid_by = rw.resolve_user_id(cfg.paid_by_user_id)
    uploads_left = cfg.max_uploads
    seen_keys = set()

    for path in files:
        stats["found"] += 1
        try:
            key = sha12(path)
        except OSError as exc:
            log.error("Failed to read %s: %s", path.name, exc)
            stats["errors"] += 1
            continue
        seen_keys.add(key)
        upload_name = f"{key}_{path.name}"
        entry = state.get(key)

        in_rw = upload_name in names or (path.name, path.stat().st_size) in name_size
        if in_rw:
            log.info("%s is already in Receipt Wrangler%s", path.name,
                     "; deleting from folder" if cfg.delete_files else "")
            if remove(cfg, path) or not cfg.delete_files:
                state.drop(key)
                stats["imported"] += 1
            continue

        last = entry.get("last_upload", 0)
        attempts = entry.get("attempts", 0)
        if last and now - last < cfg.verify_after * 60:
            stats["waiting"] += 1
            continue
        if attempts >= cfg.max_attempts:
            log.warning("%s: receipt still missing after %s attempts; leaving the file in place. "
                        "Check System Tasks in Receipt Wrangler.", path.name, attempts)
            stats["gave_up"] += 1
            continue
        if uploads_left <= 0:
            stats["waiting"] += 1
            continue

        if attempts:
            log.info("%s: receipt not found after attempt %s; re-uploading", path.name, attempts)
        if stats["uploaded"]:
            sleep(cfg.upload_pause)
        try:
            if cfg.dry_run:
                log.info("[DRY RUN] would upload %s to group %s", path.name, group_id)
            else:
                rw.quick_scan(path, upload_name, group_id, paid_by)
                log.info("%s uploaded via Quick Scan (group %s)", path.name, group_id)
            entry.update({"name": path.name, "upload_name": upload_name,
                          "attempts": attempts + 1, "last_upload": now})
            stats["uploaded"] += 1
            uploads_left -= 1
        except (RuntimeError, requests.RequestException) as exc:
            log.error("%s: upload failed: %s", path.name, exc)
            stats["errors"] += 1

    # drop state entries for files that are no longer in the folder
    for key in list(state.data["files"]):
        if key not in seen_keys:
            state.drop(key)
    if not cfg.dry_run:
        state.save()
    return stats


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    cfg = Config()
    missing = cfg.validate()
    if missing:
        log.error("Missing required variables: %s (see .env)", ", ".join(missing))
        return 2
    if not cfg.share_dir.is_dir():
        log.error("Folder %s not found; check the volumes in docker-compose.yml", cfg.share_dir)
        return 2

    rw, state = ReceiptWrangler(cfg), State(cfg.state_file)
    once = "--once" in sys.argv
    log.info("Starting: %s -> %s, every %s min%s", cfg.share_dir, cfg.rw_url, cfg.interval,
             " (DRY RUN)" if cfg.dry_run else "")
    while True:
        try:
            st = run_once(cfg, rw, state)
            if st["found"]:
                log.info("Pass complete: found %(found)s, uploaded %(uploaded)s, imported %(imported)s, "
                         "waiting %(waiting)s, gave up %(gave_up)s, errors %(errors)s", st)
        except requests.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else "?"
            hint = " (check RW_API_KEY; Read/Write scope is required)" if code in (401, 403) else ""
            log.error("Receipt Wrangler returned HTTP %s%s", code, hint)
        except requests.RequestException as exc:
            log.error("Receipt Wrangler is unreachable (%s): %s", cfg.rw_url, exc)
        except RuntimeError as exc:
            log.error("%s", exc)
        except Exception as exc:  # keep the service running on unexpected errors
            log.exception("Unexpected error: %s", exc)
        if once:
            return 0
        time.sleep(cfg.interval * 60)


if __name__ == "__main__":
    sys.exit(main())
