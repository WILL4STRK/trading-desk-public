import datetime as dt
import unittest

import numpy as np

from research.alt import quant


def days(n):
    out, d = [], dt.date(2018, 1, 1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(1)
    return out


class Quant(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(5)
        self.n = 2000
        self.d = days(self.n)
        self.m = rng.normal(0, 0.01, self.n)
        self.noise = rng.normal(0, 0.005, self.n)
        self.spy = self.series(self.m)

    def series(self, r):
        c = 100 * np.cumprod(1 + r)
        return {"date": self.d, "open": np.concatenate([[100], c[:-1]]), "close": c}     # opens at the prior close

    def run_study(self, r, events, direction=1):
        t = quant.tables(self.series(r), self.spy)
        return quant.study("T", direction, events, loader=lambda _: t, market=lambda: self.spy), t

    def test_beta_is_recovered_and_ignores_the_last_21_sessions(self):
        r = 1.5 * self.m + self.noise
        t = quant.tables(self.series(r), self.spy)
        self.assertAlmostEqual(t["beta"][1000], 1.5, delta=0.1)
        r2 = r.copy()
        r2[980:] = 0.05                                          # sessions after the window must not matter
        self.assertAlmostEqual(quant.tables(self.series(r2), self.spy)["beta"][1000], t["beta"][1000])

    def test_entry_is_after_the_public_day_and_hold_counts_it(self):
        res, _ = self.run_study(self.m, [("A", self.d[1000])])
        t = res[0]["trades"][0]
        self.assertEqual((t["entry"], t["exit"]), (self.d[1001], self.d[1005]))

    def test_finds_a_planted_drop_and_signs_the_short(self):
        ev = list(range(400, 1900, 40))
        r = self.m + self.noise
        for i in ev:
            r[i + 2] -= 0.04
        events = [("A", self.d[i]) for i in ev]
        res, _ = self.run_study(r, events, -1)
        quant.report(res)
        self.assertGreater(res[0]["holdout"]["cost1x"]["mean"], 0.03)
        self.assertLess(res[0]["holdout"]["cost1x"]["p"], 0.01)

    def test_random_days_show_nothing_even_when_the_stock_only_rises(self):
        r = self.m + self.noise + 0.002                          # a survivor: rises whatever happens
        ev = np.random.default_rng(9).choice(np.arange(300, 1950), 200, replace=False)
        res, _ = self.run_study(r, [("A", self.d[i]) for i in ev])
        x = res[0]["holdout"]
        self.assertLess(abs(x["cost0x"]["mean"]), 0.003)
        self.assertGreater(x["no_baseline_1x"]["mean"], 0.005)   # without the baseline it would look like a signal

    def test_overlap_and_unfinished_are_dropped(self):
        res, _ = self.run_study(self.m, [("A", self.d[1000]), ("A", self.d[1002]), ("A", self.d[-2])])
        self.assertEqual(res[0]["dropped"], {"overlap": 1, "not finished": 1})

    def test_holm_and_bh(self):
        def fake(p):
            s = {"n": 100, "blocks": 10, "mean": 0.01, "p": p}
            return {"holdout": {"cost1x": s, "sharpe": None}, "dev": {"cost1x": s}}
        res = quant.report([fake(0.04), fake(0.01), fake(0.03)])
        self.assertEqual([round(r["holm"], 4) for r in res], [0.06, 0.03, 0.06])
        self.assertEqual([round(r["bh"], 4) for r in res], [0.04, 0.03, 0.04])
        self.assertEqual([r["verdict"] for r in res], ["fail", "pass", "fail"])

    def test_deflated_sharpe_falls_with_more_trials(self):
        s = {"daily": 0.08, "days": 1500, "skew": 0, "kurt": 3}
        self.assertGreater(quant.deflated(s, 2, 0.03), quant.deflated(s, 100, 0.03))


if __name__ == "__main__":
    unittest.main()
