"""G1 step 1 (docs/MEME.md section 27): every rule, offline, with a fake clock and fake price sources."""
import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from research.g1 import step1 as S

T0 = 1_800_000_000.0
M1, M2, M3 = ("Mint%d" % i + "1" * 30 + "pump" for i in (1, 2, 3))


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Net:
    """Fake DexScreener and GeckoTerminal. dex / gk: mint -> (price, liquidity), absent = a clean empty answer."""

    def __init__(self, clock):
        self.clock, self.dex, self.gk = clock, {}, {}
        self.dex_fail = self.gk_fail = False
        self.dex_calls, self.gk_calls, self.gk_sizes = [], [], []
        self.extra, self.gk_dex = {}, {}       # mint -> extra DexScreener pairs; mint -> GeckoTerminal dex id of its pool

    def __call__(self, url):
        if "dexscreener" in url:
            self.dex_calls.append(self.clock.t)
            if self.dex_fail:
                raise RuntimeError("HTTP 429")
            ms = url.rsplit("/", 1)[1].split(",")
            out = [{"baseToken": {"address": m}, "priceUsd": str(self.dex[m][0]), "dexId": "pumpswap",
                    "pairAddress": "pair_" + m[:6],
                    "liquidity": ({"usd": self.dex[m][1]} if self.dex[m][1] is not None else {})}
                   for m in ms if m in self.dex]
            for m in ms:
                out += self.extra.get(m, [])
            return out
        self.gk_calls.append(self.clock.t)
        if self.gk_fail:
            raise RuntimeError("HTTP 429")
        ms = url.split("/multi/")[1].split("?")[0].split(",")
        self.gk_sizes.append(len(ms))
        return {"data": [{"attributes": {"address": m, "price_usd": str(self.gk[m][0])},
                          "relationships": {"top_pools": {"data": [{"id": "p_" + m}]}}} for m in ms if m in self.gk],
                "included": [{"id": "p_" + m, "type": "pool",
                              "attributes": {"reserve_in_usd": str(self.gk[m][1]), "address": "gpool_" + m[:6]},
                              "relationships": {"dex": {"data": {"id": self.gk_dex.get(m, "pumpswap"), "type": "dex"}}}}
                             for m in ms if m in self.gk]}

    def both(self, m, px, liq):
        self.dex[m] = (px, liq)


def grad(home, sig, mint, t_chain, t_seen):
    with open(Path(home) / "grads.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"sig": sig, "slot": 1, "t_chain": t_chain, "t_seen": t_seen, "mint": mint, "ix": "Migrate"}) + "\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        self.clock, self.net = Clock(), None
        self.net = Net(self.clock)
        self.eng = self.engine()

    def engine(self):
        return S.Engine(self.home, reader=S.Reader(self.net, self.clock, self.clock.sleep), clock=self.clock)

    def run_for(self, secs, tick=1.0, eng=None):
        eng = eng or self.eng
        for _ in range(int(secs / tick)):
            self.clock.t += tick
            eng.step()

    def unit(self, sig="s1"):
        return self.eng.units[sig]

    def events(self):
        return [json.loads(l) for l in (self.home / "events.jsonl").read_text(encoding="utf-8").splitlines()]


class Detection(Base):
    def test_missed_after_120_s(self):
        grad(self.home, "late", M1, T0 - 121, T0)
        grad(self.home, "ok", M2, T0 - 120, T0)
        self.eng.tail()
        self.assertEqual([m["sig"] for m in self.eng.missed], ["late"])
        self.assertIn("ok", self.eng.units)
        self.assertEqual(self.eng.units["ok"].t_det, T0)
        self.assertEqual(self.eng.counts()["missed"], 1)

    def test_a_missed_graduation_is_never_entered(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "late", M1, T0 - 500, T0)
        self.run_for(300)
        self.assertEqual(self.net.dex_calls, [])
        self.assertEqual(self.eng.counts()["g1_fills"], 0)


class Entry(Base):
    def test_fill_formula_source_and_the_control_draw(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(20)
        g = self.unit().g1
        self.assertEqual(g.state, "open")
        self.assertAlmostEqual(g.entry["fill"], 1.0 * (1 + 0.0175 + 20 / 10000))
        self.assertEqual(g.entry["src"], "dex")
        self.assertGreaterEqual(g.entry["t"], T0 + 3)                       # at least 3 s after t_det
        self.assertEqual(self.unit().d, S.control_delay("s1"))              # drawn and logged before the control's read
        self.assertAlmostEqual(self.unit().ctl.base, T0 - 5 + S.control_delay("s1"))

    def test_dex_then_gecko_and_price_without_liquidity_is_no_price(self):
        self.net.dex[M1] = (1.0, None)                                      # a price with no liquidity figure
        self.net.gk[M1] = (2.0, 30000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(20)
        e = self.unit().g1.entry
        self.assertEqual((e["src"], e["px"], e["liq"]), ("gecko", 2.0, 30000))
        self.assertTrue(self.net.gk_calls)

    def test_gecko_is_only_asked_for_what_dex_missed(self):
        self.net.both(M1, 1.0, 20000)
        r = S.Reader(self.net, self.clock, self.clock.sleep)
        out = r.read([M1])
        self.assertEqual(self.net.gk_calls, [])
        self.assertEqual(out["prices"][M1]["src"], "dex")

    def test_no_price_means_no_fill_and_no_later_entry(self):
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(130)
        self.assertEqual(self.unit().g1.state, "nofill")
        self.assertEqual(self.unit().g1.close["why"], "no_price")
        self.net.both(M1, 1.0, 20000)                                       # a price appears after the window
        self.run_for(60)
        self.assertEqual(self.unit().g1.state, "nofill")
        self.assertIsNone(self.unit().ctl)
        c = self.eng.counts()
        self.assertEqual((c["g1_no_price"], c["g1_fills"]), (1, 0))

    def test_a_late_price_after_the_120_s_window_is_no_fill(self):
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(100)
        self.net.both(M1, 1.0, 20000)
        self.clock.t += 40                                                  # the next read comes at t_det + 140
        self.eng.last_read = 0
        self.eng.step()
        self.assertEqual(self.unit().g1.state, "nofill")


class Exits(Base):
    def open_one(self, liq=20000):
        self.net.both(M1, 1.0, liq)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(10)
        self.assertEqual(self.unit().g1.state, "open")

    def test_time_exit_at_60_minutes_no_stop_and_no_target(self):
        self.open_one()
        self.net.both(M1, 2.0, 20000)                                       # +100 %: no target
        self.run_for(1500, 5)
        self.assertEqual(self.unit().g1.state, "open")
        self.net.both(M1, 0.5, 20000)                                       # -50 %: no stop
        self.run_for(1500, 5)
        self.assertEqual(self.unit().g1.state, "open")
        self.net.both(M1, 1.0, 20000)
        self.run_for(700, 5)
        c = self.unit().g1.close
        self.assertEqual(c["why"], "time")
        self.assertGreaterEqual(c["t"], self.unit().g1.entry["t"] + 3600)
        self.assertEqual(c["net"], S.net_pct(1.0, 20000, 1.0, 20000))
        self.assertAlmostEqual(c["net"], -3.8254, places=3)

    def test_liquidity_under_half_and_dead_pool(self):
        self.open_one()
        self.net.both(M1, 1.0, 9000)                                        # under half of 20,000
        self.run_for(40)
        self.assertEqual(self.unit().g1.close["why"], "liq_drop")
        self.assertEqual(self.unit().g1.close["net"], S.net_pct(1.0, 20000, 1.0, 9000))
        self.net.both(M2, 1.0, 20000)
        grad(self.home, "s2", M2, self.clock.t - 5, self.clock.t)
        self.run_for(10)
        self.net.both(M2, 1.0, 900)                                         # liquidity under $1,000
        self.run_for(40)
        self.assertEqual((self.eng.units["s2"].g1.close["why"], self.eng.units["s2"].g1.close["net"]), ("dead_pool", -100.0))

    def test_time_exit_with_no_price_gets_2_minutes_then_minus_100(self):
        self.open_one()
        self.run_for(3585, 5)
        del self.net.dex[M1]                                                # no price from the time limit on
        self.run_for(200, 5)
        c = self.unit().g1.close
        self.assertEqual((c["why"], c["net"]), ("dead_grace", -100.0))
        lim = self.unit().g1.entry["t"] + 3600
        self.assertGreaterEqual(c["t"], lim + 120)
        self.assertLess(c["t"], lim + 120 + 40)

    def test_time_exit_takes_a_price_inside_the_grace(self):
        self.open_one()
        self.run_for(3585, 5)
        del self.net.dex[M1]
        self.run_for(60, 5)
        self.assertEqual(self.unit().g1.state, "open")                      # inside the 2 minutes: still waiting
        self.net.both(M1, 1.0, 20000)
        self.run_for(40, 5)
        self.assertEqual(self.unit().g1.close["why"], "time")

    def test_per_coin_no_price_for_10_minutes_is_minus_100(self):
        for i, m in enumerate((M1, M2, M3), 1):
            self.net.both(m, 1.0, 20000)
            grad(self.home, "s%d" % i, m, T0 - 5, T0)
        self.run_for(30)
        del self.net.dex[M1]                                                # one coin loses its price, two keep theirs
        self.run_for(540, 5)
        self.assertEqual(self.unit("s1").g1.state, "open")
        self.run_for(120, 5)
        c = self.unit("s1").g1.close
        self.assertEqual((c["why"], c["net"]), ("dead_noprice", -100.0))
        self.assertEqual(self.unit("s2").g1.state, "open")
        self.assertEqual(self.eng.counts()["outages"], 0)                   # it was never an outage


class Outage(Base):
    def go_down(self):
        self.net.dex_fail = self.net.gk_fail = True

    def come_back(self):
        self.net.dex_fail = self.net.gk_fail = False

    def test_outage_rule_needs_3_mints_or_both_sources_failing(self):
        r = S.Reader(self.net, self.clock, self.clock.sleep)
        self.assertFalse(r.read([M1, M2])["outage"])                        # clean empty answers for 2 mints: coin facts
        self.assertTrue(r.read([M1, M2, M3])["outage"])                     # 3 mints, none priced
        self.net.both(M2, 1.0, 20000)
        self.assertFalse(r.read([M1, M2, M3])["outage"])                    # one priced
        self.go_down()
        self.assertTrue(r.read([M1])["outage"])                             # both sources failed, any number of mints
        self.come_back()
        self.net.dex_fail = True
        self.net.gk[M1] = (1.0, 20000)
        o = r.read([M1])
        self.assertFalse(o["outage"])                                       # only DexScreener failed; Gecko answered
        self.assertEqual(o["prices"][M1]["src"], "gecko")

    def open_one(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(10)

    def test_outage_up_to_2_minutes_pauses_and_voids_nothing(self):
        self.open_one()
        self.run_for(45, 5)
        t_last = self.unit().g1.last_px
        self.go_down()
        self.run_for(100, 5)                                                # 100 s outage
        self.assertEqual(self.eng.cur is not None, True)
        self.come_back()
        del self.net.dex[M1]                                                # then this coin has no price (a coin fact)
        self.run_for(30, 5)                                                 # the next read ends the outage
        self.assertEqual(self.eng.cur, None)
        self.assertFalse(self.unit().void)
        self.assertEqual(self.unit().g1.state, "open")                      # nothing fired during the outage
        self.run_for(600, 5)
        c = self.unit().g1.close
        self.assertEqual(c["why"], "dead_noprice")
        # 600 s of no price, outage time left out: it closes about 100 s later than without the pause
        self.assertGreaterEqual(c["t"] - t_last, 600 + 95)
        self.assertEqual(self.eng.counts()["voided"], 0)

    def test_outage_over_2_minutes_voids_both_legs(self):
        self.open_one()
        self.run_for(45, 5)
        self.go_down()
        self.run_for(150, 5)
        self.come_back()
        self.run_for(10, 5)
        u = self.unit()
        self.assertTrue(u.void)
        self.assertEqual((u.g1.state, u.ctl.state), ("void", "void"))
        self.assertEqual(self.eng.counts()["voided"], 1)
        self.assertEqual(self.eng.counts()["resolved_units"], 0)
        self.assertEqual(self.eng.counted(), [])
        self.assertIsNone(u.g1.close)                                       # no exit fired for it
        n = len(self.events())
        self.run_for(300, 5)
        self.assertEqual(len(self.events()), n)                             # a voided unit is not read again

    def test_a_graduation_whose_entry_window_met_a_long_outage_is_never_a_unit(self):
        self.go_down()
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(10, 5)
        self.run_for(150, 5)
        self.come_back()
        self.net.both(M1, 1.0, 20000)
        self.run_for(40, 5)
        g = self.unit().g1
        self.assertEqual((g.state, g.close["why"]), ("nofill", "outage"))
        self.assertEqual(self.eng.counts()["g1_outage"], 1)
        self.assertEqual(self.eng.counted(), [])

    def test_the_entry_window_does_not_run_during_a_short_outage(self):
        self.go_down()
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(10, 5)
        self.run_for(80, 5)                                                 # 90 s of window gone inside an outage
        self.come_back()
        self.net.both(M1, 1.0, 20000)
        self.run_for(20, 5)                                                 # a price arrives at about t_det + 100 s
        self.assertEqual(self.unit().g1.state, "open")                      # still a fill: outage time is not counted

    def test_the_control_waiting_for_its_read_in_an_outage_voids_the_unit(self):
        self.open_one()
        self.run_for(3700, 10)                                              # G1 closes at its time exit
        self.assertEqual(self.unit().g1.state, "closed")
        due = self.unit().ctl.base
        self.run_for(due - self.clock.t - 20, 10)
        self.go_down()
        self.run_for(200, 10)                                               # outage across the control's due time
        self.come_back()
        self.run_for(20, 10)
        self.assertTrue(self.unit().void)


class Control(Base):
    def test_control_with_no_price_holds_cash(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(3700, 10)
        due = self.unit().ctl.base
        del self.net.dex[M1]                                                # no price when the control's read is due
        self.run_for(due - self.clock.t + 150, 10)
        c = self.unit().ctl
        self.assertEqual(c.state, "cash")
        self.assertEqual(self.unit().net("ctl"), 0.0)
        self.assertTrue(self.unit().resolved)                               # a cash control still resolves the unit
        k = self.eng.counts()
        self.assertEqual((k["ctl_cash"], k["resolved_units"]), (1, 1))

    def test_control_trades_like_g1_from_its_own_entry(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(S.D_MAX + 3700 + 60, 10)
        u = self.unit()
        self.assertEqual((u.g1.state, u.ctl.state), ("closed", "closed"))
        self.assertGreaterEqual(u.ctl.entry["t"], u.t_chain + u.d + 3)
        self.assertEqual(u.ctl.close["why"], "time")
        self.assertEqual(u.net("ctl"), u.net("g1"))                         # a flat price: the same net

    def test_seed_is_27_and_the_signature_and_survives_a_restart(self):
        d = S.control_delay("sigA")
        self.assertEqual(d, round(random.Random("27:sigA").uniform(600, 14400), 3))
        self.assertTrue(600 <= d <= 14400)
        self.assertNotEqual(d, S.control_delay("sigB"))
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "sigA", M1, T0 - 5, T0)
        self.run_for(20)
        self.assertEqual(self.eng.units["sigA"].d, d)
        again = self.engine()                                               # a restart rebuilds the same draw
        self.assertEqual(again.units["sigA"].d, d)
        self.assertEqual(again.units["sigA"].ctl.base, T0 - 5 + d)


class Restart(Base):
    def test_a_restart_makes_no_duplicate_line(self):
        self.net.both(M1, 1.0, 20000)
        self.net.both(M2, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        grad(self.home, "s2", M2, T0 - 5, T0)
        self.run_for(100, 5)
        before = self.events()
        ids = [r["id"] for r in before]
        self.assertEqual(len(ids), len(set(ids)))
        eng2 = self.engine()                                                # re-reads grads.jsonl from the start
        self.run_for(10, 5, eng2)
        after = self.events()
        self.assertEqual([r["id"] for r in after][:len(ids)], ids)
        self.assertEqual(len({r["id"] for r in after}), len(after))
        self.assertEqual(eng2.counts()["graduations"], 2)
        self.assertEqual(eng2.units["s1"].g1.state, "open")

    def test_the_log_keeps_the_first_row_for_an_id(self):
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.eng.tail()
        self.assertFalse(self.eng.emit({"ev": "grad", "id": "grad:s1", "sig": "s1", "mint": "X", "t_chain": 1.0, "t_det": 2.0,
                                        "lag": 1, "status": "new"}))
        self.assertEqual(self.unit().mint, M1)

    def test_state_json_is_replaced_atomically_and_holds_no_rule(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(20)
        self.eng.save()
        st = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(st["heartbeat"], self.clock.t)
        self.assertFalse((self.home / "state.json.tmp").exists())
        self.clock.t += 300
        e2 = self.engine()                                                  # our own downtime is an outage span (27.1)
        self.assertEqual(e2.counts()["gaps"], 1)
        self.assertTrue(e2.units["s1"].void)


def raw(home, rows):
    with open(Path(home) / "events.jsonl", "a", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def beat(home, t):
    (Path(home) / "state.json").write_text(json.dumps({"heartbeat": t, "last_px": {}}), encoding="utf-8")


def g_rows(sig, mint, tc, fill=True, close=False, due=None):
    r = [{"ev": "grad", "id": "grad:" + sig, "sig": sig, "mint": mint, "t_chain": tc, "t_det": tc + 5, "lag": 5, "status": "new"}]
    if fill:
        due = tc + 5000 if due is None else due
        r.append({"ev": "fill", "id": sig + ":g1:fill", "sig": sig, "leg": "g1", "t": tc + 6, "px": 1.0, "liq": 20000,
                  "fill": 1.02, "src": "dex"})
        r.append({"ev": "ctl_draw", "id": sig + ":ctl:draw", "sig": sig, "d": due - tc, "due": due})
    if close:
        r.append({"ev": "close", "id": sig + ":g1:close", "sig": sig, "leg": "g1", "t": tc + 3606, "why": "time", "net": -3.8})
    return r


class Gap(Base):
    """27.1: our own downtime (heartbeat to restart) is an outage of that span."""

    def test_a_gap_of_90_s_only_pauses_the_clocks(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(45, 5)
        self.eng.save()
        t_beat = self.clock.t
        self.clock.t += 90
        e2 = self.engine()
        u = e2.units["s1"]
        self.assertFalse(u.void)
        self.assertEqual(u.g1.state, "open")
        self.assertEqual(e2.counts()["gaps"], 1)
        self.assertIsNone(e2.cur)
        self.assertEqual(e2.eff(t_beat, t_beat + 90), 0)                    # the span runs no clock
        self.assertEqual(e2.eff(t_beat - 10, t_beat + 100), 20)
        self.assertEqual(e2.counts()["voided"], 0)

    def test_a_gap_of_15_s_or_less_is_not_a_gap(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(20, 5)
        self.eng.save()
        self.clock.t += 15
        self.assertEqual(self.engine().counts()["gaps"], 0)

    def test_a_gap_over_2_minutes_voids_open_and_due_waiting_legs_only(self):
        beat(self.home, T0 + 900)
        raw(self.home, g_rows("uA", M1, T0 - 100, close=True, due=T0 + 1000)                    # control due during the gap
            + g_rows("uB", M2, T0 - 90, close=True, due=T0 + 2000)                              # control due after the gap
            + g_rows("uC", M3, T0 + 845, fill=False)                                            # G1 still waiting
            + g_rows("uD", "MintD" + "1" * 30, T0 + 100))                                       # G1 open
        self.clock.t = T0 + 1200                                                                # a 300 s gap
        e = self.engine()
        a, b, c, d = (e.units[s] for s in ("uA", "uB", "uC", "uD"))
        self.assertTrue(a.void)
        self.assertEqual(a.ctl.state, "void")                                                   # voided, not cash
        self.assertFalse(b.void)
        self.assertEqual(b.ctl.state, "wait")
        self.assertFalse(c.void)
        self.assertEqual((c.g1.state, c.g1.close["why"]), ("nofill", "outage"))                 # never a unit
        self.assertTrue(d.void)
        k = e.counts()
        self.assertEqual((k["voided"], k["g1_outage"], k["gaps"]), (2, 1, 1))
        self.assertEqual(e.counted(), [])

    def test_a_gap_does_not_repeat_on_the_next_start(self):
        beat(self.home, T0 + 900)
        raw(self.home, g_rows("uD", M1, T0 + 100))
        self.clock.t = T0 + 1200
        n = len(self.engine().log.rows())
        e2 = self.engine()                                                  # the heartbeat file is still the old one
        self.assertEqual(len(e2.log.rows()), n)
        self.assertEqual(e2.counts()["voided"], 1)

    def test_an_open_provider_outage_continues_through_the_gap(self):
        beat(self.home, T0 + 900)
        raw(self.home, g_rows("uD", M1, T0 + 100) + [{"ev": "outage", "id": "outage:%.3f" % (T0 + 880), "t": T0 + 880}])
        self.clock.t = T0 + 1200
        e = self.engine()
        self.assertEqual(e.cur, T0 + 880)
        self.assertEqual(e.counts()["gaps"], 0)
        self.assertFalse(e.units["uD"].void)                                # voided when the first good read ends it


class Parsers(Base):
    def test_gecko_parser_on_the_live_shape(self):
        bonk = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
        live = {"data": [{"id": "solana_" + bonk, "type": "token",
                          "attributes": {"address": bonk, "price_usd": "0.000002131689944"},
                          "relationships": {"top_pools": {"data": [{"id": "solana_5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9",
                                                                     "type": "pool"}]}}}],
                "included": [{"id": "solana_5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9", "type": "pool",
                              "attributes": {"reserve_in_usd": "217216.9352",
                                             "address": "5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9"},
                              "relationships": {"dex": {"data": {"id": "raydium", "type": "dex"}}}}]}
        out, failed = S.gecko_prices([bonk], lambda url: live, S.C.Pacer(10, 60.0, self.clock, self.clock.sleep))
        self.assertFalse(failed)
        self.assertEqual(out[bonk], {"px": 2.131689944e-06, "liq": 217216.9352, "src": "gecko", "dex": "raydium",
                                     "pair": "5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9"})

    def test_gecko_token_without_a_pool_reserve_is_no_price(self):
        live = {"data": [{"attributes": {"address": M1, "price_usd": "1.0"},
                          "relationships": {"top_pools": {"data": []}}}], "included": []}
        out, _ = S.gecko_prices([M1], lambda url: live, S.C.Pacer(10, 60.0, self.clock, self.clock.sleep))
        self.assertEqual(out, {})


def curve(m, liq=50000, px=9.0):
    return {"baseToken": {"address": m}, "priceUsd": str(px), "dexId": "pumpfun", "pairAddress": "curve_" + m[:6],
            "liquidity": {"usd": liq}}


class Run1Fixes(Base):
    """27.2: curve pairs are never read; an entry read needs liquidity >= $1,000; dexId and pair are logged."""

    def test_dexscreener_curve_pair_is_ignored_even_when_it_has_more_liquidity(self):
        self.net.both(M1, 1.0, 8000)
        self.net.extra[M1] = [curve(M1)]
        out = S.Reader(self.net, self.clock, self.clock.sleep).read([M1])
        q = out["prices"][M1]
        self.assertEqual((q["px"], q["liq"], q["dex"], q["pair"]), (1.0, 8000, "pumpswap", "pair_" + M1[:6]))

    def test_a_mint_with_only_a_curve_pair_has_no_dexscreener_price(self):
        self.net.extra[M1] = [curve(M1)]
        out = S.Reader(self.net, self.clock, self.clock.sleep).read([M1])
        self.assertEqual(out["prices"], {})
        self.assertTrue(self.net.gk_calls)                                  # the fallback is asked, as for any missing price

    def test_geckoterminal_curve_pool_is_ignored(self):
        self.net.gk[M1] = (1.0, 5000)
        self.net.gk_dex[M1] = "pump-fun"
        out = S.Reader(self.net, self.clock, self.clock.sleep).read([M1])
        self.assertEqual(out["prices"], {})
        self.net.gk_dex[M1] = "pumpswap"
        q = S.Reader(self.net, self.clock, self.clock.sleep).read([M1])["prices"][M1]
        self.assertEqual((q["src"], q["dex"], q["pair"]), ("gecko", "pumpswap", "gpool_" + M1[:6]))

    def test_the_3_low_liquidity_fills_of_run_0_are_not_taken(self):
        for i, (m, liq) in enumerate(((M1, 39.23), (M2, 7.96), (M3, 14.09)), 1):
            self.net.both(m, 3e-8, liq)
            grad(self.home, "s%d" % i, m, T0 - 5, T0)
        self.run_for(130, 5)
        for s in ("s1", "s2", "s3"):
            self.assertEqual((self.unit(s).g1.state, self.unit(s).g1.close["why"]), ("nofill", "no_price"))
        k = self.eng.counts()
        self.assertEqual((k["g1_fills"], k["g1_no_price"]), (0, 3))
        self.assertEqual(k["outages"], 0)                                   # priced, just too thin: not an outage

    def test_the_leg_keeps_waiting_inside_the_window_and_fills_when_liquidity_arrives(self):
        self.net.both(M1, 1.0, 500)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(50, 5)
        self.assertEqual(self.unit().g1.state, "wait")
        self.net.both(M1, 1.0, 12000)
        self.run_for(30, 5)
        self.assertEqual(self.unit().g1.state, "open")
        self.assertEqual(self.unit().g1.entry["liq"], 12000)

    def test_exactly_1000_counts_and_a_thin_dex_entry_falls_back_to_gecko(self):
        self.net.both(M1, 1.0, 1000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.net.dex[M2] = (1.0, 40)                                        # thin on DexScreener
        self.net.gk[M2] = (1.0, 9000)                                       # fine on GeckoTerminal
        grad(self.home, "s2", M2, T0 - 5, T0)
        self.run_for(30, 5)
        self.assertEqual(self.unit("s1").g1.entry["liq"], 1000)
        e = self.unit("s2").g1.entry
        self.assertEqual((e["src"], e["liq"]), ("gecko", 9000))

    def test_a_control_with_only_a_thin_pool_is_cash(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(3700, 10)
        due = self.unit().ctl.base
        self.net.both(M1, 1.0, 300)                                         # priced, but under the entry floor
        self.run_for(due - self.clock.t + 150, 10)
        self.assertEqual(self.unit().ctl.state, "cash")
        self.assertEqual(self.unit().net("ctl"), 0.0)

    def test_exits_are_unchanged_a_thin_pool_after_entry_is_a_dead_pool(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(10)
        self.net.both(M1, 1.0, 300)
        self.run_for(40)
        self.assertEqual((self.unit().g1.close["why"], self.unit().g1.close["net"]), ("dead_pool", -100.0))

    def test_dex_and_pair_are_logged_on_every_fill_and_close(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(10)
        self.net.both(M1, 1.0, 9000)
        self.run_for(40)
        ev = {(r["ev"], r.get("leg")): r for r in self.events() if r["ev"] in ("fill", "close")}
        for k in (("fill", "g1"), ("close", "g1")):
            self.assertEqual((ev[k]["dex"], ev[k]["pair"]), ("pumpswap", "pair_" + M1[:6]))

    def test_the_floor_does_not_make_an_outage(self):
        for m in (M1, M2, M3):
            self.net.both(m, 1.0, 20)
        o = S.Reader(self.net, self.clock, self.clock.sleep).read([M1, M2, M3], entry=[M1, M2, M3])
        self.assertFalse(o["outage"])
        self.assertEqual(o["entry"], {})
        self.assertEqual(len(o["prices"]), 3)


class Status(Base):
    def test_p90_gap_between_price_reads(self):
        t = T0
        for d in [10] * 5 + [12, 14, 16, 18, 20, 100]:
            t += d
            self.eng.reads.add({"id": "read:%.3f" % t, "t": t, "n": 3, "outage": False})
        self.assertEqual(self.eng.read_gap_p90_s(), 20.0)                   # 11 gaps: the p90 is the 10th smallest
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.assertIsNone(S.Engine(d).read_gap_p90_s())                     # under 2 reads: none

    def test_reads_are_logged_by_the_engine(self):
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "s1", M1, T0 - 5, T0)
        self.run_for(200, 5)
        self.assertGreaterEqual(len(self.eng.reads.ids), 5)
        g = self.eng.read_gap_p90_s()
        self.assertTrue(15 <= g <= 30)


class Caps(Base):
    def test_at_most_10_calls_a_minute_per_source_and_30_addresses_a_call(self):
        mints = ["Mint%03d" % i + "1" * 30 for i in range(100)]
        r = S.Reader(self.net, self.clock, self.clock.sleep)
        for _ in range(6):
            r.read(mints)                                                   # 4 DexScreener calls and 4 GeckoTerminal each
        for calls in (self.net.dex_calls, self.net.gk_calls):
            self.assertEqual(len(calls), 24)
            for i, t in enumerate(calls):
                self.assertLessEqual(sum(1 for x in calls if t - 60 < x <= t), 10)
        self.assertTrue(all(n <= 30 for n in self.net.gk_sizes))
        self.assertEqual(sorted(set(self.net.gk_sizes)), [10, 30])


def synth(home, rows):
    """Write finished units straight into events.jsonl: rows = [(t_chain, g1_net, ctl_net or None for cash, voided)]."""
    out, n = [], 0
    for tc, g, c, void in rows:
        n += 1
        sig, mint = "u%04d" % n, "M%04d" % n + "1" * 30
        out.append({"ev": "grad", "id": "grad:" + sig, "sig": sig, "mint": mint, "t_chain": tc, "t_det": tc + 5, "lag": 5,
                    "status": "new"})
        out.append({"ev": "fill", "id": sig + ":g1:fill", "sig": sig, "leg": "g1", "t": tc + 6, "px": 1.0, "liq": 20000,
                    "fill": 1.02, "src": "dex"})
        out.append({"ev": "ctl_draw", "id": sig + ":ctl:draw", "sig": sig, "d": 1000.0, "due": tc + 1000})
        if void:
            out.append({"ev": "void", "id": sig + ":void", "sig": sig, "t": tc + 50, "outage": tc + 10})
            continue
        out.append({"ev": "close", "id": sig + ":g1:close", "sig": sig, "leg": "g1", "t": tc + 3606, "why": "time", "net": g})
        if c is None:
            out.append({"ev": "cash", "id": sig + ":ctl:cash", "sig": sig, "leg": "ctl", "t": tc + 1130, "net": 0.0})
        else:
            out.append({"ev": "fill", "id": sig + ":ctl:fill", "sig": sig, "leg": "ctl", "t": tc + 1004, "px": 1.0,
                        "liq": 20000, "fill": 1.02, "src": "dex"})
            out.append({"ev": "close", "id": sig + ":ctl:close", "sig": sig, "leg": "ctl", "t": tc + 4604, "why": "time",
                        "net": c})
    with open(Path(home) / "events.jsonl", "a", encoding="utf-8", newline="\n") as f:
        for r in out:
            f.write(json.dumps(r) + "\n")


def good(k, start=T0, step=100):
    """k units where G1 beats its control in every slice."""
    return [(start + i * step, 10.0 + (i % 5), -5.0 - (i % 3), False) for i in range(k)]


class Looks(Base):
    def setUp(self):
        super().setUp()
        for name, v in (("LOOKS", (20, 40, 60)), ("DEV_N", 60), ("HOLD_N", 120), ("BOOT", 400)):
            p = mock.patch.object(S, name, v)
            p.start()
            self.addCleanup(p.stop)

    def test_n_must_be_one_of_the_looks(self):
        with self.assertRaises(SystemExit):
            S.look(self.home, 21)

    def test_refuses_when_not_ready(self):
        synth(self.home, good(19))
        with self.assertRaises(SystemExit) as cm:
            S.look(self.home, 20)
        self.assertIn("not ready", str(cm.exception))
        self.assertFalse((self.home / "look-20.json").exists())

    def test_refuses_while_an_earlier_unit_is_still_open(self):
        synth(self.home, good(25))
        self.net.both(M1, 1.0, 20000)
        grad(self.home, "early", M1, T0 - 10, T0 - 5)                       # an earlier graduation, entry still pending
        e = self.engine()
        e.tail()
        with self.assertRaises(SystemExit) as cm:
            S.look(self.home, 20)
        self.assertIn("still open", str(cm.exception))

    def test_runs_once_and_refuses_a_second_time(self):
        synth(self.home, good(25))
        rep = S.look(self.home, 20)
        self.assertTrue(rep["pass"])
        self.assertEqual(rep["n"], 20)
        self.assertTrue((self.home / "look-20.json").exists())
        with self.assertRaises(SystemExit) as cm:
            S.look(self.home, 20)
        self.assertIn("each look runs once", str(cm.exception))

    def test_the_checks_and_a_failing_look(self):
        rows = [(T0 + i * 100, -3.0, -1.0, False) for i in range(25)]
        synth(self.home, rows)
        rep = S.look(self.home, 20)
        self.assertFalse(rep["pass"])
        self.assertFalse(rep["c1_mean_median_above_0"])
        self.assertFalse(rep["c4_gain_bound_above_0"])
        self.assertEqual(rep["cash_controls"], 0)

    def test_mean_without_the_best_3_is_a_check(self):
        nets = [300.0] * 3 + [1.0] * 9 + [-20.0] * 8                        # mean and median above 0 only thanks to 3 units
        synth(self.home, [(T0 + i * 100, g, -5.0, False) for i, g in enumerate(nets)])
        rep = S.look(self.home, 20)
        self.assertTrue(rep["c1_mean_median_above_0"])
        self.assertFalse(rep["c2_mean_without_best3_above_0"])
        self.assertFalse(rep["pass"])

    def test_3_of_4_slices_is_a_check(self):
        nets = [5.0] * 5 + [-1.0] * 15                                      # only the first slice is positive
        synth(self.home, [(T0 + i * 100, g, -9.0, False) for i, g in enumerate(nets)])
        rep = S.look(self.home, 20)
        self.assertEqual(rep["slices_positive"], 1)
        self.assertFalse(rep["c3_slices_3_of_4"])
        self.assertFalse(rep["pass"])

    def test_cash_controls_count_as_zero_and_are_reported(self):
        rows = [(T0 + i * 100, 4.0, None if i % 2 else -1.0, False) for i in range(25)]
        synth(self.home, rows)
        rep = S.look(self.home, 20)
        self.assertEqual(rep["cash_controls"], 10)
        self.assertAlmostEqual(rep["ctl_mean"], (10 * 0 + 10 * -1.0) / 20)

    def test_voided_over_20_percent_fails_the_look(self):
        rows = good(30)
        for i in (2, 5, 9, 11, 14, 17, 21):                                 # 7 voided in the first 27 graduations
            rows[i] = (rows[i][0], 0, 0, True)
        synth(self.home, rows)
        rep = S.look(self.home, 20)
        self.assertEqual(rep["voided"], 7)                                  # voided up to the 20th counted unit
        self.assertGreater(rep["voided_share"], 0.20)
        self.assertFalse(rep["c5_voided_within_20pct"])
        self.assertFalse(rep["pass"])

    def test_voided_units_do_not_count_toward_the_block(self):
        rows = good(30)
        rows[3] = (rows[3][0], 0, 0, True)
        synth(self.home, rows)
        rep = S.look(self.home, 20)
        self.assertEqual(rep["n"], 20)
        self.assertEqual(rep["voided"], 1)
        units = self.engine().counted()
        self.assertEqual(len(units), 29)
        self.assertNotIn("u0004", [u.sig for u in units[:20]])

    def test_holdout_needs_a_dev_pass_then_runs_once(self):
        synth(self.home, good(130))
        with self.assertRaises(SystemExit) as cm:
            S.holdout(self.home)
        self.assertIn("no dev look has passed", str(cm.exception))
        S.look(self.home, 20)                                               # passes
        h = S.holdout(self.home)
        self.assertEqual(h["n"], 60)                                        # units 61 to 120
        self.assertEqual(h["q"], S.Q_HOLD)
        self.assertEqual(h["dev_passed_at"], [20])
        with self.assertRaises(SystemExit):
            S.holdout(self.home)

    def test_holdout_stays_closed_when_the_dev_looks_fail(self):
        synth(self.home, [(T0 + i * 100, -3.0, -1.0, False) for i in range(130)])
        for n in (20, 40, 60):
            self.assertFalse(S.look(self.home, n)["pass"])
        with self.assertRaises(SystemExit):
            S.holdout(self.home)
        self.assertFalse((self.home / "holdout.json").exists())

    def test_bootstrap_is_reproducible_and_uses_whole_coins(self):
        synth(self.home, good(30))
        us = self.engine().counted()
        a, b = S.bootstrap_lo(us, S.Q_DEV, 300), S.bootstrap_lo(us, S.Q_DEV, 300)
        self.assertEqual(a, b)
        self.assertGreater(a, 0)

    def test_status_is_counts_only(self):
        synth(self.home, good(5))
        c = self.engine().counts()
        self.assertTrue(all(isinstance(v, int) for v in c.values()))
        self.assertFalse(any(k in c for k in ("mean", "net", "gain", "return")))


class Constants(unittest.TestCase):
    def test_section_27_numbers(self):
        self.assertEqual((S.SEED, S.LOOKS, S.DEV_N, S.HOLD_N, S.BOOT), (27, (500, 1000, 1500), 1500, 3000, 10000))
        self.assertAlmostEqual(S.Q_DEV, 0.05 / 3)
        self.assertEqual((S.Q_HOLD, S.VOID_MAX, S.HOLD_S, S.D_MIN, S.D_MAX), (0.05, 0.20, 3600, 600, 14400))
        self.assertEqual((S.MISSED_S, S.ENTRY_WINDOW_S, S.GRACE_S, S.DEAD_RUN_S, S.DEAD_LIQ), (120, 120, 120, 600, 1000))
        self.assertEqual((S.CALLS_PER_MIN, S.PER_CALL, S.OUTAGE_MIN_MINTS, S.VOID_AFTER_S), (10, 30, 3, 120))


if __name__ == "__main__":
    unittest.main()
