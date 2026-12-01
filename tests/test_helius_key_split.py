"""Only the C1 follower uses helius.key; every other Helius user takes helius-research.key and stops on any follower 429
in helius-calls.jsonl (owner's rule, 2026-12-01). Temp files only; no network."""
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from research.copy import common as C


class KeySplit(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="keysplit-"))
        self.log = self.dir / "helius-calls.jsonl"
        (self.dir / "helius-research.key").write_text("research-key\n", encoding="utf-8")
        (self.dir / "helius.key").write_text("follower-key\n", encoding="utf-8")
        for name, val in (("FOLLOWER_CALLS", self.log), ("RESEARCH_KEY_FILE", self.dir / "helius-research.key"),
                          ("KEY_FILE", self.dir / "helius.key")):
            p = mock.patch.object(C, name, val)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, *rows):
        with open(self.log, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")

    def test_only_429s_at_or_after_t_count_and_a_short_log_keeps_its_first_line(self):
        self.assertFalse(C.follower_429_since(0))                               # no log
        self.write({"t": 100, "who": "follower", "method": "getTransaction", "status": "429"})
        self.assertTrue(C.follower_429_since(100))                              # the only line, not dropped
        self.assertFalse(C.follower_429_since(101))
        self.write({"t": 200, "status": "ok"}, {"t": 300, "status": "429"})
        self.assertTrue(C.follower_429_since(250))
        self.assertFalse(C.follower_429_since(301))

    def test_research_helius_uses_the_research_key_and_stops_on_a_new_follower_429(self):
        posted = []
        h = C.research_helius(1000, since=50, every=0)
        self.assertIn("research-key", h.url)
        self.assertNotIn("follower-key", h.url)
        h.post = lambda url, body: (posted.append(body["method"]), {"result": 1})[1]
        self.write({"t": 10, "status": "429"})                                  # before `since`: ignored
        self.assertEqual(h.rpc("getSlot", []), 1)
        self.write({"t": 60, "status": "429"})
        with self.assertRaises(C.FollowerBusy):
            h.rpc("getSlot", [])
        self.assertTrue(issubclass(C.FollowerBusy, C.CreditCap))                # callers stop as at their cap
        self.assertEqual(posted, ["getSlot"])                                   # no call after the 429

    def test_the_desk_rug_lookups_use_the_research_key_and_wait_on_the_call_log(self):
        from desk import memerug as RG
        now = time.time()
        with mock.patch.object(RG, "follower_429s", lambda now=None, path=None: 0),                 mock.patch.object(RG, "FOLLOWER_STATE", self.dir / "state.json"):
            self.assertIsNone(RG.blocked(now))
            self.write({"t": now - 30, "status": "429"})
            self.assertIn("C1 follower", RG.blocked(now))
        src = Path(RG.__file__).read_text(encoding="utf-8")
        self.assertIn("C.load_key(C.RESEARCH_KEY_FILE)", src)
        self.assertNotIn("C.Helius(C.load_key())", src)

    def test_p11_reads_wait_on_the_call_log(self):
        from desk import memeattention as AT
        now = time.time()
        p = mock.patch.object(AT, "FOLLOWER_CALLS", self.log)
        p.start()
        self.addCleanup(p.stop)
        self.assertFalse(AT.follower_busy(now))
        self.write({"t": now - 700, "status": "429"})                           # older than 10 min
        self.assertFalse(AT.follower_busy(now))
        self.write({"t": now - 30, "status": "429"})
        self.assertTrue(AT.follower_busy(now))

    def test_no_research_script_loads_the_follower_key(self):
        root = Path(C.__file__).resolve().parents[2]
        for rel in ("research/copy/discover.py", "research/copy2/scan.py", "research/copy2/follow2.py"):
            src = (root / rel).read_text(encoding="utf-8")
            self.assertNotIn("C.load_key()", src, rel)
            self.assertIn("C.research_helius(", src, rel)


if __name__ == "__main__":
    unittest.main()
