"""CF1, filtered consensus (research/copy/cf1.py, docs/MEME.md section 24). Synthetic calls in temp folders; no network:
DexScreener and RugCheck answer from memory, and any other URL fails the test."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from research.copy import common as C
from research.copy import cf1 as CF
from research.copy import fastpath as F


def mint(i):
    return "Mint" + "abcdefghijkmnopqrstuvwxyz"[i] + "1" * 35


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(s, 0)


class Web:
    """DexScreener and RugCheck from dicts. dex[mint] = (px, liq, created_s) or None (no pair)."""

    def __init__(self):
        self.dex, self.rug, self.urls, self.times, self.clock = {}, {}, [], [], None

    def __call__(self, url, body=None, timeout=20):
        self.urls.append(url)
        self.times.append(self.clock() if self.clock else None)
        if url.startswith("https://api.dexscreener.com/tokens/v1/solana/"):
            out = []
            for m in url.rsplit("/", 1)[1].split(","):
                v = self.dex.get(m)
                if v:
                    px, liq, made = v
                    out.append({"baseToken": {"address": m, "symbol": "S" + m[4]}, "priceUsd": str(px) if px else None,
                                "liquidity": {"usd": liq}, "pairCreatedAt": made * 1000 if made else None,
                                "pairAddress": "pool" + m[4], "dexId": "pumpswap"})
            return out
        if url.startswith("https://api.rugcheck.xyz/"):
            v = self.rug.get(url.split("/")[-3])
            if v is None:
                raise RuntimeError("HTTP 500")
            return v
        raise AssertionError("unexpected URL " + url)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.home = self.dir / "cf1"
        self.calls = self.dir / "calls.jsonl"
        self.clk, self.web = Clock(), Web()
        self.web.clock = self.clk
        self.checks, self.marks, self.n = {}, {}, 0
        self.eng = self.make()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self):
        return CF.Engine(self.home, calls=self.calls, http=self.web, clock=self.clk, rugs=lambda m: self.marks.get(m),
                         mint_check=lambda m: self.checks.get(m), log=lambda m: None,
                         pace=C.Pacer(CF.DEX_PER_MIN, 60.0, clock=self.clk, sleep=self.clk.sleep))

    def call(self, i, m, side="buy", first=True, arm="C1", dt=0.0, rugs=None):
        self.n += 1
        F.append_atomic(self.calls, {"id": "c%d" % self.n, "tag": "C1-%02d" % i, "arm": arm, "mint": m, "side": side,
                                     "first_buy": first and side == "buy", "t_chain": self.clk.t + dt - 2,
                                     "t_push": self.clk.t + dt, "symbol": "S" + m[4], "creator_rugs": rugs})

    def consensus(self, m, k=5, gap=60.0):
        for i in range(k):
            self.call(i + 1, m)
            if i < k - 1:
                self.clk.t += gap
        self.eng.poll_calls()

    def good(self, m, px=1.0, liq=50_000.0, age=7200.0):
        self.web.dex[m] = (px, liq, self.clk.t - age)
        self.checks[m] = []

    def enter(self, m):
        self.clk.t += 3
        self.eng.step()
        return F.read_rows(self.home / CF.SIGNALS)[-1]

    def run_for(self, seconds, every=1.0):
        end = self.clk.t + seconds
        while self.clk.t < end:
            self.clk.t += every
            self.eng.step()


class Signals(Base):
    def test_five_c1_wallets_in_ten_minutes_make_one_signal(self):
        m = mint(1)
        self.consensus(m, 4, 120)
        self.assertEqual(self.eng.pending, {})
        self.clk.t += 100
        self.call(5, m)
        self.eng.poll_calls()
        self.assertEqual(len(self.eng.pending), 1)
        s = list(self.eng.pending.values())[0]
        self.assertEqual(s["tags"], ["C1-01", "C1-02", "C1-03", "C1-04", "C1-05"])
        self.assertEqual(s["t_signal"], self.clk.t)

    def test_random_arm_late_window_and_repeat_buys_never_count(self):
        m = mint(2)
        for i in range(3):
            self.call(i + 1, m)
        self.call(4, m, arm="random")
        self.call(1, m, first=False)                                # a second buy by the same wallet
        self.eng.poll_calls()
        self.assertEqual(self.eng.pending, {})
        self.clk.t += 601
        self.call(5, m)
        self.call(6, m)
        self.eng.poll_calls()
        self.assertEqual(self.eng.pending, {})                      # 3 + 2, more than 10 minutes apart

    def test_quiet_24h_after_a_signal(self):
        m = mint(3)
        self.good(m)
        self.consensus(m)
        self.enter(m)
        for i in range(6, 11):
            self.call(i, m)
        self.eng.poll_calls()
        self.assertEqual(self.eng.pending, {})

    def test_history_before_the_start_is_never_traded_and_a_late_signal_is_missed(self):
        m, n = mint(4), mint(5)
        for i in range(5):
            self.call(i + 1, m, dt=-5000)                           # before the start: memory only
        self.eng.poll_calls()
        self.assertEqual(self.eng.pending, {})
        self.assertEqual(F.read_rows(self.home / CF.SIGNALS), [])
        for i in range(5):
            self.call(i + 1, n)
        self.clk.t += 121                                           # CF1 reads it 121 s after the signal
        self.eng.poll_calls()
        rows = F.read_rows(self.home / CF.SIGNALS)
        self.assertEqual([r["status"] for r in rows], ["missed"])
        self.assertEqual(self.eng.pending, {})

    def test_restart_keeps_the_start_and_the_open_position_and_writes_no_duplicate(self):
        m = mint(6)
        self.good(m)
        self.consensus(m)
        self.enter(m)
        start = self.eng.start
        self.clk.t += 50
        eng2 = self.make()
        eng2.poll_calls()                                           # replays the whole file
        self.assertEqual(eng2.start, start)
        self.assertEqual(list(eng2.open), list(self.eng.open))
        self.assertEqual(eng2.pending, {})
        self.assertEqual(len(F.read_rows(self.home / CF.SIGNALS)), 1)


class Filters(Base):
    def test_all_pass_enters_every_line_at_the_first_read_3s_after_the_signal(self):
        m = mint(1)
        self.good(m)
        self.consensus(m)
        t_sig = self.clk.t
        self.clk.t += 2
        self.assertFalse(self.eng.step())                           # not before 3 s
        s = self.enter(m)
        self.assertEqual(s["status"], "entered")
        self.assertGreaterEqual(s["entry"]["t"], t_sig + 3)
        self.assertEqual(s["lines"], {"cf1": True, "unfiltered": True, "age_only": True})
        self.assertIsNone(s["first_fail"])
        self.assertAlmostEqual(s["entry"]["fill"], 1.0 * (1 + 0.0175 + 20 / 25_000))

    def test_each_filter_alone(self):
        cases = {"age": lambda m: self.good(m, age=1799), "liquidity": lambda m: self.good(m, liq=4999),
                 "can_sell": lambda m: (self.good(m), self.checks.update({m: ["freeze authority is set"]})),
                 "no_rug": lambda m: (self.good(m), self.marks.update({m: {"pulled": 1, "crash": 0, "rugcheck": 0}}))}
        for k, (f, setup) in enumerate(cases.items()):
            m = mint(k + 1)
            self.consensus(m)
            setup(m)                                                # pool age counted from the signal
            s = self.enter(m)
            self.assertFalse(s["filters"][f]["pass"], f)
            self.assertEqual([g for g in CF.FILTERS if not s["filters"][g]["pass"]], [f])
            self.assertEqual(s["first_fail"], f)
            self.assertFalse(s["lines"]["cf1"])
            self.assertTrue(s["lines"]["unfiltered"])
            self.assertEqual(s["lines"]["age_only"], f != "age")
            self.clk.t += 1000

    def test_a_member_sell_written_before_the_signal_fails_no_seller(self):
        m = mint(7)
        self.good(m)
        for i in range(4):
            self.call(i + 1, m)
        self.call(2, m, side="sell")
        self.call(9, mint(8), side="sell")                          # another coin: no effect
        self.call(5, m)
        self.eng.poll_calls()
        s = self.enter(m)
        self.assertEqual(s["filters"]["no_seller"], {"pass": False, "sellers": ["C1-02"]})

    def test_a_sell_after_the_signal_does_not_count(self):
        m = mint(9)
        self.good(m)
        self.consensus(m)
        self.call(1, m, side="sell")
        self.eng.poll_calls()
        self.assertTrue(self.enter(m)["filters"]["no_seller"]["pass"])

    def test_can_sell_falls_back_to_rugcheck_and_unknown_fails(self):
        m, n = mint(10), mint(11)
        self.good(m)
        self.good(n)
        del self.checks[m], self.checks[n]
        self.web.rug[m] = {"risks": []}                             # clear on RugCheck
        self.consensus(m)
        s = self.enter(m)
        self.assertEqual(s["filters"]["can_sell"], {"pass": True, "src": "rugcheck", "why": []})
        self.clk.t += 1000
        self.consensus(n)                                           # RugCheck fails: unknown
        s = self.enter(n)
        self.assertEqual(s["filters"]["can_sell"], {"pass": False, "src": "unknown", "why": None})

    def test_creator_from_the_calls_when_not_cached_and_unknown_passes(self):
        m, n = mint(12), mint(13)
        self.good(m)
        self.good(n)
        for i in range(5):
            self.call(i + 1, m, rugs={"pulled": 0, "crash": 1 if i == 2 else 0, "rugcheck": 0})
        self.eng.poll_calls()
        s = self.enter(m)
        self.assertEqual((s["filters"]["no_rug"]["pass"], s["filters"]["no_rug"]["src"]), (False, "calls"))
        self.clk.t += 1000
        self.consensus(n)
        s = self.enter(n)
        self.assertEqual((s["filters"]["no_rug"]["pass"], s["filters"]["no_rug"]["src"]), (True, "unknown"))

    def test_no_pool_age_fails_age(self):
        m = mint(14)
        self.good(m)
        self.web.dex[m] = (1.0, 50_000.0, None)
        self.consensus(m)
        s = self.enter(m)
        self.assertEqual(s["filters"]["age"], {"pass": False, "age_s": None})

    def test_a_price_without_liquidity_is_no_price(self):
        m = mint(17)
        self.consensus(m)
        self.web.dex[m] = (1.0, None, self.clk.t - 7200)           # 24.1
        self.run_for(70)
        self.assertEqual([r["status"] for r in F.read_rows(self.home / CF.SIGNALS)], ["no_price"])

    def test_no_price_for_60s_means_no_entry_in_any_line(self):
        m = mint(15)
        self.consensus(m)
        self.run_for(70)
        rows = F.read_rows(self.home / CF.SIGNALS)
        self.assertEqual([r["status"] for r in rows], ["no_price"])
        self.assertEqual(self.eng.open, {})

    def test_price_found_after_a_miss_still_enters_inside_60s(self):
        m = mint(16)
        self.consensus(m)
        self.run_for(10)
        self.good(m)
        self.run_for(10)
        self.assertEqual(F.read_rows(self.home / CF.SIGNALS)[-1]["status"], "entered")


class Exits(Base):
    def opened(self, m, px=1.0, liq=50_000.0):
        self.good(m, px, liq)
        self.consensus(m)
        self.enter(m)
        return self.eng.open[next(iter(self.eng.open))]

    def closes(self):
        return F.read_rows(self.home / CF.CLOSES)

    def test_net_formula(self):
        buy = 1.0 * (1 + 0.0175 + 20 / 25_000)
        sell = 1.3 * (1 - 0.0175 - 26 / 25_000)
        self.assertAlmostEqual(CF.net_pct(1.0, 50_000, 1.3, 50_000), round((sell / buy - 1) * 100, 4))

    def test_stop_target_time_liquidity_and_dead(self):
        for k, (move, why) in enumerate([((0.84, 50_000), "stop"), ((1.31, 50_000), "target"), ((1.0, 24_000), "liquidity"),
                                         ((1.0, 900), "dead"), ((0.86, 40_000), "time")]):
            m = mint(k + 1)
            self.opened(m)
            self.web.dex[m] = (move[0], move[1], 0)
            self.run_for(30)
            if why == "time":
                self.assertNotIn(m, [c["mint"] for c in self.closes()])   # -14 %: still open before 60 min
                self.run_for(3600)
            c = self.closes()[-1]
            self.assertEqual((c["mint"], c["why"]), (m, why))
            if why == "dead":
                self.assertEqual(c["net_pct"], -100.0)
            else:
                self.assertEqual(c["net_pct"], CF.net_pct(1.0, 50_000.0, move[0], move[1]))
            self.assertEqual(self.eng.open, {})
            self.clk.t += 1000

    def test_samples_every_20s_and_at_most_10_dex_calls_a_minute(self):
        ms = [mint(i) for i in range(1, 4)]
        for m in ms:
            self.opened(m)
            self.clk.t += 1000                                     # keep each signal on its own
        for m in ms:
            self.web.dex[m] = (1.0, 50_000.0, 0)
        n0 = len(self.web.urls)
        self.run_for(120)
        self.assertEqual(len(self.web.urls) - n0, 6)               # one batched read every 20 s
        self.assertTrue(all("dexscreener" in u for u in self.web.urls[n0:]))
        many = [mint(i) for i in range(5, 20)]
        for i, m in enumerate(many):                               # 15 signals at once, none with a price
            for j in range(5):
                self.call(j + 1, m)
        self.eng.poll_calls()
        t0, n1 = self.clk.t, len(self.web.times)
        while self.clk.t < t0 + 60:
            self.clk.t += 0.5
            self.eng.step()
        times = self.web.times                                     # every DexScreener call of the test
        self.assertGreaterEqual(len(times) - n1, 10)               # busy: the pacer is the limit
        self.assertTrue(all(b - a >= 60 for a, b in zip(times, times[10:])))   # never 11 calls inside 60 s

    def test_no_price_for_10_minutes_is_dead(self):
        m = mint(1)
        self.opened(m)
        self.web.dex[m] = (1.0, None, 0)                           # a price with no liquidity is no price (24.1)
        self.run_for(590)
        self.assertEqual(self.closes(), [])
        self.run_for(30)
        self.assertEqual(self.closes()[-1]["why"], "dead")
        self.assertEqual(self.closes()[-1]["net_pct"], -100.0)

    def test_no_price_at_the_time_limit_and_2_min_after_is_dead(self):
        m = mint(2)
        self.opened(m)
        self.run_for(3500)
        self.web.dex[m] = None
        self.run_for(100 + 110)
        self.assertEqual(self.closes(), [])
        self.run_for(30)
        self.assertEqual(self.closes()[-1]["why"], "dead")


class Telegram(Base):
    def test_off_by_default_on_with_the_file_and_only_for_cf1_entries(self):
        sent = []
        self.eng.tg = lambda title, text: sent.append(text)
        m, n, o = mint(1), mint(2), mint(3)
        self.good(m)
        self.consensus(m)
        self.enter(m)
        self.assertEqual(sent, [])                                 # no telegram.on: nothing
        (self.home / CF.TG_ON).write_text("")
        self.clk.t += 1000
        self.good(n, liq=1000.5)                                   # fails liquidity: no line
        self.consensus(n)
        self.enter(n)
        self.assertEqual(sent, [])
        self.clk.t += 1000
        self.good(o)
        self.consensus(o)
        self.enter(o)
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0].startswith("[CF1] BUY Sd · $1.0000 · liq $50k · 5 wallets · $20 paper"))


class Readout(unittest.TestCase):
    def close(self, i, net, t, lines):
        return {"sig": "s%d" % i, "mint": mint(i % 20), "t_entry": t, "net_pct": net, "lines": lines}

    def test_stats(self):
        tr = [{"t": t, "mint": mint(t % 3), "net": n} for t, n in enumerate([5, -1, 2, 10, -3, 4, 1, 50])]
        s = CF.stats(tr)
        self.assertEqual((s["n"], s["coins"]), (8, 3))
        self.assertEqual(s["mean"], 8.5)
        self.assertEqual(s["mean_no_best3"], (-3 - 1 + 1 + 2 + 4) / 5)
        self.assertEqual(len(s["slices"]), 4)

    def test_summary_counts_filters_and_reasons(self):
        def sig(i, fails, status="entered", cs_why=()):
            f = {k: {"pass": k not in fails} for k in CF.FILTERS}
            f["can_sell"].update(why=list(cs_why) if "can_sell" not in fails else None, src="x")
            f["no_rug"]["src"] = "ledger"
            f["age"]["age_s"] = 10
            return {"id": "s%d" % i, "status": status, "filters": f, "lines": CF.lines_of(f),
                    "first_fail": next((k for k in CF.FILTERS if k in fails), None)}
        sigs = [sig(1, ()), sig(2, ("age", "liquidity")), sig(3, ("can_sell",)), {"id": "s4", "status": "missed"}]
        out = CF.summary(sigs, [])
        self.assertEqual((out["signals"], out["missed"], out["entered"], out["open"]), (4, 1, 3, 3))
        self.assertEqual(out["removed"]["age"], 1)
        self.assertEqual(out["first_fail"]["age"], 1)
        self.assertEqual(out["first_fail"]["liquidity"], 0)
        self.assertEqual(out["why"]["can_sell_unknown"], 1)
        self.assertEqual(out["kept"], {"cf1": 1, "unfiltered": 3, "age_only": 2})


class Looks(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def data(self, n_cf, cf_net, base_net):
        closes, sigs = [], []
        for i in range(n_cf * 3):
            keep = i % 3 == 0
            lines = {"cf1": keep, "unfiltered": True, "age_only": keep}
            closes.append({"sig": "s%d" % i, "mint": "m%d" % (i // 2), "t_entry": float(i), "lines": lines,
                           "net_pct": cf_net(i) if keep else base_net(i)})
            sigs.append({"id": "s%d" % i, "status": "entered", "entry": {"t": float(i)}})
        return closes, sigs

    def test_a_clear_winner_passes_and_a_second_run_is_refused(self):
        closes, sigs = self.data(120, lambda i: 5.0 + (i % 7), lambda i: -10.0 + (i % 5))
        rec = CF.look(self.home, 100, closes, sigs)
        self.assertTrue(rec["pass"], rec["checks"])
        self.assertEqual(rec["cf1"]["n"], 100)
        with self.assertRaises(SystemExit):
            CF.look(self.home, 100, closes, sigs)

    def test_no_gain_over_unfiltered_fails(self):
        closes, sigs = self.data(120, lambda i: 2.0 + (i % 7), lambda i: 2.0 + (i % 7))
        rec = CF.look(self.home, 100, closes, sigs)
        self.assertFalse(rec["checks"]["beats_unfiltered_lo_above_0"])
        self.assertFalse(rec["pass"])

    def test_only_the_four_set_looks_with_enough_closed_trades(self):
        closes, sigs = self.data(120, lambda i: 1.0, lambda i: 0.0)
        for n in (50, 150, 500):
            with self.assertRaises(SystemExit):
                CF.look(self.home, n, closes, sigs)
        with self.assertRaises(SystemExit):
            CF.look(self.home, 200, closes, sigs)                  # only 120 CF1 trades
        sigs.append({"id": "open", "status": "entered", "entry": {"t": 10.5}})
        with self.assertRaises(SystemExit):
            CF.look(self.home, 100, closes, sigs)                  # a signal before the 100th entry is still open
        self.assertFalse(list(self.home.glob("look-*.json")))

    def test_bootstrap_is_seeded(self):
        a = [{"mint": "m%d" % i, "net": float(i % 5)} for i in range(40)]
        b = [{"mint": "m%d" % i, "net": float(i % 3) - 1} for i in range(80)]
        self.assertEqual(CF.bootstrap_lo(a, b, n=500), CF.bootstrap_lo(a, b, n=500))


class Card(Base):
    def test_view_with_no_files_and_after_an_entry_has_no_wallet(self):
        from desk import memecf1 as MV
        empty = MV.view(self.dir / "none", now=self.clk.t)
        self.assertEqual((empty["signals"], empty["running"], empty["telegram"], empty["looks"]), (0, False, False, []))
        m = mint(1)
        self.good(m)
        self.consensus(m)
        self.enter(m)
        self.eng.save()
        v = MV.view(self.home, now=self.clk.t)
        self.assertEqual((v["entered"], v["kept"]["cf1"], v["open"], v["running"]), (1, 1, 1, True))
        self.assertNotIn("wallet", json.dumps(v))


class Frozen(unittest.TestCase):
    def test_section_24_values(self):
        self.assertEqual((CF.CONSENSUS_N, CF.CONSENSUS_WINDOW_S, CF.CONSENSUS_QUIET_S), (5, 600.0, 86400.0))
        self.assertEqual((F.CONSENSUS_N, F.CONSENSUS_WINDOW_S, F.CONSENSUS_QUIET_S), (5, 600.0, 86400.0))   # = [COPY NOW]
        self.assertEqual((CF.MIN_AGE_S, CF.MIN_LIQ, CF.SIZE, CF.STOP, CF.TARGET, CF.HOLD_S), (1800.0, 5000.0, 20.0, -0.15,
                                                                                              0.30, 3600.0))
        self.assertEqual((CF.DELAY_S, CF.SAMPLE_S, CF.DEX_PER_MIN, CF.LOOKS, CF.SEED), (3.0, 20.0, 10, (100, 200, 300, 400), 24))
        self.assertEqual(C.COST_SIDE, 0.0175)
        self.assertEqual(CF.BOOT_Q, 0.00625)                       # 24.1: alpha / 4
        self.assertEqual(CF.bootstrap_lo.__defaults__[-1], 0.00625)

    def test_the_bound_is_the_0_625th_percentile(self):
        a = [{"mint": "m%d" % i, "net": float(i % 9)} for i in range(60)]
        b = [{"mint": "m%d" % i, "net": float(i % 4)} for i in range(120)]
        lo, lo25 = CF.bootstrap_lo(a, b, n=1600), CF.bootstrap_lo(a, b, n=1600, q=0.025)
        self.assertLess(lo, lo25)                                  # stricter than the 2.5th

    def test_no_helius_and_no_write_outside_its_folder(self):
        src = (Path(CF.__file__)).read_text(encoding="utf-8")
        for bad in ("Helius(", "load_key", "helius.key", "append_ledger", "append_many"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
