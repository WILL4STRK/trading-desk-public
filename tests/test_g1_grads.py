"""G1 step 0 graduation watcher: parse, watch loop and report, offline."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from research.g1 import grads as G

MINT = "Mint1111111111111111111111111111111111pump"


def tx(ix="Migrate", err=None, inner=False, mints=(MINT, G.WSOL), t=1000):
    logs = ["Program %s invoke [1]" % G.PUMP]
    if inner:
        logs = ["Program Other111 invoke [1]"]
    logs += ["Program log: Instruction: %s" % ix, "Program %s success" % G.PUMP]
    bal = [{"mint": m, "accountIndex": i} for i, m in enumerate(mints)]
    return {"blockTime": t, "meta": {"err": err, "logMessages": logs, "preTokenBalances": [], "postTokenBalances": bal}}


class Parse(unittest.TestCase):
    def test_migrate_and_v2(self):
        self.assertEqual(G.graduation(tx()), (MINT, "Migrate"))
        self.assertEqual(G.graduation(tx("MigrateV2")), (MINT, "MigrateV2"))

    def test_not_a_graduation(self):
        self.assertIsNone(G.graduation(None))
        self.assertIsNone(G.graduation(tx(err={"x": 1})))               # a failed retry
        self.assertIsNone(G.graduation(tx("Buy")))
        self.assertIsNone(G.graduation(tx(inner=True)))                 # another program's "Migrate"
        self.assertIsNone(G.graduation(tx(mints=(MINT, "Other2222", G.WSOL))))   # two mints: unclear, skipped


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Watch(unittest.TestCase):
    def test_counts_only_new_successes_once_per_mint(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        clk = Clock()
        pages = [[{"signature": "old", "blockTime": 1}],                                   # start point, not counted
                 [{"signature": "s3", "err": None}, {"signature": "s2", "err": {"x": 1}}, {"signature": "s1", "err": None}],
                 [{"signature": "s4", "err": None}]]
        txs = {"s1": tx(t=10), "s3": tx(t=12), "s4": tx("MigrateV2", mints=("M2pump", G.WSOL), t=40)}
        seen = []

        def rpc(method, params):
            seen.append((method, params[0], (params[1] if len(params) > 1 else {}).get("until")))
            if method == "getSignaturesForAddress":
                return pages.pop(0) if pages else []
            return txs[params[0]]
        G.watch(d, 0.05, rpc=rpc, clock=clk, sleep=clk.sleep)
        rows = [json.loads(l) for l in (d / "grads.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["sig"], r["mint"]) for r in rows], [("s1", MINT), ("s4", "M2pump")])   # s3: same mint again
        self.assertNotIn(("getTransaction", "s2", None), seen)                                      # failed: never read
        self.assertNotIn(("getTransaction", "old", None), seen)
        self.assertEqual([u for m, _, u in seen if m == "getSignaturesForAddress"][1:3], ["old", "s3"])


class FirstListed(unittest.TestCase):
    def test_earliest_solana_row_through_read_shared(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        p = d / "discoveries.jsonl"
        rows = [{"key": "solana:a", "ts": 50.0}, {"key": "solana:a", "ts": 20.0}, {"key": "bsc:0xb", "ts": 1.0},
                {"key": "solana:c", "ts": "bad"}]
        p.write_text("\n".join(json.dumps(r) for r in rows) + "\n{torn", encoding="utf-8")
        from unittest import mock
        import desk.memeseasons as MS
        with mock.patch.object(MS, "read_shared", wraps=MS.read_shared) as rs:
            self.assertEqual(G.first_listed(p), {"a": 20.0})
        rs.assert_called_once()
        p.unlink()                                     # raises on Windows if a handle were left open


class Report(unittest.TestCase):
    def test_before_after_never(self):
        g = [{"mint": "a", "t_chain": 3600}, {"mint": "b", "t_chain": 3700}, {"mint": "c", "t_chain": 7300}]
        text = G.report(g, {"a": 3000, "b": 3700 + 120}, 9000)
        self.assertIn("Graduations: **3**", text)
        self.assertIn("before** graduating (on the curve): 1", text)
        self.assertIn("after** graduating: 1", text)
        self.assertIn("median 2.0 min", text)
        self.assertIn("**Never** listed by the report time: 1", text)
        self.assertIn("| 01-01 01:00 | 2 |", text)


if __name__ == "__main__":
    unittest.main()
