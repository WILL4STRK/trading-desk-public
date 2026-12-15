import datetime as dt
import json
import unittest

import numpy as np

from research.alt import common


def series(n, start=100.0, step=0.0):
    first = dt.date(2020, 1, 1)
    c = start + step * np.arange(n)
    return {"date": [(first + dt.timedelta(d)).isoformat() for d in range(n)], "open": c.copy(), "close": c.copy(),
            "raw_close": c.copy(), "dollars": np.full(n, 5e6)}


class Common(unittest.TestCase):
    def test_entry_is_strictly_after_and_hold_counts_entry(self):
        b = series(100, step=1)
        r = common.event_return(b, b, b["date"][30], 20)
        self.assertEqual((r["entry"], r["exit"]), (b["date"][31], b["date"][50]))
        self.assertAlmostEqual(r["ret"], 150 / 131 - 1)

    def test_drop_reasons(self):
        b = series(100)
        self.assertEqual(common.event_return(b, b, b["date"][90], 20), "not finished")
        self.assertEqual(common.event_return(series(100, 4), b, b["date"][30], 20), "filter")
        self.assertEqual(common.event_return(b, b, "2021-06-01", 20), "no price")

    def test_delisted_stock_keeps_its_last_close(self):
        long, short = series(100), series(40, step=-1)
        r = common.event_return(short, long, short["date"][30], 20)
        self.assertTrue(r["early_end"])
        self.assertEqual(r["exit"], short["date"][-1])

    def test_split_restores_traded_price(self):
        t = [1577975400 + 86400 * i for i in range(3)]
        raw = json.dumps({"chart": {"result": [{
            "timestamp": t, "meta": {"gmtoffset": -18000},
            "events": {"splits": {"x": {"date": t[2], "numerator": 4, "denominator": 1}}},
            "indicators": {"quote": [{"open": [10] * 3, "close": [10] * 3, "volume": [1] * 3}],
                           "adjclose": [{"adjclose": [9] * 3}]}}]}})
        b = common.parse_bars(raw)
        self.assertEqual(list(b["raw_close"]), [40, 40, 10])
        self.assertEqual(list(b["open"]), [9, 9, 9])

    def test_summary_finds_a_real_mean_and_not_noise(self):
        blocks = np.repeat(np.arange(20), 20)
        self.assertLess(common.summary(np.random.default_rng(1).normal(1, 1, 400), blocks)["p"], 0.01)
        self.assertGreater(common.summary(np.tile([1, -1], 200), blocks)["p"], 0.5)


if __name__ == "__main__":
    unittest.main()
