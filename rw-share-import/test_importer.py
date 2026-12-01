import os
import tempfile
import time
import unittest
from pathlib import Path

from importer import Config, State, run_once, sha12


class FakeRW:
    def __init__(self):
        self.names, self.name_size = set(), set()
        self.uploaded = []

    def image_index(self):
        return set(self.names), set(self.name_size)

    def resolve_group_id(self, value):
        return value or "1"

    def resolve_user_id(self, value):
        return value

    def quick_scan(self, path, upload_name, group_id, paid_by=""):
        self.uploaded.append((path.name, upload_name, group_id))


class ImporterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.share = root / "share"
        self.share.mkdir()
        self.cfg = Config({"RW_API_KEY": "x", "SHARE_DIR": str(self.share),
                           "STATE_FILE": str(root / "state.json"), "UPLOAD_PAUSE_SECONDS": "0",
                           "MAX_UPLOADS_PER_RUN": "2", "MIN_FILE_AGE_SECONDS": "60"})
        self.rw = FakeRW()
        self.state = State(self.cfg.state_file)
        self.now = time.time()

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, name, data=b"%PDF-1.4 receipt", age=600):
        p = self.share / name
        p.write_bytes(data)
        t = self.now - age
        os.utime(p, (t, t))
        return p

    def run_(self, now=None):
        return run_once(self.cfg, self.rw, self.state, now=now or self.now, sleep=lambda s: None)

    def test_uploads_new_file_with_hash_prefix(self):
        p = self.add("receipt.pdf")
        st = self.run_()
        self.assertEqual(st["uploaded"], 1)
        self.assertEqual(self.rw.uploaded, [("receipt.pdf", f"{sha12(p)}_receipt.pdf", "1")])
        self.assertTrue(p.exists())

    def test_skips_fresh_and_unsupported_files(self):
        self.add("new.jpg", age=10)
        self.add("notes.txt")
        self.add("desktop.ini")
        self.assertEqual(self.run_()["found"], 0)
        self.assertEqual(self.rw.uploaded, [])

    def test_existing_in_rw_is_deleted_without_upload(self):
        p = self.add("old.jpg", b"jpgdata")
        self.rw.name_size.add(("old.jpg", 7))
        st = self.run_()
        self.assertEqual(st["imported"], 1)
        self.assertEqual(self.rw.uploaded, [])
        self.assertFalse(p.exists())

    def test_same_name_different_size_is_not_a_match(self):
        self.add("IMG_0001.jpg", b"new photo")
        self.rw.name_size.add(("IMG_0001.jpg", 123))
        self.assertEqual(self.run_()["uploaded"], 1)

    def test_verify_then_delete(self):
        p = self.add("a.pdf")
        self.run_()
        # next pass happens before VERIFY_AFTER: wait, do not re-upload
        st = self.run_(now=self.now + 10 * 60)
        self.assertEqual(st["waiting"], 1)
        self.assertEqual(len(self.rw.uploaded), 1)
        # the receipt now exists in Receipt Wrangler
        self.rw.names.add(f"{sha12(p)}_a.pdf")
        st = self.run_(now=self.now + 60 * 60)
        self.assertEqual(st["imported"], 1)
        self.assertFalse(p.exists())
        self.assertEqual(self.state.data["files"], {})

    def test_retries_then_gives_up(self):
        p = self.add("bad.pdf")
        t = self.now
        for _ in range(3):
            self.run_(now=t)
            t += 61 * 60
        self.assertEqual(len(self.rw.uploaded), 3)
        st = self.run_(now=t)
        self.assertEqual(st["gave_up"], 1)
        self.assertEqual(len(self.rw.uploaded), 3)
        self.assertTrue(p.exists())

    def test_upload_limit_per_run(self):
        for i in range(4):
            self.add(f"r{i}.pdf", f"%PDF {i}".encode())
        st = self.run_()
        self.assertEqual(st["uploaded"], 2)
        self.assertEqual(st["waiting"], 2)

    def test_state_survives_restart(self):
        self.add("a.pdf")
        self.run_()
        again = State(self.cfg.state_file)
        self.assertEqual(len(again.data["files"]), 1)

    def test_dry_run_changes_nothing(self):
        self.cfg.dry_run = True
        p = self.add("a.pdf")
        self.rw.name_size.add(("x.pdf", 1))
        self.run_()
        self.assertEqual(self.rw.uploaded, [])
        self.assertTrue(p.exists())
        self.assertFalse(self.cfg.state_file.exists())


if __name__ == "__main__":
    unittest.main()
