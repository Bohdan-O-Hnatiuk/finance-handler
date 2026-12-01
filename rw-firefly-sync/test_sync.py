import json, tempfile, unittest
from pathlib import Path
import sync

class Resp:
    def __init__(self, code=200, data=None):
        self.status_code, self._data, self.text = code, data, json.dumps(data)
    def json(self): return self._data
    def raise_for_status(self):
        if self.status_code >= 400:
            import requests; raise requests.HTTPError(response=self)

class FakeRW:
    def __init__(self, receipts): self.receipts = receipts
    def get(self, url, **kw):
        assert kw["headers"]["Authorization"] == "v1.a.b.c"
        return Resp(200, [{"id": 1, "isAllGroup": False}, {"id": 99, "isAllGroup": True}])
    def post(self, url, **kw):
        assert url.endswith("/api/receipt/group/1"), url
        return Resp(200, {"data": self.receipts, "totalCount": len(self.receipts)})

class FakeFF:
    def __init__(self, existing=None):
        self.created, self.updated, self.existing, self.n = [], [], existing or {}, 100
    def get(self, url, **kw):
        if url.endswith("/api/v1/accounts"):
            return Resp(200, {"data": [{"attributes": {"name": "Card"}}], "meta": {"pagination": {"total_pages": 1}}})
        if url.endswith("/search/transactions"):
            q = kw["params"]["query"]
            for ext, ids in self.existing.items():
                if ext in q:
                    return Resp(200, {"data": [{"id": ids[0], "attributes": {"transactions": [{"external_id": ext, "transaction_journal_id": ids[1]}]}}]})
            return Resp(200, {"data": []})
        raise AssertionError(url)
    def post(self, url, **kw):
        self.n += 1; split = kw["json"]["transactions"][0]; self.created.append(split)
        return Resp(200, {"data": {"id": str(self.n), "attributes": {"transactions": [{"transaction_journal_id": str(self.n + 1000)}]}}})
    def put(self, url, **kw):
        self.updated.append((url, kw["json"])); return Resp(200, {})

def rc(i, amount, status="OPEN", updated="t1", cats=("Groceries",), tags=("Discount",), date="2026-11-03T00:00:00Z"):
    return {"id": i, "name": "Netto", "amount": amount, "date": date, "status": status, "updatedAt": updated,
            "categories": [{"name": c} for c in cats], "tags": [{"name": t} for t in tags]}

class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = sync.Config({"RW_API_KEY": "v1.a.b.c", "FIREFLY_TOKEN": "x", "FIREFLY_ASSET_ACCOUNT": "Card",
                                "STATE_FILE": str(Path(self.tmp.name) / "state.json")})
    def run_sync(self, receipts, ff):
        return sync.sync_once(self.cfg, sync.ReceiptWrangler(self.cfg, FakeRW(receipts)), sync.Firefly(self.cfg, ff), sync.State(self.cfg.state_file))

    def test_mapping_withdrawal(self):
        s = sync.receipt_to_split(rc(5, "123.5", cats=("Groceries", "Household")), self.cfg)
        self.assertEqual(s["type"], "withdrawal"); self.assertEqual(s["amount"], "123.50")
        self.assertEqual(s["source_name"], "Card"); self.assertEqual(s["destination_name"], "Netto")
        self.assertEqual(s["category_name"], "Groceries"); self.assertEqual(s["date"], "2026-11-03")
        self.assertEqual(s["tags"], ["Discount", "Household", "receipt-wrangler"]); self.assertEqual(s["external_id"], "rw-5")
    def test_mapping_refund_and_number_types(self):
        s = sync.receipt_to_split(rc(6, -49.95), self.cfg)
        self.assertEqual((s["type"], s["amount"], s["source_name"], s["destination_name"]), ("deposit", "49.95", "Netto", "Card"))
        self.assertIsNone(sync.receipt_to_split(rc(7, "0"), self.cfg))
        self.assertIsNone(sync.receipt_to_split(rc(8, "abc"), self.cfg))
    def test_create_then_idempotent_then_update(self):
        ff = FakeFF()
        st = self.run_sync([rc(1, "10"), rc(2, "20", status="DRAFT")], ff)
        self.assertEqual((st["created"], st["skipped"]), (1, 1)); self.assertEqual(len(ff.created), 1)
        st = self.run_sync([rc(1, "10")], ff)
        self.assertEqual((st["created"], st["unchanged"]), (0, 1))
        st = self.run_sync([rc(1, "15", updated="t2")], ff)
        self.assertEqual(st["updated"], 1)
        url, body = ff.updated[0]
        self.assertTrue(url.endswith("/api/v1/transactions/101")); self.assertEqual(body["transactions"][0]["transaction_journal_id"], "1101")
        self.assertEqual(body["transactions"][0]["amount"], "15.00")
    def test_lost_state_no_duplicate(self):
        ff = FakeFF(existing={"rw-1": ("55", "555")})
        st = self.run_sync([rc(1, "10")], ff)
        self.assertEqual(len(ff.created), 0); self.assertEqual(st["updated"], 1)  # linked to the existing transaction and refreshed its data
    def test_dry_run_creates_nothing(self):
        self.cfg.dry_run = True; ff = FakeFF()
        st = self.run_sync([rc(1, "10")], ff)
        self.assertEqual(st["created"], 1); self.assertEqual(ff.created, []); self.assertFalse(self.cfg.state_file.exists())
    def test_since_filter_and_preflight(self):
        self.cfg.since = "2026-11-05"; ff = FakeFF()
        st = self.run_sync([rc(1, "10")], ff); self.assertEqual(st["skipped"], 1)
        self.assertTrue(sync.preflight(self.cfg, sync.Firefly(self.cfg, ff)))
        self.cfg.ff_account = "Missing account"; self.assertFalse(sync.preflight(self.cfg, sync.Firefly(self.cfg, ff)))

class TCash(T):
    def test_cash_account(self):
        self.cfg.ff_cash_account = "Cash"
        s = sync.receipt_to_split(rc(9, "49.2", tags=("Bottle deposit", "Cash")), self.cfg)
        self.assertEqual(s["source_name"], "Cash")
        s = sync.receipt_to_split(rc(10, "49.2", tags=("Bottle deposit",)), self.cfg)
        self.assertEqual(s["source_name"], "Card")
        self.assertFalse(sync.preflight(self.cfg, sync.Firefly(self.cfg, FakeFF())))  # the fake Firefly has no 'Cash' account

if __name__ == "__main__": unittest.main(verbosity=2)
