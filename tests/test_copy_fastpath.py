"""C1 fast alert path (research/copy/fastpath.py) and the Terminal's Copy calls panel (desk/memecopy.py,
desk/static/copycalls.js): the push goes out before any price lookup; a processed-then-dropped transaction sends the
follow-up; calls.jsonl is append-only and atomic; BUY and SELL calls pair up; the endpoint and page cope with missing
files; and the paper fills are byte-identical with and without the fast path. Synthetic data in temp folders; no network."""
import base64
import json
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from research.copy import common as C
from research.copy import fastpath as FP
from research.copy import follow as F

T = C.T19 + 10 * 86400
W1 = FP._b58(bytes(range(1, 33)))
W2 = FP._b58(bytes(range(40, 72)))
MINT = FP._b58(bytes(range(100, 132)))
POOL = FP._b58(bytes(range(150, 182)))
SIG = "5" * 87
SIG2 = "4" * 87
ROOT = Path(__file__).resolve().parents[1]


def b58decode(s):
    n = 0
    for ch in s:
        n = n * 58 + "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz".index(ch)
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return b"\0" * (len(s) - len(s.lstrip("1"))) + raw


def trade_log(mint, user, sol_lamports, tokens_raw, buy, ts):
    raw = (FP.TRADE_DISC + b58decode(mint) + struct.pack("<QQ", sol_lamports, tokens_raw) + bytes([1 if buy else 0])
           + b58decode(user) + struct.pack("<qQQQQ", ts, 1, 1, 1, 1))
    return "Program data: " + base64.b64encode(raw).decode()


def coin(i):
    """A distinct mint per i, so the push filter (first buy of each coin) lets every buy through."""
    return FP._b58(bytes([200 + i % 50]) + bytes(range(1, 32)))


def note(sig, logs, err=None):
    return {"signature": sig, "err": err, "logs": ["Program %s invoke [1]" % FP.PUMP] + logs}


def roles():
    return {W1: [{"arm": "C1", "tag": "C1-07", "cluster": None, "stats": {}, "start": T - 3600}],
            W2: [{"arm": "random", "tag": "R-01", "cluster": None, "stats": {}, "start": T - 3600}]}


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Home(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="fastpath-"))
        nb = mock.patch.object(C, "NTFY_BLOCK_FILE", self.dir / "ntfy-blocked.json")   # each test its own ntfy block
        nb.start()
        self.addCleanup(nb.stop)
        self.order = []
        self.clk = Clock(T)
        self.statuses = {}

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, landed=lambda s: False):
        def rpc(method, params):
            self.order.append(method)
            if method == "getSignatureStatuses":
                return {"value": [self.statuses.get(params[0][0])]}
            return None

        def post(title, msg):
            self.order.append(("push", title))
            self.clk.t += 0.2
            return "sent"

        def prices(mints):
            self.order.append("price")
            return {m: {"px": 0.0002, "pool": POOL, "symbol": "TST", "t": self.clk()} for m in mints}

        def sol_usd(refresh=False):
            self.order.append("sol_refresh" if refresh else "sol_cached")
            return 200.0
        return FP.FastPath(self.dir, roles(), rpc, post, prices, sol_usd, lambda m: "TST", landed, lambda m: None, clock=self.clk)


class Alerts(Home):
    def test_a_call_is_logged_with_no_push_and_no_rpc(self):
        fp = self.make()
        rows = fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 1_000_000_000, 1_000_000_000_000, True, T - 1)]), T)
        self.assertEqual(len(rows), 1)
        self.assertEqual([o for o in self.order if isinstance(o, tuple)], [])     # pushes only come in the digest
        self.assertNotIn("sol_refresh", self.order)                      # SOL/USD from memory only
        self.assertNotIn("getTransaction", self.order)                   # pump.fun logs: no RPC
        r = rows[0]
        # 1 SOL for 1,000,000 tokens = 0.000001 SOL each, $0.0002 at $200
        self.assertEqual(r["title"], "[COPY] C1-07 BUY TST at $0.0002000 · 1.00 SOL")
        self.assertEqual((r["t_chain"], r["t_seen"], r["push"], r["first_buy"]), (T - 1, T, "digest", True))
        self.assertAlmostEqual(r["own_px_usd"], 0.0002)
        self.assertEqual(r["px_push"], 0.0002)

    def test_controls_and_failed_transactions_get_no_call(self):
        fp = self.make()
        self.assertEqual(fp.on_notification(W2, note(SIG, [trade_log(MINT, W2, 10**9, 10**12, True, T)]), T), [])
        self.assertEqual(fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 10**9, 10**12, True, T)], err={"x": 1}), T), [])
        self.assertFalse((self.dir / FP.CALLS).exists())

    def test_other_venues_fall_back_to_the_transaction(self):
        fp = self.make()
        tx = {"slot": 1, "blockTime": T - 2, "meta": {"err": None, "preBalances": [5e9], "postBalances": [4e9],
              "preTokenBalances": [], "postTokenBalances": [{"accountIndex": 1, "mint": MINT, "owner": W1,
                                                              "uiTokenAmount": {"amount": "1000000000", "decimals": 6}}]},
              "transaction": {"signatures": [SIG], "message": {"accountKeys": [{"pubkey": W1, "signer": True}]}}}
        fp.rpc = lambda m, p: (self.order.append(m), tx)[1]
        rows = fp.on_notification(W1, note(SIG, ["Program log: Instruction: Swap",            # a real swap moves a token
                                                 "Program %s invoke [2]" % C.TOKEN_PROGRAMS[0]]), T)
        self.assertEqual(rows[0]["src"], "tx")
        self.assertEqual(rows[0]["t_chain"], T - 2)
        self.assertLess(self.order.index("getTransaction"), self.order.index("price"))

    def test_buy_and_sell_calls_pair_up(self):
        fp = self.make()
        fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 10**9, 10**12, True, T)]), T)
        rows = fp.on_notification(W1, note(SIG2, [trade_log(MINT, W1, 15 * 10**8, 10**12, False, T + 60)]), T + 60)
        sell = rows[0]
        buy = FP.read_rows(self.dir / FP.CALLS)[0]
        self.assertEqual(sell["buy_id"], buy["id"])
        self.assertEqual(sell["since_buy_pct"], 50.0)
        self.assertIn("since buy: +50.0%", sell["title"])
        self.assertTrue(sell["title"].startswith("[COPY] C1-07 SELL TST at $0.0003000"))
        fresh = self.make()                                              # a restart pairs from the ledger
        self.assertEqual(fresh.open_buy[("C1-07", MINT)]["id"], buy["id"])



class Dropped(Home):
    def test_processed_then_dropped_is_logged_not_pushed(self):
        fp = self.make()
        fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 10**9, 10**12, True, T)]), T)
        fp.check_dropped(now=T + 10)                                     # too early: nothing asked
        self.assertNotIn("getSignatureStatuses", self.order)
        fp.check_dropped(now=T + FP.DROP_CHECK_S + 1)                    # never landed: the chain has no status
        self.assertEqual([o for o in self.order if isinstance(o, tuple)], [])
        d = FP.read_rows(self.dir / FP.DROPS)
        self.assertEqual((d[0]["why"], d[0]["call"]), ("never landed", FP.read_rows(self.dir / FP.CALLS)[0]["id"]))
        self.assertNotIn(("C1-07", MINT), fp.open_buy)

    def test_a_failed_transaction_is_dropped_and_a_landed_one_is_not(self):
        fp = self.make(landed=lambda s: s == SIG2)
        self.statuses[SIG] = {"err": {"InstructionError": [0, "x"]}, "confirmationStatus": "confirmed"}
        fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 10**9, 10**12, True, T)]), T)
        fp.on_notification(W1, note(SIG2, [trade_log(MINT, W1, 10**9, 10**12, False, T)]), T)
        fp.check_dropped(now=T + FP.DROP_CHECK_S + 1)
        d = FP.read_rows(self.dir / FP.DROPS)
        self.assertEqual([x["why"] for x in d], ["failed"])
        self.assertEqual(self.order.count("getSignatureStatuses"), 1)    # the landed one was never asked about


class Ledger(Home):
    def test_append_only_and_atomic(self):
        p = self.dir / FP.CALLS
        self.assertTrue(FP.append_atomic(p, {"id": "a", "x": 1}))
        first = p.read_bytes()
        self.assertTrue(FP.append_atomic(p, {"id": "b", "x": 2}))
        self.assertTrue(p.read_bytes().startswith(first))
        self.assertFalse(FP.append_atomic(p, {"id": "a", "x": 9}))       # an id is written once
        self.assertEqual([r["id"] for r in FP.read_rows(p)], ["a", "b"])
        before = p.read_bytes()
        with mock.patch.object(FP.os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                FP.append_atomic(p, {"id": "c"})
        self.assertEqual(p.read_bytes(), before)                          # a failed swap leaves the old file whole

    def test_latency_median_and_p90(self):
        rows = [{"t_chain": 100, "t_push": 100 + d} for d in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10)]
        self.assertEqual(FP.latency(rows), {"n": 10, "median_s": 5.5, "p90_s": 10})
        self.assertEqual(FP.latency([]), {"n": 0, "median_s": None, "p90_s": None})


class Throttle(Home):
    """The paper follower comes first on Helius (2026-11-30 incident)."""

    def swap(self, fp, i, buy=True, mint=None, wallet_tag=None):
        sig = ("%d" % (i % 10)) * 87
        return fp.on_notification(W1, note(sig + str(i), [trade_log(mint or coin(i), W1, 10**9, 10**12, buy, T + i)]), self.clk())

    def test_no_helius_call_while_the_follower_is_rate_limited(self):
        busy = [True]
        fp = self.make()
        fp.busy = lambda: busy[0]
        fp.symbol = lambda m: (self.order.append("getAsset"), "TST")[1]
        self.assertEqual(fp.on_notification(W1, note(SIG, ["Program log: Instruction: Swap"]), T), [])   # other venue: skipped
        rows = self.swap(fp, 3)                                         # pump.fun from logs: still a call, no RPC
        self.assertEqual(len(rows), 1)
        self.clk.t += FP.DROP_CHECK_S + 1
        fp.check_dropped()
        self.assertNotIn("getTransaction", self.order)
        self.assertNotIn("getAsset", self.order)
        self.assertNotIn("getSignatureStatuses", self.order)
        self.assertEqual(len(fp.pending), 1)                            # asked later, not dropped
        busy[0] = False
        fp.check_dropped()
        self.assertIn("getSignatureStatuses", self.order)

    def test_a_non_pump_swap_costs_at_most_three_transaction_reads(self):
        self.assertLessEqual(FP.FAST_TX_WAIT_S / FP.FAST_TX_EVERY + 1, 4)


class Digest(Home):
    """One push per 15-minute slot, only with first buys: up to 10 coins, ranked by distinct C1 wallets (ties by the
    earliest buy), "SYMBOL · N wallets · first at $x · now +y%", and the Terminal link."""

    def setUp(self):
        super().setUp()
        self.clk.t = 1796058600.0                                       # 2026-11-30 17:10:00 UTC, inside the 17:00 slot

    def make_c1(self, n_wallets=3):
        rs = {}
        self.w = [FP._b58(bytes([60 + i]) + bytes(range(1, 32))) for i in range(n_wallets)]
        for i, w in enumerate(self.w):
            rs[w] = [{"arm": "C1", "tag": "C1-%02d" % (i + 1), "cluster": None, "stats": {}, "start": 0}]
        self.pushes = []

        def post(title, msg):
            self.pushes.append((title, msg))
            return "sent"
        self.now_px = {}
        prices = lambda ms: {m: {"px": self.now_px.get(m, 0.0002), "pool": POOL, "symbol": "S%s" % m[:3], "t": self.clk()} for m in ms}
        return FP.FastPath(self.dir, rs, lambda m, p: None, post, prices, lambda refresh=False: 200.0, lambda m: None,
                           lambda s: True, lambda m: None, clock=self.clk)

    def buy(self, fp, wallet_i, mint, k, buy=True):
        w = self.w[wallet_i]
        return fp.on_notification(w, note("%02d" % k + "7" * 85, [trade_log(mint, w, 10**9, 10**12, buy, int(self.clk()))]), self.clk())

    def test_one_digest_per_slot_ranked_by_wallets(self):
        fp = self.make_c1()
        a, b, c = coin(1), coin(2), coin(3)
        self.buy(fp, 0, a, 1)
        self.clk.t += 10
        self.buy(fp, 1, b, 2)
        self.clk.t += 10
        self.buy(fp, 2, b, 3)                                           # b: 2 wallets, ranks first
        self.buy(fp, 0, a, 4)                                           # a second buy of a by the same wallet: not counted
        self.buy(fp, 0, c, 5, buy=False)                                # a sell: never in the digest
        self.now_px[b] = 0.0003
        self.assertIsNone(fp.digest())                                  # the slot is still open
        self.clk.t = 1796059205.0                                       # 17:20:05: the 17:00-17:15 slot ended
        rec = fp.digest()
        self.assertEqual(len(self.pushes), 1)
        title, msg = self.pushes[0]
        self.assertEqual(title, "[COPY] 17:00-17:15 UTC · 2 new coins")
        lines = msg.split("\n")
        self.assertEqual(lines[1], "S%s · 2 wallets · first at $0.0002000 · now +50%%" % b[:3])
        self.assertEqual(lines[2], "S%s · 1 wallet · first at $0.0002000 · now +0%%" % a[:3])
        self.assertIn("Terminal: http://127.0.0.1:8790/", lines)
        self.assertIn("Top coin: https://dexscreener.com/solana/" + b, lines)     # b has the most wallets
        self.assertEqual((rec["coins"], rec["first_buys"], rec["push"]), (2, 3, "sent"))
        self.assertIsNone(fp.digest())                                  # nothing new in the next slot: no push
        self.clk.t += FP.DIGEST_S
        self.assertIsNone(fp.digest())
        self.assertEqual(len(self.pushes), 1)

    def test_at_most_ten_coins_and_ties_by_earliest_buy(self):
        fp = self.make_c1(1)
        for k in range(13):
            self.buy(fp, 0, coin(k), k)
            self.clk.t += 1
        self.clk.t = 1796058900.0 + 1
        fp.digest()
        msg = self.pushes[0][1].split("\n")
        self.assertEqual([x.split(" · ")[0] for x in msg[1:11]], ["S%s" % coin(k)[:3] for k in range(10)])
        self.assertEqual(msg[11], "(+3 more)")

    def test_a_dropped_call_is_left_out_and_an_ntfy_429_backs_off(self):
        fp = self.make_c1(1)
        rows = self.buy(fp, 0, coin(1), 1)
        fp.dropped.add(rows[0]["id"])
        self.buy(fp, 0, coin(2), 2)
        fp.post = lambda t, m: (self.pushes.append((t, m)), "error: HTTP 429 from https://ntfy.sh")[1]
        self.clk.t = 1796058900.0 + 1
        rec = fp.digest()
        self.assertEqual(rec["coins"], 1)
        self.assertEqual(rec["push"], "error: HTTP 429 from https://ntfy.sh")
        self.buy(fp, 0, coin(3), 3)
        self.clk.t = 1796058900.0 + FP.DIGEST_S                       # 17:30:00, the next slot end, inside the back-off
        self.assertEqual(fp.digest()["push"], "ntfy_blocked")          # the shared block holds after a 429
        self.assertEqual(len(self.pushes), 1)

    def test_replay_of_the_calls_ledger_gives_at_most_four_pushes_an_hour(self):
        self.assertEqual(3600 // FP.DIGEST_S, 4)


class GuardAndPause(Home):
    def events(self, rows):
        with open(self.dir / "events.jsonl", "ab") as f:
            for r in rows:
                f.write((json.dumps(r) + "\n").encode())

    def ev(self, t, lag, missed=False, roles=("C1",)):
        return {"t_det": t, "lag": lag, "missed": missed, "roles": list(roles)}

    def test_lag_p90_over_10_s_pauses(self):
        self.events([self.ev(T - 10, 1.0)] * 5)                        # before the guard started: ignored
        g = FP.Guard(self.dir / "events.jsonl", T)
        self.events([self.ev(T + i, 2.0) for i in range(19)])
        g.feed()
        self.assertIsNone(g.check([], now=T + 60))                     # fine
        self.events([self.ev(T + 100 + i, 30.0) for i in range(2)] + [self.ev(T + 200, 50.0, roles=("random",))])
        g.feed()
        self.assertIsNone(g.check([], now=T + 300))                    # 21 C1 detections, 2 slow: p90 still 2.0 s
        self.events([self.ev(T + 300 + i, 30.0) for i in range(10)])
        g.feed()
        why = g.check([], now=T + 400)
        self.assertIn("p90 30.0 s", why)

    def test_too_few_detections_give_no_lag_verdict(self):
        g = FP.Guard(self.dir / "events.jsonl", T)
        self.events([self.ev(T + i, 99.0) for i in range(FP.GUARD_MIN_EVENTS - 1)])
        g.feed()
        self.assertIsNone(g.check([], now=T + 100))

    def test_a_miss_after_a_helius_429_pauses_and_a_half_line_waits(self):
        g = FP.Guard(self.dir / "events.jsonl", T)
        self.events([self.ev(T + 10, 130.0, missed=True)])
        with open(self.dir / "events.jsonl", "ab") as f:
            f.write(b'{"t_det": ')                                     # still being written
        g.feed()
        self.assertIsNone(g.check([T - 2000], now=T + 20))             # the 429 was long before
        self.assertIn("1 C1 swap missed after a Helius 429", g.check([T + 5], now=T + 20))

    def test_pause_turns_it_off_keeps_it_off_and_pushes_once(self):
        fp = self.make()
        self.assertIsNone(FP.paused_since(self.dir))
        self.assertEqual(fp.pause("C1 detection lag p90 43.0 s"), "sent")
        self.assertIsNone(fp.pause("again"))
        pushes = [o[1] for o in self.order if isinstance(o, tuple)]
        self.assertEqual(pushes, ["[DUET] fast path paused"])
        self.assertEqual(FP.paused_since(self.dir)["why"], "C1 detection lag p90 43.0 s")
        self.assertEqual(self.swap_after(fp), [])                     # no more calls

    def swap_after(self, fp):
        return fp.on_notification(W1, note(SIG, [trade_log(coin(9), W1, 10**9, 10**12, True, T)]), T)


class PaperUnchanged(unittest.TestCase):
    """The same swaps and prices, once with the fast path writing its calls in the same folder and once without: every
    paper file is byte for byte the same."""

    def run_engine(self, home, fast, sent=None, follower_calls=False):
        clk = Clock(T)
        prices = lambda ms: {m: {"px": 1.0, "liq": 100000.0, "native": 0.01, "pool": POOL, "symbol": "TST", "t": clk()} for m in ms}
        rs = {W1: [{"arm": "C1", "tag": "C1-07", "cluster": None, "stats": {"runners": 6}, "start": T - 3600}]}
        alerter = None
        if sent is not None:
            alerter = lambda st, lg: F.Alerter(st, lg, settings=lambda: ("https://ntfy.test", "topic"),
                                               post=lambda srv, b: sent.append(b), clock=clk)
        e = F.Engine(home, rs, prices, lambda m: [], alerter=alerter, clock=clk)
        fp = book = None
        if follower_calls:                             # the call book with no stream: no Helius call possible
            def no_rpc(m, p):
                raise AssertionError("follower calls must not call Helius")
            book = FP.FastPath(home, rs, no_rpc, lambda t, m: "sent", prices, lambda refresh=False: 200.0,
                               lambda m: None, lambda s: True, lambda m: None, clock=clk)
        if fast:
            fp = FP.FastPath(home, rs, lambda m, p: None, lambda t, m: "sent", prices, lambda refresh=False: 200.0,
                             lambda m: "TST", lambda s: s in e.state["seen"], lambda m: None, clock=clk)

        def swap(sig, ts, tok, lam, buy):
            if fp:
                fp.on_notification(W1, note(sig, [trade_log(MINT, W1, abs(int(lam[1] - lam[0])), int(abs(tok[1] - tok[0]) * 1e6), buy, ts)]), clk())
            tx = {"slot": 1, "blockTime": ts, "meta": {"err": None, "preBalances": [int(lam[0]), 0], "postBalances": [int(lam[1]), 0],
                  "preTokenBalances": [{"accountIndex": 1, "mint": MINT, "owner": W1, "uiTokenAmount": {"amount": str(int(tok[0] * 1e6)), "decimals": 6}}] if tok[0] else [],
                  "postTokenBalances": [{"accountIndex": 1, "mint": MINT, "owner": W1, "uiTokenAmount": {"amount": str(int(tok[1] * 1e6)), "decimals": 6}}] if tok[1] else []},
                  "transaction": {"signatures": [sig], "message": {"accountKeys": [{"pubkey": W1, "signer": True}, {"pubkey": "TokAcct", "signer": False}]}}}
            e.on_tx(tx, clk())
            if book:
                book.from_follower(tx, clk())
                book.flush_follower(now=clk() + FP.FOLLOWER_HOLD_S)
        clk.t = T + 1
        swap(SIG, T, (0, 1000), (5e9, 4e9), True)
        clk.t = T + 5
        e.tick()
        e.save()
        clk.t = T + 100
        swap(SIG2, T + 99, (1000, 0), (4e9, 5.2e9), False)
        clk.t = T + 104
        e.tick()
        if fp:
            fp.check_dropped(now=T + 1000)
        e.save()
        return {n: (Path(home) / n).read_bytes() for n in ("events.jsonl", "fills.jsonl", "closes.jsonl", "state.json")
                if (Path(home) / n).exists()}

    def test_fills_identical_with_and_without_the_fast_path(self):
        a, b = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        try:
            plain, fast = self.run_engine(a, False), self.run_engine(b, True)
            self.assertEqual(set(plain), {"events.jsonl", "fills.jsonl", "closes.jsonl", "state.json"})
            self.assertEqual(plain, fast)
            self.assertEqual(len(FP.read_rows(b / FP.CALLS)), 2)
            self.assertFalse((b / FP.DROPS).exists())                       # both landed: no follow-up
        finally:
            shutil.rmtree(a, ignore_errors=True)
            shutil.rmtree(b, ignore_errors=True)

    def test_fills_identical_with_and_without_follower_calls(self):
        a, b = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        try:
            plain, calls = self.run_engine(a, False), self.run_engine(b, False, follower_calls=True)
            self.assertEqual(plain, calls)                                  # fills, closes, events, state.json byte for byte
            rows = FP.read_rows(b / FP.CALLS)
            self.assertEqual([(r["side"], r["src"], r["push"]) for r in rows], [("buy", "follower", "digest"), ("sell", "follower", "not_pushed")])
            self.assertEqual(rows[1]["buy_id"], rows[0]["id"])
            self.assertEqual(rows[0]["t_seen"], T + 1)                     # the follower's detection time
            self.assertEqual(rows[0]["symbol"], "TST")                     # from the DexScreener price, not Helius
        finally:
            shutil.rmtree(a, ignore_errors=True)
            shutil.rmtree(b, ignore_errors=True)

    def test_the_paper_engine_sends_no_push_19_6(self):
        """C1's phone alerts come from the fast path only: with an ntfy topic set, the engine posts nothing, and its fills
        are the same as with no alerter at all."""
        a, b = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        try:
            sent = []
            plain, withtopic = self.run_engine(a, False), self.run_engine(b, False, sent)
            self.assertEqual(sent, [])
            self.assertEqual(plain, withtopic)
            self.assertFalse((b / "alerts.jsonl").exists() and (b / "alerts.jsonl").read_bytes())
        finally:
            shutil.rmtree(a, ignore_errors=True)
            shutil.rmtree(b, ignore_errors=True)


# ---- the desk side ---------------------------------------------------------------------------------------------------------

from desk import memecopy as MC  # noqa: E402


class Endpoint(Home):
    def write(self, name, rows):
        (self.dir / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def test_missing_files_give_an_empty_view(self):
        v = MC.view(home=self.dir / "nothing", fetch=lambda u: self.fail("no fetch without calls"))
        self.assertEqual((v["calls"], v["latency"]["n"], v["files"]), ([], 0, False))
        with self.assertRaises(MC.CopyError):
            MC.chart("0" * 16, home=self.dir / "nothing", fetch=lambda u: {})

    def test_calls_paper_results_and_no_wallet_or_signature(self):
        fp = self.make()
        fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 10**9, 10**12, True, T)]), T)
        fp.on_notification(W1, note(SIG2, [trade_log(MINT, W1, 2 * 10**9, 10**12, False, T + 60)]), T + 60)
        buy_id = SIG + ":" + W1 + ":C1:buy"
        self.write("closes.jsonl", [{"id": buy_id, "net_pct": 61.5, "why": "mirror"}])
        self.write("state.json", [])
        (self.dir / "state.json").write_text(json.dumps({"mint_checks": {MINT: {"why": ["freeze authority is enabled"]}}}))
        v = MC.view(home=self.dir, fetch=lambda u: self.fail("no open BUY: no price fetch"), now=T + 120)
        sell, buy = v["calls"]
        self.assertEqual((sell["side"], buy["side"]), ("sell", "buy"))
        self.assertEqual(sell["move_pct"], 100.0)
        self.assertEqual(sell["paper"], {"status": "closed", "net_pct": 61.5, "why": "mirror"})
        self.assertFalse(buy["open"])
        self.assertEqual(buy["cant_sell"], ["freeze authority is enabled"])
        text = json.dumps(v)
        self.assertNotIn(W1, text)                                       # no wallet address and no signature leave the desk
        self.assertNotIn(SIG, text)
        self.assertNotIn(SIG2, text)
        self.assertEqual(sell["buy_id"], buy["id"])
        self.assertEqual(v["latency"]["n"], 2)

    def test_open_buy_shows_now_price(self):
        fp = self.make()
        fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 10**9, 10**12, True, T)]), T)
        MC._px.update(at=-1e18)
        pairs = [{"baseToken": {"address": MINT}, "liquidity": {"usd": 5000}, "priceUsd": "0.0003"}]
        v = MC.view(home=self.dir, fetch=lambda u: pairs, now=T + 30)
        c = v["calls"][0]
        self.assertTrue(c["open"])
        self.assertEqual((c["now_px"], c["since_call_pct"]), (0.0003, 50.0))

    def test_chart_takes_mint_and_pool_from_the_call_only(self):
        fp = self.make()
        rows = fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 10**9, 10**12, True, T)]), T)
        seen = []
        cid = MC.view(home=self.dir, fetch=lambda u: [], now=T)["calls"][0]["id"]
        d = MC.chart(cid, home=self.dir, fetch=lambda u: (seen.append(u), {"data": {"attributes": {"ohlcv_list": [[T - 300, 1, 1, 1, 1, 1]]}}})[1])
        self.assertIn("/pools/%s/" % POOL, seen[0])
        self.assertEqual([m["side"] for m in d["marks"]], ["buy"])
        self.assertNotIn(W1, json.dumps(d))
        for bad in ("../x", "<script>", rows[0]["id"], "0" * 15):
            with self.assertRaises(MC.CopyError):
                MC.chart(bad, home=self.dir, fetch=lambda u: {})


def node(code):
    js = "const P = require(%s);\n%s" % (json.dumps(str(ROOT / "desk" / "static" / "copycalls.js")), code)
    return subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout


EVIL = "<img src=x onerror=alert(1)>"


@unittest.skipUnless(shutil.which("node"), "Node is not installed")
class Page(unittest.TestCase):
    def test_missing_file_and_no_calls(self):
        out = json.loads(node("process.stdout.write(JSON.stringify([P.tableHtml(null), P.tableHtml({calls: []}), P.latencyHtml(null)]))"))
        self.assertIn("No copy calls yet", out[0])
        self.assertIn("No copy calls yet", out[1])
        self.assertIn("no calls yet", out[2])

    def test_hostile_text_is_escaped_and_links_are_checked(self):
        c = {"id": EVIL, "tag": EVIL, "side": "sell", "symbol": EVIL, "px_call": 0.0003, "buy_px": 0.0001, "sell_px": 0.0003,
             "move_pct": 200, "paper": {"status": "skipped", "why": EVIL}, "cant_sell": [EVIL], "dropped": None,
             "links": {"dexscreener": "javascript:alert(1)", "solscan": "https://solscan.io/token/" + EVIL, "rugcheck": "https://evil.example/" + MINT}}
        html = json.loads(node("process.stdout.write(JSON.stringify(P.rowHtml(%s, 0)))" % json.dumps(c)))
        self.assertNotIn("<img", html)
        self.assertNotIn("javascript:", html)
        self.assertNotIn("evil.example", html)
        self.assertNotIn("solscan.io", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)

    def test_open_buy_and_sell_cells(self):
        out = json.loads(node("""process.stdout.write(JSON.stringify([
            P.resultCell({side: "buy", open: true, now_px: 0.0003, since_call_pct: 50}),
            P.resultCell({side: "sell", buy_px: 0.0001, sell_px: 0.0002, move_pct: 100}),
            P.resultCell({side: "buy", dropped: "never landed"}),
            P.paperCell({status: "closed", net_pct: -12.5})]))"""))
        self.assertIn("now $0.0003000", out[0])
        self.assertIn("+50.0%", out[0])
        self.assertIn("$0.0001000 → $0.0002000", out[1])
        self.assertIn("dropped (never landed)", out[2])
        self.assertIn("−12.5%", out[3])

    def test_the_panel_never_touches_the_swap_widget(self):
        src = (ROOT / "desk" / "static" / "copycalls.js").read_text(encoding="utf-8")
        for word in ("window.Jupiter", "jup.ag", "openJup", "closeJup", "TERMINAL.", "jup-target", "t-swap"):
            self.assertNotIn(word, src)


if __name__ == "__main__":
    unittest.main()


from tests.test_desk import DemoCase  # noqa: E402
from tests.test_meme_terminal import Route as _Route  # noqa: E402


class CopyRoutes(DemoCase):
    """The two routes over HTTP, with the follower's folder missing: an empty list and a plain 400, never a crash."""
    call = _Route.call

    def setUp(self):
        super().setUp()
        import threading
        from desk.server import serve
        self.httpd = serve(self.desk(), None, 0)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.tmp = Path(tempfile.mkdtemp(prefix="copyroute-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        p = mock.patch.object(MC, "HOME", self.tmp / "missing")
        p.start()
        self.addCleanup(p.stop)

    def test_copycalls_with_no_file(self):
        code, hdr, b = self.call("/api/meme/copycalls")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(b)["calls"], [])

    def test_copychart_refuses_unknown_and_malformed_ids(self):
        for q in ("0" * 16, "../../etc", "%3Cscript%3E"):
            code, _, b = self.call("/api/meme/copychart?id=" + q)
            self.assertEqual(code, 400)
            self.assertIn("error", json.loads(b))


class GraceCatchupAndNtfyBlock(GuardAndPause):
    """The 2026-11-30 re-pin: the guard ignores the catch-up, the catch-up reads the swaps still inside the 120 s window
    first, and one shared ntfy block stops every sender after a 429."""

    def test_a_catch_up_spike_does_not_pause_but_a_post_grace_lag_does(self):
        start = T
        g = FP.Guard(self.dir / "events.jsonl", start + FP.GUARD_GRACE_S)
        self.events([self.ev(start + i, 300.0, missed=i % 2 == 0) for i in range(0, 300, 10)])   # the catch-up
        g.feed()
        self.assertIsNone(g.check([start + 5], now=start + 400))         # inside the grace: ignored
        self.assertIsNone(g.check([start + 5], now=start + FP.GUARD_GRACE_S + 60))
        self.events([self.ev(start + FP.GUARD_GRACE_S + 10 + i, 1.0) for i in range(25)])
        g.feed()
        self.assertIsNone(g.check([], now=start + FP.GUARD_GRACE_S + 100))
        self.events([self.ev(start + FP.GUARD_GRACE_S + 200 + i, 40.0) for i in range(10)])
        g.feed()
        self.assertIn("p90 40.0 s", g.check([], now=start + FP.GUARD_GRACE_S + 300))

    def test_a_post_grace_miss_after_a_429_pauses(self):
        g = FP.Guard(self.dir / "events.jsonl", T + FP.GUARD_GRACE_S)
        self.events([self.ev(T + FP.GUARD_GRACE_S + 30, 130.0, missed=True)])
        g.feed()
        self.assertIn("missed after a Helius 429", g.check([T + FP.GUARD_GRACE_S + 20], now=T + FP.GUARD_GRACE_S + 40))

    def test_catch_up_reads_the_window_first_oldest_first_both_arms_mixed(self):
        now = T + 1000
        sigs = [{"signature": "old1", "blockTime": now - 500}, {"signature": "new_sell", "blockTime": now - 30},
                {"signature": "old2", "blockTime": now - 300}, {"signature": "new_buy", "blockTime": now - 90},
                {"signature": "edge", "blockTime": now - 120}, {"signature": "noblock"}]
        self.assertEqual([s["signature"] for s in F.catchup_order(sigs, now)],
                         ["edge", "new_buy", "new_sell", "noblock", "old1", "old2"])

    def test_backfill_reads_every_wallet_then_processes_in_catch_up_order(self):
        now = T + 1000
        lists = {W1: [{"signature": "a_new", "blockTime": now - 20, "err": None}, {"signature": "a_old", "blockTime": now - 400, "err": None}],
                 W2: [{"signature": "b_new", "blockTime": now - 60, "err": None}, {"signature": "shared", "blockTime": now - 700, "err": None},
                      {"signature": "b_fail", "blockTime": now - 10, "err": {"x": 1}}]}
        lists[W1].append({"signature": "shared", "blockTime": now - 700, "err": None})
        calls = []

        class H:
            def rpc(self, method, params):
                calls.append(method)
                return lists[params[0]]
        eng = type("E", (), {})()
        eng.state = {"last_sig": {W1: "x", W2: "y"}, "seen": ["a_old_seen"]}
        order = []
        with mock.patch.object(F, "process", lambda h, e, sig, log: order.append(sig)):
            F.backfill(H(), eng, [W1, W2], lambda m: None, clock=lambda: now)
        self.assertEqual(calls, ["getSignaturesForAddress"] * 2)          # every list before any transaction
        self.assertEqual(order, ["b_new", "a_new", "shared", "a_old"])   # window first (oldest first), then the rest, once each
        self.assertEqual(eng.state["last_sig"], {W1: "a_new", W2: "b_new"})

    def test_one_shared_ntfy_block_with_retry_after(self):
        self.assertIsNone(C.ntfy_blocked_until(T))
        until = C.ntfy_block("copy digest", "error: HTTP 429 from https://ntfy.sh", T)
        self.assertEqual(until, T + C.NTFY_BLOCK_S)                      # 30 minutes
        self.assertEqual(C.ntfy_blocked_until(T + 60), T + 1800)
        self.assertIsNone(C.ntfy_blocked_until(T + 1801))
        self.assertEqual(C.retry_after_s("error: HTTP 429 from https://ntfy.sh (retry-after 7200)"), 7200.0)
        self.assertEqual(C.ntfy_block("x", "y", T + 100, retry_after=7200), T + 100 + 7200)   # a longer Retry-After wins
        self.assertEqual(C.ntfy_block("x", "y", T + 200), T + 100 + 7200)                     # never shortened
        fp = self.make()
        self.assertEqual(fp.pause("lag"), "ntfy_blocked")                # the DUET push waits too
        self.assertEqual([o for o in self.order if isinstance(o, tuple)], [])


class FollowerCalls(Home):
    """Calls from the paper follower: one per transaction with the fast path's, kept while paused, never for a missed swap."""

    def tx(self, sig, ts, buy=True):
        lam = (5e9, 4e9) if buy else (4e9, 5.2e9)
        tok = (0, 1000) if buy else (1000, 0)
        return {"slot": 1, "blockTime": ts, "meta": {"err": None, "preBalances": [int(lam[0]), 0], "postBalances": [int(lam[1]), 0],
                "preTokenBalances": [{"accountIndex": 1, "mint": MINT, "owner": W1, "uiTokenAmount": {"amount": str(int(tok[0] * 1e6)), "decimals": 6}}] if tok[0] else [],
                "postTokenBalances": [{"accountIndex": 1, "mint": MINT, "owner": W1, "uiTokenAmount": {"amount": str(int(tok[1] * 1e6)), "decimals": 6}}] if tok[1] else []},
                "transaction": {"signatures": [sig], "message": {"accountKeys": [{"pubkey": W1, "signer": True}, {"pubkey": "TokAcct", "signer": False}]}}}

    def test_the_fast_paths_earlier_sighting_is_the_one_kept(self):
        fp = self.make()
        fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 10**9, 10**12, True, T)]), T + 0.5)    # processed
        fp.from_follower(self.tx(SIG, T), T + 2.0)                                                       # confirmed
        self.assertEqual(fp.flush_follower(now=T + 2.0 + FP.FOLLOWER_HOLD_S), [])
        rows = FP.read_rows(self.dir / FP.CALLS)
        self.assertEqual([(r["src"], r["t_seen"]) for r in rows], [("logs", T + 0.5)])

    def test_with_the_fast_path_paused_the_follower_still_writes_calls_and_the_digest_runs(self):
        fp = self.make()
        fp.paused = {"why": "test"}
        self.assertEqual(fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 10**9, 10**12, True, T)]), T), [])
        fp.from_follower(self.tx(SIG, T), T + 2.0)
        self.assertEqual(fp.flush_follower(now=T + 3.0), [])                                   # still held
        rows = fp.flush_follower(now=T + 2.0 + FP.FOLLOWER_HOLD_S)
        self.assertEqual([(r["src"], r["t_seen"], r["first_buy"]) for r in rows], [("follower", T + 2.0, True)])
        self.assertEqual(fp.pending, {})                                                          # confirmed: no drop check
        self.assertNotIn("getTransaction", self.order)
        self.clk.t = (int((T + 10) // FP.DIGEST_S) + 1) * FP.DIGEST_S + 1
        self.assertEqual(fp.digest()["coins"], 1)

    def test_a_missed_swap_is_no_call_and_controls_get_none(self):
        fp = self.make()
        fp.from_follower(self.tx(SIG, T), T + 121)                                                # seen > 120 s late
        self.assertEqual(fp.flush_follower(now=T + 500), [])
        self.assertFalse((self.dir / FP.CALLS).exists())
