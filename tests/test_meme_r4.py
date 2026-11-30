"""R4 recorder (desk/memer4.py, Meambot PREREG-R4.md): rules, the observer's life cycle, and that it changes nothing
the desk decides."""

import json
import os
import shutil
import tempfile
from unittest import mock

from desk import meme
from desk import memer4 as R4
from desk import memerules as R
from desk import settings as S

from .base import DeskCase
from .test_meme import FakeAPI, SOL, T0

KEY = "solana:" + SOL
WSOL = "So11111111111111111111111111111111111111112"


def pair(pool="POOL1", price=1.0, liq=200000.0, age_h=48.0, dex="raydium", labels=None, quote=WSOL, now=T0, **pc):
    p = FakeAPI.pair(SOL, pool, price, liq, age_h=age_h, now=now, dex=dex, **pc)
    p["quoteToken"] = {"address": quote, "symbol": "SOL"}
    if labels is not None:
        p["labels"] = labels
    return p


def _read(path):
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def feats(p, now=T0):
    return R.features_from_pair(p, now * 1000)


class Rules(DeskCase):
    def test_labels_and_venues(self):
        self.assertEqual(R4.venue(pair()), ("v4?", None))
        self.assertEqual(R4.venue(pair(labels=[])), ("v4?", None))
        kind, why = R4.venue(pair(labels=["CPMM"]))
        self.assertEqual(kind, "excluded")
        self.assertIn("CPMM", why)
        self.assertEqual(R4.venue(pair(labels=["CLMM"]))[0], "excluded")
        self.assertEqual(R4.venue(pair(dex="orca", labels=["wp"])), ("other", None))

    def test_owner_must_be_amm_v4_and_unknown_fails(self):
        self.assertEqual(R4.owner_verdict(R4.AMM_V4), (True, None))
        self.assertFalse(R4.owner_verdict("CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C")[0])
        self.assertFalse(R4.owner_verdict(None)[0])

    def test_decide_arms(self):
        p = pair()
        self.assertEqual(R4.decide(p, feats(p), "pass", True), {"r4": True, "p0r": True})
        self.assertEqual(R4.decide(p, feats(p), "unknown", True), {"r4": False, "p0r": True})    # screen: unknown = fail
        self.assertEqual(R4.decide(p, feats(p), "pass", False), {"r4": False, "p0r": False})     # not AMM v4: both out
        self.assertEqual(R4.decide(p, feats(p), "pass", None), {"r4": False, "p0r": False})      # unchecked: both out
        q = pair(quote="BONKmint1111111111111111111111111111111111")
        self.assertEqual(R4.decide(q, feats(q), "pass", True), {"r4": False, "p0r": True})
        o = pair(dex="orca")
        self.assertEqual(R4.decide(o, feats(o), "pass", None), {"r4": False, "p0r": True})       # other venues: P0r only
        h6 = pair(h6=-30.0)
        self.assertEqual(R4.decide(h6, feats(h6), "pass", True)["r4"], False)                   # pc_h6 > -30, strictly
        h6 = pair(h6=-29.9)
        self.assertEqual(R4.decide(h6, feats(h6), "pass", True)["r4"], True)

    def test_floors(self):
        for p in (pair(age_h=23.9), pair(liq=99999.0), pair(liq=None)):
            self.assertEqual(R4.decide(p, feats(p), "pass", True), {"r4": False, "p0r": False})
        low = pair()
        low["volume"]["h1"] = 19999.0
        self.assertFalse(R4.floors(feats(low)))
        edge = pair(age_h=24.0, liq=100000.0)
        edge["volume"]["h1"] = 20000.0
        self.assertTrue(R4.floors(feats(edge)))

    def test_exits_at_the_sampled_price_stop_first(self):
        e = lambda px, liq=200000.0, now=T0 + 60: R4.exit_sample(1.0, T0, 200000.0, px, liq, now)
        self.assertEqual(e(0.80), (0.80, "stop"))                       # gapped through: the sampled price, not 0.85
        self.assertEqual(e(1.42), (1.42, "target"))                     # the sampled price, not 1.30
        self.assertEqual(e(0.80, liq=50000.0), (0.80, "stop"))          # stop before the liquidity exit
        self.assertEqual(e(1.0, liq=99999.0), (1.0, "liquidity"))
        self.assertIsNone(e(1.0, liq=100000.0))
        self.assertEqual(e(1.0, now=T0 + R4.HOLD_S), (1.0, "time"))
        self.assertEqual(e(None), (0.0, "missing"))
        self.assertEqual(e(1.0, liq=0.0), (0.0, "missing"))
        self.assertIsNone(e(1.0, liq=None))                             # liquidity not reported is not zero

    def test_costs(self):
        flat = R4.leg_net(1.0, 200000.0, 1.0, 200000.0)
        per_side = 0.0025 + 20 / 100000
        self.assertAlmostEqual(flat, ((1 - per_side) / (1 + per_side) - 1) * 100 - 0.03)
        self.assertEqual(R4.leg_net(1.0, 200000.0, 0.0, 200000.0), -100.0)
        row = {"entry_px": 1.0, "entry_liq": 200000.0, "exit_px": 1.1, "exit_liq": 200000.0,
               "entry_retry_px": 1.05, "entry_retry_liq": 200000.0, "exit_retry_px": None, "exit_retry_liq": None}
        n = R4.nets(row)
        q = R4.RETRY_SHARE
        a = R4.leg_net(1.0, 2e5, 1.1, 2e5)
        b = R4.leg_net(1.05, 2e5, 1.1, 2e5)
        want = (1 - q) * (1 - q) * a + (1 - q) * q * -100 + q * (1 - q) * b + q * q * -100
        self.assertAlmostEqual(n["net_pct"], want, places=3)
        self.assertAlmostEqual(n["net_plus_1pp_pct"], n["net_pct"] - 1.0, places=3)
        self.assertAlmostEqual(n["net_no_retry_pct"], a, places=3)
        self.assertAlmostEqual(n["net_flat_4_pct"], R.net_pct(1.0, 1.1, 4.0), places=3)
        # a missing retry entry is no trade (0 %), not a loss
        n2 = R4.nets(dict(row, entry_retry_px=None, exit_retry_px=1.1, exit_retry_liq=2e5))
        self.assertAlmostEqual(n2["net_pct"], (1 - q) * a, places=3)


class Observer(DeskCase):
    def setUp(self):
        super().setUp()
        self.study = R4.new(T0)
        self.rows = []
        self.owner_calls = []
        self.owner = R4.AMM_V4
        self.extra = {}

    def owner_of(self, pool):
        self.owner_calls.append(pool)
        if isinstance(self.owner, Exception):
            raise self.owner
        return self.owner

    def tick(self, now, p, decided=True, screen="pass", snap=None):
        snap = {KEY: p} if snap is None else snap
        R4.observe(self.study, now, [KEY] if decided else [], snap, {KEY: {"verdict": screen}},
                   lambda x: feats(x, now), lambda pool: self.extra.get(pool), self.owner_of, self.rows.append)

    def events(self, name):
        return [r for r in self.rows if r["event"] == name]

    def test_full_cycle_decide_fill_stop_settle(self):
        self.tick(T0, pair())
        self.assertEqual(sorted(r["arm"] for r in self.events("decide")), ["p0r", "r4"])
        self.tick(T0 + 30, pair(), decided=False)                       # too early to fill
        self.assertEqual(self.events("fill"), [])
        self.tick(T0 + 90, pair(price=1.01), decided=False)
        self.assertEqual(len(self.events("fill")), 2)
        self.assertEqual({p["entry_px"] for p in self.study["open"]}, {1.01})
        self.tick(T0 + 200, pair(price=0.80), decided=False)            # stop, at the sampled price
        self.assertEqual(self.study["open"], [])
        self.assertEqual(len(self.study["settling"]), 2)
        self.tick(T0 + 90 + R4.RETRY_S, pair(price=0.9), decided=False)  # entry retry price (one tick after the fill)
        self.assertEqual(self.events("close"), [])
        self.tick(T0 + 200 + R4.RETRY_S, pair(price=0.7), decided=False)  # exit retry price: rows close
        closes = self.events("close")
        self.assertEqual(len(closes), 2)
        c = closes[0]
        self.assertEqual((c["why"], c["exit_px"], c["entry_retry_px"], c["exit_retry_px"]), ("stop", 0.80, 0.9, 0.7))
        self.assertLess(c["net_pct"], -15)
        self.assertEqual(self.owner_calls, ["POOL1"])                     # one getAccountInfo per pool
        self.assertEqual(self.study["counts"]["r4"], {"decided": 1, "filled": 1, "cancelled": 0, "closed": 1})
        # 60-minute no-rebuy after the exit, then a new decision is allowed
        self.tick(T0 + 200 + 1800, pair())
        self.assertEqual(len(self.events("decide")), 2)
        self.tick(T0 + 200 + 3600, pair())
        self.assertEqual(len(self.events("decide")), 4)
        self.assertEqual(self.owner_calls, ["POOL1"])

    def test_fill_window_cancels(self):
        self.tick(T0, pair())
        self.tick(T0 + 151, pair(), decided=False)
        self.assertEqual(len(self.events("cancel")), 2)
        self.assertEqual(self.study["open"], [])

    def test_labelled_pool_excluded_and_logged_once_without_rpc(self):
        p = pair(labels=["CPMM"])
        self.tick(T0, p)
        self.tick(T0 + 900, p)
        ex = self.events("exclude")
        self.assertEqual(len(ex), 1)
        self.assertEqual(ex[0]["labels"], ["CPMM"])
        self.assertEqual(self.owner_calls, [])
        self.assertEqual(self.events("decide"), [])

    def test_wrong_owner_and_failed_check_exclude_both_arms_once(self):
        self.owner = "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK"
        self.tick(T0, pair())
        self.owner = OSError("timed out")
        self.tick(T0, pair(pool="POOL2"), snap={KEY: pair(pool="POOL2")})
        ex = self.events("exclude")
        self.assertEqual([e["pool"] for e in ex], ["POOL1", "POOL2"])
        self.assertIn("not Raydium AMM v4", ex[0]["why"])
        self.assertIn("unknown = fail", ex[1]["why"])
        self.tick(T0 + 900, pair(pool="POOL2"), snap={KEY: pair(pool="POOL2")})
        self.assertEqual(self.owner_calls, ["POOL1", "POOL2"])          # never re-checked
        self.assertEqual(self.events("decide"), [])

    def test_no_checker_means_unknown(self):
        R4.observe(self.study, T0, [KEY], {KEY: pair()}, {}, lambda x: feats(x), lambda pool: None, None,
                   self.rows.append)
        self.assertIn("no owner checker", self.events("exclude")[0]["why"])

    def test_other_venue_is_p0r_only_and_needs_no_rpc(self):
        self.tick(T0, pair(dex="orca"))
        self.assertEqual([r["arm"] for r in self.events("decide")], ["p0r"])
        self.assertEqual(self.owner_calls, [])

    def test_max_four_open_per_arm(self):
        snap = {}
        for i in range(6):
            k = "solana:MINT%d" % i
            p = pair(pool="P%d" % i, dex="orca")
            p["baseToken"] = {"address": "MINT%d" % i, "symbol": "M%d" % i}
            snap[k] = p
        R4.observe(self.study, T0, list(snap), snap, {}, lambda x: feats(x), lambda pool: None, self.owner_of,
                   self.rows.append)
        self.assertEqual(len(self.events("decide")), R4.MAX_OPEN)

    def test_position_outside_the_snapshot_is_sampled_by_pool(self):
        self.tick(T0, pair())
        self.tick(T0 + 90, pair(), decided=False)
        self.extra["POOL1"] = pair(price=1.5)
        self.tick(T0 + 300, None, decided=False, snap={})               # the desk stopped tracking the coin
        self.assertEqual(self.study["open"], [])
        self.assertEqual({r["why"] for r in self.study["settling"]}, {"target"})

    def test_retry_given_up_is_recorded_as_missing(self):
        self.tick(T0, pair())
        self.tick(T0 + 90, pair(), decided=False)
        self.tick(T0 + 200, pair(price=0.5), decided=False)
        far = T0 + 200 + R4.RETRY_S + R4.RETRY_GIVE_UP_S
        self.tick(far, None, decided=False, snap={})
        closes = self.events("close")
        self.assertEqual(len(closes), 2)
        self.assertIsNone(closes[0]["exit_retry_px"])


class DeskRun(DeskCase):
    """meme.run with the R4 observer on and off: P0, the shadows and the GeckoTerminal calls are the same."""

    def api(self):
        a = FakeAPI()
        a.pairs = {SOL: pair(price=1.0, liq=200000.0)}
        a.r4_owner = lambda pool: R4.AMM_V4
        return a

    def run_desk(self, disable):
        tmp = tempfile.mkdtemp(prefix="desk-r4-")
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.dict(os.environ, {"DESK_DATA": tmp}):
            S.save({"meme_policy": "calm_aged"})
            api = self.api()
            ctx = mock.patch.object(R4, "observe", lambda *a, **k: None) if disable else mock.patch.object(R4, "PREREG", R4.PREREG)
            with ctx:
                for i, price in enumerate((1.0, 1.0, 1.0, 0.8, 0.8, 1.2)):
                    api.pairs[SOL] = pair(price=price, liq=200000.0, now=T0 + i * 60)
                    meme.run(now=T0 + i * 60 + (i >= 3) * 900, fetch=api)
            model = json.loads(_read(os.path.join(tmp, "accounts", "meme", "model.json")))
            shadows = _read(os.path.join(tmp, "accounts", "meme", "shadows.jsonl"))
            r4rows = [json.loads(x) for x in _read(os.path.join(tmp, "accounts", "meme", R4.LOG)).splitlines()]
            gt = [u for u in api.calls if "geckoterminal" in u]
        return model, shadows, r4rows, gt

    def test_r4_changes_nothing_the_desk_decides(self):
        on, on_sh, rows, on_gt = self.run_desk(False)
        off, off_sh, none, off_gt = self.run_desk(True)
        self.assertTrue(rows and rows[0]["event"] == "start")
        self.assertIn("decide", {r["event"] for r in rows})
        self.assertEqual([r["event"] for r in none], ["start"])           # observer patched out: no decisions
        on.pop(R4.STATE_KEY)
        off.pop(R4.STATE_KEY)
        self.assertEqual(on, off)
        self.assertEqual(on_sh, off_sh)
        self.assertEqual(on_gt, off_gt)

    def test_observer_error_stays_on_its_record(self):
        S.save({"meme_policy": "calm_aged"})
        with mock.patch.object(R4, "observe", side_effect=ValueError("boom")):
            out = meme.run(now=T0, fetch=self.api())
        self.assertNotIn("error", out)
        s = meme.load()
        self.assertIn("ValueError: boom", s[R4.STATE_KEY]["error"])
        self.assertIsNone(s["error"])
        self.assertTrue(s["shadows"])
