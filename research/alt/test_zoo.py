"""Tests for zoo_test.py (numpy only). Run on the host: python -m unittest research.alt.test_zoo"""
import unittest

import numpy as np

try:
    from research.alt import zoo_test as z
except ImportError:                       # inside the container the file sits next to this one
    import zoo_test as z

T, NS = 300, 100


def prices(seed=0, t=T, n=NS):
    """Opens and closes: the overnight gap and the day move are independent draws."""
    rng = np.random.default_rng(seed)
    gap, day = rng.normal(0, .01, (t, n)), rng.normal(0, .01, (t, n))
    o, c = np.empty((t, n)), np.empty((t, n))
    o[0] = 100
    c[0] = o[0] * (1 + day[0])
    for i in range(1, t):
        o[i] = c[i - 1] * (1 + gap[i])
        c[i] = o[i] * (1 + day[i])
    return o, c


class Zoo(unittest.TestCase):
    def test_planted_signal_that_sees_open_to_open_wins(self):
        o, _ = prices(1)
        sig = np.full(o.shape, np.nan)
        sig[:-2] = o[2:] / o[1:-1] - 1                 # the return that row i trades: open i+1 to open i+2
        g = z.portfolio(sig, o)["gross"][10:-2]
        self.assertGreater(g.mean() / g.std() * np.sqrt(len(g)), 10)

    def test_signal_that_only_knows_the_jump_into_the_trade_open_earns_nothing(self):
        o, c = prices(2)
        sig = np.full(o.shape, np.nan)
        sig[:-1] = o[1:] / c[:-1] - 1                  # close i to open i+1: known only after the trade is on
        g = z.portfolio(sig, o)["gross"][10:]
        self.assertLess(abs(g.mean() / g.std() * np.sqrt(len(g))), 3)

    def test_weights_and_returns_ignore_the_future(self):
        o, _ = prices(3)
        sig = np.random.default_rng(3).normal(size=o.shape)
        a = z.portfolio(sig, o)
        s2, o2 = sig.copy(), o.copy()
        s2[200:] = np.random.default_rng(4).normal(size=s2[200:].shape)     # signals after row 199 change
        o2[250:] *= 3                                                       # prices after row 249 change
        b = z.portfolio(s2, o2)
        for k in ("gross", "turn", "long_gross", "short_turn"):
            self.assertTrue(np.array_equal(a[k][:202], b[k][:202]), k)      # weight i feeds row i+2
        self.assertTrue(np.array_equal(a["gross"][:250], z.portfolio(sig, o2)["gross"][:250]))
        self.assertFalse(np.array_equal(a["gross"][:204], b["gross"][:204]))
        wl, ws = z.weights(sig)
        wl2, ws2 = z.weights(sig[:150])
        self.assertTrue(np.array_equal(wl[:150], wl2) and np.array_equal(ws[:150], ws2))

    def test_cost_arithmetic_on_known_turnover(self):
        o, _ = prices(5, 40)
        sig = np.tile(np.arange(NS, dtype=float), (40, 1))      # same ranking every day: 20 long, 20 short
        p = z.portfolio(sig, o)
        self.assertTrue(np.allclose(p["turn"][2:7], 0.4))       # book builds by a fifth of 2.0 gross a day
        self.assertTrue(np.allclose(p["turn"][7:], 0))
        self.assertAlmostEqual(p["turn"].sum(), 2.0)
        self.assertAlmostEqual(z.net(p["gross"], p["turn"], 1)[2], p["gross"][2] - 0.0005 * 0.4)
        self.assertAlmostEqual(z.net(p["gross"], p["turn"], 2)[2], p["gross"][2] - 0.001 * 0.4)
        self.assertEqual(z.net(p["gross"], p["turn"], 0)[3], p["gross"][3])

    def test_few_signals_means_no_position_and_ties_go_by_ticker(self):
        o, _ = prices(6, 20)
        sig = np.full(o.shape, np.nan)
        sig[:, :49] = 1.0
        self.assertTrue(z.portfolio(sig, o)["idle"].all())
        wl, ws = z.weights(np.ones((3, NS)))                    # all tied: first 20 tickers short, last 20 long
        self.assertTrue((wl[0, -20:] == 1 / 20).all() and (ws[0, :20] == -1 / 20).all() and wl[0, :80].sum() == 0)

    def test_held_stock_without_next_open_earns_zero_and_is_counted(self):
        o, _ = prices(7, 20)
        sig = np.tile(np.arange(NS, dtype=float), (20, 1))
        o2 = o.copy()
        o2[10:, -1] = np.nan                                    # top-ranked stock stops trading
        p = z.portfolio(sig, o2)
        self.assertGreater(p["nopx"][12:].min(), 0)
        self.assertTrue(np.isfinite(p["gross"]).all())

    def test_nothing_after_the_cut_enters_the_choosing_rows(self):
        o, _ = prices(8)
        cut = 200
        sig = np.random.default_rng(8).normal(size=o.shape)
        a = z.run_signals(sig, sig[:cut], o, o[:cut])
        o2, s2 = o.copy(), sig.copy()
        o2[cut:] = np.random.default_rng(9).uniform(1, 500, o2[cut:].shape)
        s2[cut:] = np.random.default_rng(10).normal(size=s2[cut:].shape)
        b = z.run_signals(s2, sig[:cut], o2, o[:cut])                 # the as-known side is built from rows before cut
        for k in a:
            self.assertTrue(np.array_equal(a[k][:cut], b[k][:cut]), k)
        self.assertFalse(np.array_equal(a["gross"][cut:], b["gross"][cut:]))

    def test_prices_as_known_undo_later_dividends_and_splits(self):
        day = np.arange(10)
        f = np.ones(10)
        f[:6] = 0.9                                        # a dividend on day 6 lowers every earlier adjusted price
        p = {"day": day, "o": np.full(10, 30.0), "h": np.full(10, 30.0), "l": np.full(10, 30.0), "c": np.full(10, 30.0),
             "f": f, "v": np.full(10, 400.0), "splits": [(8, 4.0)]}      # 4:1 on day 8, so yahoo shows 30 not 120 before it
        k = z.as_known(p, 5)
        self.assertTrue(np.allclose(k["c"], 120.0) and np.allclose(k["v"], 100.0) and len(k["c"]) == 6)
        self.assertTrue(np.allclose(z.full_known(p)["c"][:6], 27.0))
        self.assertTrue(np.array_equal(k["c"], z.as_known({**p, "f": np.ones(10)}, 5)["c"]))   # the dividend left no trace

    def test_random_signals_have_no_mean_before_cost(self):
        o, _ = prices(11, 1500)
        rng = np.random.default_rng(11)
        mixed = np.mean([z.portfolio(rng.normal(size=o.shape), o)["gross"][10:] for _ in range(20)], 0)
        self.assertLess(abs(mixed.mean() / mixed.std() * np.sqrt(len(mixed))), 3)
        self.assertLess(abs(mixed.mean()) * 252, 0.02)

    def test_bootstrap_and_corrections(self):
        rng = np.random.default_rng(12)
        x = rng.normal(0.002, 0.01, 800)
        blocks = [f"{2015 + i // 200}Q{i // 50 % 4 + 1}" for i in range(800)]
        s = z.summary(x, blocks)
        self.assertLess(s["p"], 0.05)
        self.assertGreater(s["ci95"][0], 0)
        n = z.summary(rng.normal(0, 0.01, 800), blocks)
        self.assertGreater(n["p"], 0.05)
        self.assertLess(z.newey_west(x), 0.05)
        holm, bh = z.adjust_p([0.01, 0.04, None, 0.03])
        self.assertAlmostEqual(holm[0], 0.04)
        self.assertAlmostEqual(bh[0], 0.04)

    def test_scale_check_catches_price_levels_and_not_returns(self):
        o, c = prices(13, 120)
        c = c * np.exp(np.random.default_rng(13).normal(0, 1.5, NS))     # stocks at very different price levels
        k = np.exp(np.random.default_rng(14).normal(0, 1, NS))           # what a later split does to old prices
        level, level2 = c, c * k
        back = lambda x: np.vstack([np.full((5, NS), np.nan), x[5:] / x[:-5] - 1])
        self.assertGreater(z.scale_diff(level, level2, 10), 0.5)
        self.assertLess(z.scale_diff(back(c), back(c * k), 10), 0.02)

    def test_no_weight_before_date_added(self):
        dates = np.array([f"2020-01-{d:02d}" for d in range(1, 31)])
        since = ["1900-01-01"] * (NS - 1) + ["2020-01-20"]               # last stock joins on the 20th
        m = z.member_mask(dates, since)
        sig = np.tile(np.arange(NS, dtype=float), (30, 1))               # the last stock always ranks top
        wl, ws = z.weights(np.where(m, sig, np.nan))
        self.assertEqual(wl[:19, -1].sum() + ws[:19, -1].sum(), 0)
        self.assertGreater(wl[19:, -1].min(), 0)
        o, _ = prices(15, 30)
        g = z.benchmark(o, m)
        self.assertTrue(np.isfinite(g["gross"]).all())

    def test_date_added_parser(self):
        wiki = """x
|-
|| {{NyseSymbol|AAA}}
|| [[A]]
|| 1999-01-05
|| 0000000111
|-
| {{NyseSymbol|BRK.B}}
|| [[B]]|| Fin
|| 2010-02-16
|| 0000000222
|-
|| {{NyseSymbol|CCC}}
|| [[C]]
|| unknown
|| 0000000333
|}"""
        a = z.parse_added(wiki)
        self.assertEqual(z.date_added(a, ["AAA", "BRK-B", "CCC", "DDD"], ["0", "0", "0000000333", "0"]),
                         ["1999-01-05", "2010-02-16", "1900-01-01", "1900-01-01"])


if __name__ == "__main__":
    unittest.main()
