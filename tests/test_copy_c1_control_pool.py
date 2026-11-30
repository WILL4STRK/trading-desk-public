"""C1 random controls (docs/MEME.md section 19): re-running the draw from the frozen C1-CONTROL-POOL.json reproduces the 30
frozen controls in WALLETS-C1.json. No network."""
import json
import unittest

from research.copy import common as C
from research.copy import discover as D

POOL = C.HERE / "C1-CONTROL-POOL.json"
LIST = C.HERE / "WALLETS-C1.json"


@unittest.skipUnless(POOL.exists() and LIST.exists(), "C1 list and control pool not frozen in this checkout")
class ControlDraw(unittest.TestCase):
    def setUp(self):
        self.pool = json.loads(POOL.read_text(encoding="utf-8"))
        self.frozen = json.loads(LIST.read_text(encoding="utf-8"))

    def test_draw_reproduces_the_30_controls(self):
        drawn = D.draw_random(self.frozen["c1"], self.pool["pool"], seed=self.pool["seed"])
        self.assertEqual(len(drawn), 30)
        self.assertEqual([p["address"] for p in drawn], [r["address"] for r in self.frozen["random"]])

    def test_pool_is_sorted_with_stated_quintiles(self):
        rows = self.pool["pool"]
        self.assertEqual([r["address"] for r in rows], sorted(r["address"] for r in rows))
        self.assertEqual(self.pool["seed"], 19)
        edges = D.quintile_bins([r["swaps_per_day"] for r in rows])
        self.assertEqual(edges, self.pool["quintile_edges_swaps_per_day"])
        for r in rows:
            self.assertEqual(r["quintile"], D.bin_of(r["swaps_per_day"], edges))

    def test_pool_holds_no_qualifier(self):
        c1 = {w["address"] for w in self.frozen["c1"]}
        self.assertFalse(c1 & {r["address"] for r in self.pool["pool"]})
        for r in self.pool["pool"]:
            self.assertFalse(r["runners"] >= D.MIN_RUNNERS and r["realized_sol"] > 0)


if __name__ == "__main__":
    unittest.main()
