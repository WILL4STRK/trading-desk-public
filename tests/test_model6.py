"""Model 6 fills and exits (research/launches/model6.py, docs/MEME.md 13.1)."""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(launch_dir, out_dir):
    os.environ["LAUNCH_DIR"] = str(launch_dir)
    os.environ["M6_OUT"] = str(out_dir)
    spec = importlib.util.spec_from_file_location("model6_t", ROOT / "research" / "launches" / "model6.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


VS0, VT0 = 30_000_000_000, 1_073_000_000_000_000
OFF = VT0 - 793_100_000_000_000


def state(t, vs, vt, buy=True, sol=10**9, trader="w", **kw):
    r = {"t": t, "is_buy": buy, "sol": sol, "trader": trader, "vS": vs, "vT": vt, "rT": vt - OFF,
         "quote_mint": "11111111111111111111111111111111", "mayhem": False}
    r.update(kw)
    return r


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.m = load(self.d, self.d / "out")

    def tearDown(self):
        self.tmp.cleanup()
        for k in ("LAUNCH_DIR", "M6_OUT"):
            os.environ.pop(k, None)


class Curve(Base):
    def test_round_trip_costs_two_fees(self):
        g = 10**8
        tok = self.m.buy(VS0, VT0, g)
        back = self.m.sell(VS0 + g / 1.0125, VT0 - tok, tok)
        self.assertAlmostEqual(back / g, (1 - 0.0125) / 1.0125, places=9)

    def test_progress_from_real_reserves(self):
        f = self.m.features([state(10, VS0, VT0 - 396_550_000_000_000)], "c", 300)
        self.assertAlmostEqual(f["curve_progress"], 0.5, places=6)


class Rules(Base):
    def tr(self, n_buyers=30, creator_sells=False, whale=False):
        out = []
        for i in range(n_buyers):
            out.append(state(10 + i, VS0, VT0, sol=int(0.3e9), trader="b%d" % i))
        if whale:
            out.append(state(200, VS0, VT0, sol=int(50e9), trader="whale"))
        if creator_sells:
            out.append(state(250, VS0, VT0, buy=False, sol=int(0.1e9), trader="c"))
        return out

    def rc(self, level="warn", t=150):
        return {"t": t, "status": "ok", "summary": {"risks": [{"level": level}]}}

    def test_l1_passes(self):
        f = self.m.features(self.tr(), "c", 300)
        self.assertTrue(self.m.l1(f, self.rc(), 300))

    def test_l1_fails_each_condition(self):
        m = self.m
        self.assertFalse(m.l1(m.features(self.tr(29), "c", 300), self.rc(), 300))
        self.assertFalse(m.l1(m.features(self.tr(creator_sells=True), "c", 300), self.rc(), 300))
        self.assertFalse(m.l1(m.features(self.tr(whale=True), "c", 300), self.rc(), 300))
        self.assertFalse(m.l1(m.features(self.tr(), "c", 300), self.rc("danger"), 300))
        self.assertFalse(m.l1(m.features(self.tr(), "c", 300), None, 300))
        self.assertFalse(m.l1(m.features(self.tr(), "c", 300), self.rc(t=301), 300))  # stamped after decision
        self.assertFalse(m.l1(m.features(self.tr(), "c", 300), {"t": 1, "status": "unknown"}, 300))

    def test_creator_excluded_from_buyers_and_late_trades_ignored(self):
        tr = self.tr(29) + [state(260, VS0, VT0, trader="c"), state(301, VS0, VT0, trader="late")]
        f = self.m.features(tr, "c", 300)
        self.assertEqual(f["buyers"], 29)


class Exits(Base):
    def sim(self, tr, complete=None, swap=None, mode="primary", fill="A", ls=None):
        return self.m.simulate(tr, 0, 300, 10**8, complete, swap, mode, fill, ls)

    def test_fill_a_waits_for_a_trade_3s_later(self):
        tr = [state(302, VS0, VT0)]
        self.assertEqual(self.sim(tr), (None, "no_state_after_decision"))

    def test_fill_b_buys_the_state_at_decision_plus_3s(self):
        # last state at or before 303 is the 302 trade; nothing trades afterwards: booked at -100 %
        tr = [state(100, VS0 * 2, VT0 // 2), state(302, VS0, VT0)]
        self.assertEqual(self.sim(tr, fill="B"), (-1.0, "no_trade_after_entry"))
        # a later trade is "after entry"; entry price is the 302 state, not the later one
        tr2 = tr + [state(3500, VS0, VT0)]
        r, k = self.sim(tr2, fill="B")
        self.assertEqual(k, "minute60")
        tok = self.m.buy(VS0, VT0, 10**8)
        self.assertAlmostEqual(r, self.m.sell(VS0, VT0, tok) / 10**8 - 1, places=9)

    def test_fill_b_uses_launch_state_when_no_trade_yet(self):
        tr = [state(4000, VS0, VT0)]
        self.assertEqual(self.sim(tr, fill="B"), (None, "no_state_at_decision"))
        self.assertEqual(self.sim(tr, fill="B", ls=(VS0, VT0, VT0 - OFF)), (-1.0, "no_trade_after_entry"))

    def test_fill_b_curve_already_complete_is_counted(self):
        tr = [state(200, VS0, OFF)]  # rT == 0
        self.assertEqual(self.sim(tr, fill="B"), (None, "entry_after_migration"))

    def test_stop(self):
        tr = [state(303, VS0, VT0), state(400, int(VS0 * 0.6), int(VT0 / 0.6 ** 0.5))]
        r, k = self.sim(tr)
        self.assertEqual(k, "stop")
        self.assertLess(r, -0.3)

    def test_stale_haircut(self):
        tr = [state(303, VS0, VT0), state(1000, VS0, VT0)]
        r, k = self.sim(tr)
        self.assertEqual(k, "stale")
        self.assertAlmostEqual(r, self.m.buy(VS0, VT0, 10**8) * VS0 / VT0 * 0.9 * 0.9875 / 10**8 - 1, places=9)

    def test_no_trade_after_entry(self):
        self.assertEqual(self.sim([state(303, VS0, VT0)]), (-1.0, "no_trade_after_entry"))

    def test_minute60_sells_on_last_state(self):
        r, k = self.sim([state(303, VS0, VT0), state(3500, VS0 * 2, VT0 // 2)])
        self.assertEqual(k, "minute60")
        self.assertGreater(r, 2)

    def test_migration_uses_swap_price_and_unpriced_is_counted(self):
        tr = [state(303, VS0, VT0), state(900, VS0, VT0)]
        self.assertEqual(self.sim(tr, complete=800), (None, "migration_unpriced"))
        r, k = self.sim(tr, complete=800, swap=2 * VS0 / VT0)
        self.assertEqual(k, "migration")
        tok = self.m.buy(VS0, VT0, 10**8)
        self.assertAlmostEqual(r, tok * 2 * VS0 / VT0 * 0.9875 / 10**8 - 1, places=9)

    def test_trail_and_hold_secondaries(self):
        tr = [state(303, VS0, VT0), state(400, VS0 * 2, VT0 // 2), state(500, int(VS0 * 1.4), int(VT0 / 1.4)),
              state(3500, int(VS0 * 1.4), int(VT0 / 1.4))]
        self.assertEqual(self.sim(tr, mode="trail")[1], "trail")
        self.assertEqual(self.sim(tr, mode="hold")[1], "minute60")


class HoldoutGuard(Base):
    def test_holdout_launches_never_read(self):
        split = 1795614947.8
        lock = {"split_epoch": split, "split": "x", "gaps_over_5min": []}
        (self.d / "holdout-split.lock").write_text(json.dumps(lock))
        before = (self.d / "holdout-split.lock").read_bytes()

        def launch(mint, t):
            return {"event": "launch", "mint": mint, "t_recv": t, "pool": "pump", "sampled": True, "creator": "c"}
        (self.d / "launches-x.jsonl").write_text("\n".join(json.dumps(x) for x in (
            launch("dev", split - 4000), launch("hold", split + 10))) + "\n")
        tr = [dict(state(split - 4000 + 303 + i, VS0, VT0), mint=mm) for i in range(3) for mm in ("dev", "hold")]
        for r in tr:
            if r["mint"] == "hold":
                r["t"] += 4010
        (self.d / "trades-x.jsonl").write_text("\n".join(json.dumps(r) for r in tr) + "\n")
        out = self.d / "out"
        out.mkdir()
        h = int((split - 4000 + 300) // 3600 * 3600)
        (out / "price-cache.json").write_text(json.dumps({"solusd": {str(h): 100.0, str(h + 3600): 100.0}, "swap": {}}))
        rep = self.m.main(offline=True)
        self.assertEqual(rep["funnel"]["sampled"], 1)
        mints = json.loads((out / "model6-dev-trades.json").read_text())
        self.assertEqual({row[3] for v in mints.values() for row in v}, {"dev"})
        self.assertEqual((self.d / "holdout-split.lock").read_bytes(), before)


class HoldoutRun(Base):
    SPLIT = 1795614947.8

    def fixture(self):
        split = self.SPLIT
        lock = {"split_epoch": split, "split": "x", "window_end_epoch": split + 20000, "window_end": "y",
                "gaps_over_5min": []}
        (self.d / "holdout-split.lock").write_text(json.dumps(lock))

        def launch(mint, t):
            return {"event": "launch", "mint": mint, "t_recv": t, "pool": "pump", "sampled": True, "creator": "c"}
        starts = {"dev": split - 4000, "hold": split + 10, "late": split + 20000}
        (self.d / "launches-x.jsonl").write_text("\n".join(json.dumps(launch(m, t)) for m, t in starts.items()) + "\n")
        tr = [dict(state(t + 303 + i, VS0, VT0), mint=m) for m, t in starts.items() for i in range(3)]
        (self.d / "trades-x.jsonl").write_text("\n".join(json.dumps(r) for r in tr) + "\n")
        out = self.d / "out"
        out.mkdir()
        sol = {str(int(h)): 100.0 for h in range(int(split - 8000) // 3600 * 3600, int(split + 30000), 3600)}
        (out / "price-cache.json").write_text(json.dumps({"solusd": sol, "swap": {}}))
        return out, (self.d / "holdout-split.lock").read_bytes()

    def test_reads_only_holdout_launches_once(self):
        out, before = self.fixture()
        rep = self.m.main(offline=True, side="holdout")
        self.assertEqual(rep["funnel"]["sampled"], 1)
        mints = json.loads((out / "model6-holdout-trades.json").read_text())
        self.assertEqual({row[3] for v in mints.values() for row in v}, {"hold"})
        self.assertEqual(rep["pass_bar"]["L1"]["verdict"], "inconclusive (fewer than 100 trades)")
        with self.assertRaises(SystemExit):
            self.m.main(offline=True, side="holdout")
        self.assertEqual((self.d / "holdout-split.lock").read_bytes(), before)

    def test_started_marker_blocks_a_rerun_after_a_crash(self):
        out, _ = self.fixture()
        (out / "model6-holdout.started").write_text("")
        with self.assertRaises(SystemExit):
            self.m.main(offline=True, side="holdout")
        self.assertFalse((out / "model6-holdout.json").exists())

    def test_holdout_refuses_fill_a(self):
        self.fixture()
        with self.assertRaises(SystemExit):
            self.m.main(offline=True, fill="A", side="holdout")


class PassBar(Base):
    def test_time_folds_and_checks(self):
        xs = [(t, 0.1) for t in range(0, 100, 1)] + [(t, -0.5) for t in range(300, 310)]
        s = self.m.stats(xs, span=(0, 400))
        self.assertEqual(s["fold_n"], [100, 0, 0, 10])
        self.assertEqual(s["folds_positive"], 1)
        ctrl = {"all": {"n": 500, "mean": -0.6}}
        pb = self.m.pass_bar({"all": s}, ctrl)
        self.assertEqual(pb["verdict"], "fail")
        self.assertFalse(pb["checks"]["ge_10_trades_each_slice"])
        self.assertTrue(pb["checks"]["beats_control_mean"])
        good = self.m.stats([(t, 0.2) for t in range(0, 400, 2)], span=(0, 400))
        self.assertEqual(self.m.pass_bar({"all": good}, ctrl)["verdict"], "pass")



class AtomicOutput(Base):
    def test_a_failed_replace_leaves_the_old_file_whole(self):
        from unittest import mock
        out = self.d / "x.json"
        self.m.write_atomic(out, "old")
        with mock.patch.object(self.m.os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.m.write_atomic(out, "new")
        self.assertEqual(out.read_text(), "old")
        self.m.write_atomic(out, "new")
        self.assertEqual(out.read_text(), "new")
        self.assertEqual(sorted(x.name for x in self.d.iterdir() if x.name.startswith("x.json")), ["x.json"])


if __name__ == "__main__":
    unittest.main()
