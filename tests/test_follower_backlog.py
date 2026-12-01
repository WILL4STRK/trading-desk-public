"""The 2026-12-01 backlog fixes (docs/MEME.md 19.10, 19.11), infrastructure only:
- fast path: no read while paused, the non-swap filter before any read, a bounded queue that drops stale (>30 s) and overflow
  items, and a pause that drains the queue without reads;
- follower: state.json saved and DexScreener re-asked for a waiting copy at most once a second, so non-swap notifications
  cannot slow detection; 429s and errors always reach helius-calls.jsonl; C1 detection lag p90 for the watchdog.
The paper files stay byte for byte the same on recorded swaps when passes are a second or more apart. No network."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from research.copy import common as C
from research.copy import fastpath as FP
from research.copy import follow as F
from tests.test_copy_fastpath import Home, MINT, SIG, T, W1, note, trade_log
from tests.test_follower_pacing import FIX, SYSTEM_LOGS, Clock, plain_tx

TOKEN_LOGS = SYSTEM_LOGS + ["Program %s invoke [2]" % F.TOKEN_PROGRAMS[0]]


def plain_note(sig, logs):
    return {"signature": sig, "err": None, "logs": logs}


class FastPathReads(Home):
    def reads(self):
        return [o for o in self.order if o == "getTransaction"]

    def test_paused_makes_no_read_and_no_call(self):
        fp = self.make()
        fp.paused = {"ts": T, "why": "test"}
        self.assertEqual(fp.on_notification(W1, plain_note(SIG, TOKEN_LOGS), T), [])
        self.assertEqual(fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 10**9, 10**12, True, T - 1)]), T), [])
        self.assertEqual(self.reads(), [])

    def test_a_non_swap_is_never_read(self):
        fp = self.make()
        self.assertEqual(fp.on_notification(W1, plain_note(SIG, SYSTEM_LOGS), T), [])
        self.assertEqual(self.reads(), [])

    def test_a_token_program_without_a_trade_event_is_read(self):
        fp = self.make()
        with mock.patch.object(FP, "FAST_TX_WAIT_S", 0.0):
            fp.on_notification(W1, plain_note(SIG, TOKEN_LOGS), T)
        self.assertEqual(self.reads(), ["getTransaction"])

    def test_missing_or_truncated_logs_are_read(self):
        fp = self.make()
        with mock.patch.object(FP, "FAST_TX_WAIT_S", 0.0):
            fp.on_notification(W1, plain_note(SIG, SYSTEM_LOGS + ["Log truncated"]), T)
        self.assertEqual(self.reads(), ["getTransaction"])


class FastPathQueue(Home):
    def test_a_stale_item_is_dropped_at_dequeue_without_a_read(self):
        fp = self.make()
        fp.enqueue(W1, plain_note(SIG, TOKEN_LOGS), T - FP.QUEUE_STALE_S - 1)
        fp.enqueue(W1, plain_note("6" * 87, TOKEN_LOGS), T - 1)
        self.clk.t = T
        got = fp.next_item(timeout=0)
        self.assertEqual(got[1]["signature"], "6" * 87)
        self.assertEqual(fp.q_dropped["stale"], 1)
        self.assertIsNone(fp.next_item(timeout=0))

    def test_the_queue_is_capped_and_drops_the_oldest(self):
        fp = self.make()
        for i in range(FP.QUEUE_MAX + 5):
            fp.enqueue(W1, plain_note("%05d" % i + "1" * 82, SYSTEM_LOGS), T)
        self.assertEqual(fp.q.qsize(), FP.QUEUE_MAX)
        self.assertEqual(fp.q_dropped["overflow"], 5)
        self.assertEqual(fp.next_item(timeout=0)[1]["signature"][:5], "00005")

    def test_pause_drains_the_queue_without_reads(self):
        fp = self.make()
        for i in range(20):
            fp.enqueue(W1, plain_note("%02d" % i + "2" * 85, TOKEN_LOGS), T)
        fp.pause("test")
        self.assertEqual(fp.q.qsize(), 0)
        self.assertEqual(fp.q_dropped["paused"], 20)
        self.assertNotIn("getTransaction", self.order)

    def test_enqueue_while_paused_keeps_nothing(self):
        fp = self.make()
        fp.pause("test")
        fp.enqueue(W1, plain_note(SIG, TOKEN_LOGS), T)
        self.assertEqual(fp.q.qsize(), 0)


class CallLog(unittest.TestCase):
    def test_429s_and_errors_are_logged_after_the_first_hour_but_ok_calls_are_not(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        p, clk = d / "helius-calls.jsonl", Clock(100.0)
        log = F.call_logger(p, "follower", 200.0, clock=clk)
        log("getTransaction", [], None, "ok")
        clk.t = 300.0                                           # past the logging hour
        log("getTransaction", [], None, "ok")
        log("getTransaction", [], None, "429")
        log("getTransaction", [], None, "error")
        rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["t"], r["status"]) for r in rows], [(100.0, "ok"), (300.0, "429"), (300.0, "error")])

    def test_the_research_stop_rule_sees_a_late_429(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        p = d / "helius-calls.jsonl"
        import time as _t
        F.call_logger(p, "follower", _t.time() - 1)("getTransaction", [], None, "429")
        self.assertTrue(C.follower_429_since(_t.time() - 60, path=p))

    def test_a_non_429_failure_reaches_on_call(self):
        seen = []
        key = "backlog-test-key-0123456789"                           # Helius() registers it for masking: remove it after
        self.addCleanup(C._KEYS.discard, key)
        h = C.Helius(key, rps=1000, post=mock.Mock(side_effect=RuntimeError("HTTP 503")))
        h.on_call = lambda m, p, r, s: seen.append(s)
        with mock.patch.object(C.time, "sleep"):
            with self.assertRaises(RuntimeError):
                h.rpc("getTransaction", ["x"], tries=2)
        self.assertEqual(seen, ["error", "error"])


class Every(unittest.TestCase):
    def test_runs_at_most_once_per_interval_and_always_when_forced(self):
        clk, n = Clock(0.0), []
        e = F.Every(1.0, lambda: n.append(clk()), clock=clk)
        for t in (0.0, 0.3, 0.99, 1.0, 1.5, 2.2):
            clk.t = t
            e()
        e(force=True)
        self.assertEqual(n, [0.0, 1.0, 2.2, 2.2])


def engine(home, clk, prices):
    w = FIX[sorted(FIX)[0]]["expected"]["signer"]
    rs = {x["expected"]["signer"]: [{"arm": "C1", "tag": "C1-%02d" % i, "cluster": None, "stats": {"runners": 6},
                                     "start": 0}] for i, x in enumerate(FIX.values())}
    return F.Engine(home, rs, prices, lambda m: [], alerter=None, clock=clk), w


class LoopPace(unittest.TestCase):
    """600 non-swap notifications queued while a copy waits for its price: with every pass paying a 15.5 ms save and a
    100 ms DexScreener ask (the 2026-12-01 18:07 shape), the old loop needed about 69 s to reach the swap behind them;
    the paced loop stays within a few seconds."""

    def run_loop(self, save_every, ask_every):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        x = FIX[sorted(FIX)[0]]
        tx = x["tx"]
        clk = Clock(tx["blockTime"] + 1.0)
        asks = []

        def prices(ms):
            clk.t += 0.100
            asks.append(clk())
            return {}                                                 # no price yet: the copy keeps waiting
        e, _ = engine(home, clk, prices)
        e.state["pending"].append({"id": "wait", "leg": "buy", "arm": "C1", "mint": "M", "wallet": "W", "tag": "C1-01",
                                   "t_det": clk() - 10, "due": clk() - 7, "deadline": clk() + 1000, "lag": 1.0})
        real_save = e.save

        def save():
            clk.t += 0.0155
            real_save()
        e.save = save
        saver = F.Every(save_every, e.save, clock=clk)
        sig = tx["transaction"]["signatures"][0]

        class H:
            def rpc(self, method, params):
                return tx
        stamp = mock.patch.object(F.time, "time", clk)
        stamp.start()
        self.addCleanup(stamp.stop)
        with mock.patch.object(F, "ASK_EVERY_S", ask_every):
            for i in range(600):
                F.one_pass(H(), e, e.roles, ("sig", ("n%04d" % i, "W", SYSTEM_LOGS)), lambda m: None)
                saver()
            F.one_pass(H(), e, e.roles, ("sig", (sig, x["expected"]["signer"], tx["meta"]["logMessages"])), lambda m: None)
            saver()
        ev = [json.loads(l) for l in (home / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        return ev[0]["lag"], len(asks)

    def test_the_swap_behind_600_non_swaps_is_detected_within_seconds(self):
        lag, asks = self.run_loop(1.0, 1.0)
        self.assertLess(lag, 5.0)
        self.assertLessEqual(asks, 5)

    def test_the_old_pace_shows_the_backlog(self):                     # the same loop with no pacing: about 69 s
        lag, asks = self.run_loop(0.0, 0.0)
        self.assertGreater(lag, 60.0)
        self.assertGreaterEqual(asks, 600)


class PaperUnchangedWithPacing(unittest.TestCase):
    """The recorded swaps (tests/fixtures/helius_v1) between non-swaps, passes 1 s or more apart under a simulated clock:
    every paper file is byte for byte the same with and without the once-a-second save and re-ask."""

    def run_engine(self, home, paced):
        txs = []
        for i, x in enumerate(sorted(FIX.values(), key=lambda x: x["tx"]["blockTime"])):
            tx, payer = x["tx"], x["expected"]["signer"]
            txs.append((plain_tx("plain%d" % i, payer, tx["blockTime"] - 1), SYSTEM_LOGS))
            txs.append((tx, tx["meta"]["logMessages"]))
        by_sig = {t["transaction"]["signatures"][0]: t for t, _ in txs}
        t0 = min(x["tx"]["blockTime"] for x in FIX.values())
        clk = Clock(t0)
        prices = lambda ms: {m: {"px": 1.0, "liq": 100000.0, "native": 0.01, "pool": "Pool1", "symbol": "TST", "t": clk()}
                             for m in ms}
        e, _ = engine(home, clk, prices)
        saver = F.Every(1.0 if paced else 0.0, e.save, clock=clk)

        class H:
            def rpc(self, method, params):
                return by_sig[params[0]]
        stamp = mock.patch.object(F.time, "time", clk)
        stamp.start()
        self.addCleanup(stamp.stop)
        with mock.patch.object(F, "ASK_EVERY_S", 1.0 if paced else 0.0):
            for tx, logs in txs:
                clk.t = max(clk.t + 1.0, tx["blockTime"] + 2)
                sig = tx["transaction"]["signatures"][0]
                w = tx["transaction"]["message"]["accountKeys"][0]["pubkey"]
                F.one_pass(H(), e, e.roles, ("sig", (sig, w, logs)), lambda m: None)
                saver()
            for _ in range(400):                                     # idle passes, one a second: fills and exits
                clk.t += 1.0
                F.one_pass(H(), e, e.roles, None, lambda m: None)
                saver()
            saver(force=True)
        stamp.stop()
        return {n: (home / n).read_bytes() for n in ("events.jsonl", "fills.jsonl", "skips.jsonl", "closes.jsonl",
                                                     "state.json") if (home / n).exists()}

    def test_paper_files_identical(self):
        a, b = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, a, True)
        self.addCleanup(shutil.rmtree, b, True)
        old, new = self.run_engine(a, False), self.run_engine(b, True)
        self.assertIn("fills.jsonl", old)
        self.assertEqual(old, new)

    def test_a_sub_second_pass_moves_a_fill_sample_by_at_most_1_s(self):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        clk = Clock(1000.0)
        prices = lambda ms: {m: {"px": 1.0, "liq": 100000.0, "native": 0.01, "pool": "P", "symbol": "S", "t": clk()} for m in ms}
        e, _ = engine(home, clk, prices)
        e.last_ask = 999.5                                           # an ask half a second ago, for another copy
        e.state["pending"].append({"id": "x:C1:buy", "leg": "buy", "arm": "C1", "mint": "M", "wallet": "W", "tag": "C1-01",
                                   "t_det": 997.0, "due": 1000.0, "deadline": 1117.0, "lag": 1.0, "own_sol": 1.0,
                                   "own_tokens": 1.0})
        with mock.patch.object(F, "ASK_EVERY_S", 1.0):
            while not (home / "fills.jsonl").exists():
                e.tick()
                clk.t += 0.1
        row = json.loads((home / "fills.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertGreaterEqual(row["t"], 1000.0)
        self.assertLessEqual(row["t"] - 1000.0, 1.0)


class LagForTheWatchdog(unittest.TestCase):
    def test_c1_lag_p90_over_10_minutes_is_saved(self):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        clk = Clock(10_000.0)
        e, w = engine(home, clk, lambda ms: {})
        for i in range(20):
            s = {"sig": "s%02d" % i, "wallet": w, "ts": clk() - (90.0 if i >= 17 else 1.0), "side": "sell", "mint": "M",
                 "sol": 1.0, "tokens": 1.0}
            e.on_swap(s, clk())
        clk.t += 1
        e.save()
        lag = json.loads((home / "state.json").read_text(encoding="utf-8"))["c1_lag"]
        self.assertEqual(lag["n"], 20)
        self.assertGreater(lag["p90"], 60)
        clk.t += F.LAG_WINDOW_S + 1                                   # older detections leave the window
        e.save()
        self.assertEqual(json.loads((home / "state.json").read_text(encoding="utf-8"))["c1_lag"]["n"], 0)


if __name__ == "__main__":
    unittest.main()
