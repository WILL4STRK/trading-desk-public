"""C1 call timing report helpers (descriptive, offline)."""
import unittest

from research.copy import timing_report as T


def ev(w, side, mint, ts, role="C1", tag="C1-01"):
    return {"wallet": w, "side": side, "mint": mint, "ts": ts, "roles": [role], "tags": [tag]}


class Helpers(unittest.TestCase):
    def test_price_at_uses_last_closed_minute_and_carries_forward(self):
        s = {0: (1.0, 5), 60: (2.0, 5), 240: (4.0, 5)}
        self.assertIsNone(T.price_at(s, 59))
        self.assertEqual(T.price_at(s, 60), 1.0)
        self.assertEqual(T.price_at(s, 200), 2.0)               # no candle at 120/180: carried
        self.assertEqual(T.price_at(s, 300), 4.0)

    def test_merge_keeps_the_busier_pool_per_minute(self):
        self.assertEqual(T.merge({0: (1.0, 1)}, {0: (3.0, 9), 60: (2.0, 1)}), {0: (3.0, 9), 60: (2.0, 1)})

    def test_holds_first_buy_to_first_sell_c1_only(self):
        e = [ev("a", "buy", "m", 100), ev("a", "buy", "m", 150), ev("a", "sell", "m", 400), ev("a", "sell", "m", 900),
             ev("a", "buy", "n", 1000), ev("r", "buy", "m", 100, role="random"), ev("r", "sell", "m", 110, role="random")]
        h = T.holds(e)
        self.assertEqual(list(h), ["a"])
        self.assertEqual(h["a"]["held"], [300])
        self.assertEqual(len(h["a"]["buy"]), 2)

    def test_sold_before_the_call(self):
        e = [ev("a", "buy", "m", 100), ev("a", "sell", "m", 250), ev("b", "buy", "m", 300), ev("b", "sell", "m", 900)]
        self.assertEqual(T.sold_before(e, "m", 260), (True, True))      # a sold 150 s after its buy
        self.assertEqual(T.sold_before(e, "m", 240), (False, False))
        e2 = [ev("a", "buy", "m", 100), ev("a", "sell", "m", 400)]
        self.assertEqual(T.sold_before(e2, "m", 500), (True, False))    # sold, but after 3 min

    def test_jl_reads_through_read_shared_and_skips_a_torn_line(self):
        import json, os, tempfile
        from unittest import mock
        import desk.memeseasons as MS
        fd, p = tempfile.mkstemp(suffix=".jsonl")
        os.write(fd, (json.dumps({"a": 1}) + chr(10) + '{"torn').encode("utf-8"))
        os.close(fd)
        with mock.patch.object(MS, "read_shared", wraps=MS.read_shared) as rs:
            self.assertEqual(T.jl(p), [{"a": 1}])
        rs.assert_called_once()
        os.remove(p)                                    # no handle left open

    def test_pct(self):
        self.assertAlmostEqual(T.pct(2.0, 3.0), 50.0)
        self.assertIsNone(T.pct(None, 3.0))
        self.assertIsNone(T.pct(2.0, None))


if __name__ == "__main__":
    unittest.main()
