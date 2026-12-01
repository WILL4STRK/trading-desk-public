"""The live follower's Helius pacing (infrastructure, 2026-12-01): an adaptive pace (5/s, halves on a 429, +1/s per clean
minute, at most 6) and no getTransaction for a notification whose logs show no token program. The paper files stay byte
for byte the same on recorded transactions. Also the Telegram sender's retries on a timeout. No network."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from research.copy import common as C
from research.copy import fastpath as FP
from research.copy import follow as F
from tests.test_copy_fastpath import Digest

FIX = json.loads((Path(__file__).parent / "fixtures" / "helius_v1" / "swaps.json").read_text(encoding="utf-8"))["txs"]
SYSTEM_LOGS = ["Program 11111111111111111111111111111111 invoke [1]", "Program 11111111111111111111111111111111 success"]


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Adaptive(unittest.TestCase):
    def test_starts_at_5_halves_on_a_429_and_climbs_1_per_clean_minute_to_6(self):
        clk = Clock(0.0)
        p = C.AdaptivePacer(clock=clk, sleep=lambda s: None)
        p.wait()
        self.assertEqual(p.per, 5)
        p.on_429()
        self.assertEqual(p.per, 2)
        p.on_429()
        p.on_429()
        self.assertEqual(p.per, 1)                                   # never below 1
        clk.t += 59
        p.wait()
        self.assertEqual(p.per, 1)                                   # not yet a clean minute
        clk.t += 1
        p.wait()
        self.assertEqual(p.per, 2)
        clk.t += 600
        p.wait()
        self.assertEqual(p.per, 6)                                   # at most 6
        clk.t += 30
        p.on_429()
        clk.t += 59
        p.wait()
        self.assertEqual(p.per, 3)                                   # the 429 restarted the clean minute

    def test_the_pace_holds_the_rate(self):
        clk, slept = Clock(0.0), []

        def sleep(s):
            slept.append(s)
            clk.t += s
        p = C.AdaptivePacer(clock=clk, sleep=sleep)
        for _ in range(5):
            p.wait()
        self.assertEqual(slept, [])
        p.wait()                                                     # the sixth call in one second waits
        self.assertEqual(len(slept), 1)

    def test_a_helius_429_slows_the_pace(self):
        h = C.Helius("pacing-test-key-0001", post=None)
        self.addCleanup(C._KEYS.discard, "pacing-test-key-0001")   # the mask list is global
        h.pace = C.AdaptivePacer(sleep=lambda s: None)
        answers = [RuntimeError("HTTP 429 from x"), {"result": 7}]

        def post(url, body):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        h.post = post
        with mock.patch.object(C.time, "sleep", lambda s: None):
            self.assertEqual(h.rpc("getSlot", []), 7)
        self.assertEqual(h.pace.per, 2)
        self.assertEqual(len(h.r429), 1)


class LogFilter(unittest.TestCase):
    def test_only_complete_logs_with_no_token_program_skip_the_read(self):
        self.assertTrue(F.no_token_program(SYSTEM_LOGS))
        self.assertFalse(F.no_token_program(None))                   # no logs: read it
        self.assertFalse(F.no_token_program([]))
        self.assertFalse(F.no_token_program(SYSTEM_LOGS + ["Log truncated"]))
        for p in F.TOKEN_PROGRAMS:
            self.assertFalse(F.no_token_program(SYSTEM_LOGS + ["Program %s invoke [2]" % p]))

    def test_every_recorded_swap_shows_a_token_program(self):
        for v, x in FIX.items():
            with self.subTest(v):
                self.assertTrue(C.parse_swaps(x["tx"]))
                self.assertFalse(F.no_token_program(x["tx"]["meta"]["logMessages"]))


def plain_tx(sig, payer, ts):
    """A transaction with no token balance at all (a SOL transfer): no swap."""
    return {"slot": 1, "blockTime": ts, "meta": {"err": None, "preBalances": [5 * 10 ** 9, 0], "postBalances": [4 * 10 ** 9, 10 ** 9],
            "preTokenBalances": [], "postTokenBalances": [], "logMessages": SYSTEM_LOGS},
            "transaction": {"signatures": [sig], "message": {"accountKeys": [{"pubkey": payer, "signer": True},
                                                                             {"pubkey": "Dest111", "signer": False}]}}}


class PaperUnchangedWithTheFilter(unittest.TestCase):
    """The three recorded swaps (tests/fixtures/helius_v1) between transactions with no token program, once read one by
    one as now and once through the filter: every paper file is byte for byte the same, with fewer Helius reads."""

    def run_engine(self, home, filtered):
        txs = []
        for i, x in enumerate(sorted(FIX.values(), key=lambda x: x["tx"]["blockTime"])):
            tx, payer = x["tx"], x["expected"]["signer"]
            txs.append((plain_tx("plain%d" % i, payer, tx["blockTime"] - 1), SYSTEM_LOGS))
            txs.append((tx, tx["meta"]["logMessages"]))
        trunc = plain_tx("trunc", txs[1][0]["transaction"]["message"]["accountKeys"][0]["pubkey"], txs[-1][0]["blockTime"])
        txs.append((trunc, SYSTEM_LOGS + ["Log truncated"]))
        by_sig = {t["transaction"]["signatures"][0]: t for t, _ in txs}
        wallets = {x["expected"]["signer"] for x in FIX.values()}
        t0 = min(x["tx"]["blockTime"] for x in FIX.values())
        rs = {w: [{"arm": "C1", "tag": "C1-%02d" % i, "cluster": None, "stats": {"runners": 6}, "start": t0 - 3600}]
              for i, w in enumerate(sorted(wallets))}
        clk = Clock(t0)
        prices = lambda ms: {m: {"px": 1.0, "liq": 100000.0, "native": 0.01, "pool": "Pool1", "symbol": "TST", "t": clk()} for m in ms}
        e = F.Engine(home, rs, prices, lambda m: [], alerter=None, clock=clk)
        reads = []

        class H:
            def rpc(self, method, params):
                reads.append(params[0])
                return by_sig[params[0]]
        stamp = mock.patch.object(F.time, "time", clk)                # process() stamps detections with time.time()
        stamp.start()
        self.addCleanup(stamp.stop)
        for tx, logs in txs:
            clk.t = tx["blockTime"] + 2
            sig = tx["transaction"]["signatures"][0]
            if filtered:
                F.on_sig(H(), e, sig, logs, lambda m: None)
            else:
                F.process(H(), e, sig, lambda m: None)
            e.tick()
            e.save()
        clk.t += 400
        e.tick()
        e.save()
        stamp.stop()
        files = {n: (Path(home) / n).read_bytes() for n in ("events.jsonl", "fills.jsonl", "closes.jsonl", "state.json")
                 if (Path(home) / n).exists()}
        return files, reads

    def test_paper_files_identical_with_fewer_reads(self):
        a, b = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        try:
            (plain, r_plain), (filt, r_filt) = self.run_engine(a, False), self.run_engine(b, True)
            self.assertIn("events.jsonl", plain)
            self.assertEqual(len(plain["events.jsonl"].splitlines()), 3)    # the three recorded swaps
            self.assertEqual(plain, filt)
            self.assertEqual(len(r_plain), 7)
            self.assertEqual(sorted(r_filt), sorted([x["tx"]["transaction"]["signatures"][0] for x in FIX.values()] + ["trunc"]))
        finally:
            shutil.rmtree(a, ignore_errors=True)
            shutil.rmtree(b, ignore_errors=True)


class FastPathFilter(unittest.TestCase):
    """The fast path skips the same reads (2026-12-01, after PR #63: in the first hour of d056bff it made 3,357 of the
    4,509 Helius calls, every one a getTransaction with no token balance change). Alert-only: the paper engine never
    reads it. On the recorded swaps mixed with no-token notifications, calls.jsonl is byte for byte the same."""

    def run_fast(self, home, filtered):
        txs = []
        for i, x in enumerate(sorted(FIX.values(), key=lambda x: x["tx"]["blockTime"])):
            tx, payer = x["tx"], x["expected"]["signer"]
            txs.append((payer, plain_tx("plain%d" % i, payer, tx["blockTime"] - 1), SYSTEM_LOGS))
            txs.append((payer, tx, tx["meta"]["logMessages"]))
        by_sig = {t["transaction"]["signatures"][0]: t for _, t, _ in txs}
        t0 = min(x["tx"]["blockTime"] for x in FIX.values())
        rs = {w: [{"arm": "C1", "tag": "C1-%02d" % i, "cluster": None, "stats": {}, "start": t0 - 3600}]
              for i, w in enumerate(sorted({w for w, _, _ in txs}))}
        clk, reads = Clock(t0), []

        def rpc(method, params):
            reads.append((method, params[0]))
            return by_sig.get(params[0]) if method == "getTransaction" else None
        prices = lambda ms: {m: {"px": 0.0002, "pool": "Pool1", "symbol": "TST", "t": clk()} for m in ms}
        fp = FP.FastPath(home, rs, rpc, lambda t, m: "sent", prices, lambda refresh=False: 200.0, lambda m: "TST",
                         lambda s: True, lambda m: None, clock=clk)
        with mock.patch.object(C, "no_token_program", C.no_token_program if filtered else (lambda logs: False)):
            for w, tx, logs in txs:
                clk.t = tx["blockTime"] + 1
                fp.on_notification(w, {"signature": tx["transaction"]["signatures"][0], "err": None, "logs": logs}, clk.t)
        return (Path(home) / FP.CALLS).read_bytes(), reads

    def test_no_token_notification_makes_no_read_and_no_call(self):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        w = next(iter(FIX.values()))["expected"]["signer"]
        reads = []
        fp = FP.FastPath(home, {w: [{"arm": "C1", "tag": "C1-01", "cluster": None, "stats": {}, "start": 0}]},
                         lambda m, p: reads.append(m) or plain_tx(p[0], w, 1e9), lambda t, m: "sent", lambda ms: {}, lambda refresh=False: 200.0,
                         lambda m: None, lambda s: True, lambda m: None, clock=Clock(1e9))
        self.assertEqual(fp.on_notification(w, {"signature": "s1", "err": None, "logs": SYSTEM_LOGS}, 1e9), [])
        self.assertEqual(reads, [])
        fp.on_notification(w, {"signature": "s2", "err": None, "logs": SYSTEM_LOGS + ["Log truncated"]}, 1e9)
        self.assertEqual(reads[:1], ["getTransaction"])                # truncated logs: still read

    def test_calls_identical_with_fewer_reads(self):
        a, b = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, a, True)
        self.addCleanup(shutil.rmtree, b, True)
        (plain, r_plain), (filt, r_filt) = self.run_fast(a, False), self.run_fast(b, True)
        self.assertTrue(plain.strip())
        self.assertEqual(len(plain.splitlines()), len(FIX))           # one call per recorded swap
        self.assertEqual(plain, filt)
        tx_plain = [s for m, s in r_plain if m == "getTransaction"]
        tx_filt = [s for m, s in r_filt if m == "getTransaction"]
        self.assertEqual([s for s in tx_plain if not s.startswith("plain")], tx_filt)
        self.assertEqual(len(tx_plain) - len(tx_filt), len(FIX))      # every no-token read is gone


class TelegramRetries(Digest):
    TOKEN = "123456:SECRET-token-value"

    def tg(self, http, logs):
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            self.clk.t += s
        return FP.Telegram(self.TOKEN, -100, logs.append, http=http, clock=self.clk, sleep=sleep), sleeps

    def test_a_timeout_is_tried_again_2_s_apart_then_sent(self):
        n, logs = [0], []

        def http(url, body):
            n[0] += 1
            if n[0] <= 2:
                raise RuntimeError("URLError: <urlopen error _ssl.c:1015: The handshake operation timed out>")
        t, sleeps = self.tg(http, logs)
        self.assertEqual(t.send_one("x", "sig1:w:C1:buy"), "sent")
        self.assertEqual(n[0], 3)
        self.assertEqual(sleeps, [2.0, 2.0])
        self.assertEqual(logs, [])

    def test_three_retries_then_telegram_lost_with_the_call_id(self):
        n, logs = [0], []

        def http(url, body):
            n[0] += 1
            raise RuntimeError("ConnectionResetError: [WinError 10054] reset by %s" % url)
        t, sleeps = self.tg(http, logs)
        t("title", "x", "sig1:w:C1:buy")
        self.assertEqual(t.send_one(*t.q.get_nowait()), "lost")
        self.assertEqual(n[0], 4)                                    # the first try and 3 retries
        self.assertEqual(sleeps, [2.0, 2.0, 2.0])
        self.assertEqual(len(logs), 1)
        self.assertTrue(logs[0].startswith("telegram lost sig1:w:C1:buy after 3 retries"))
        self.assertNotIn(self.TOKEN, logs[0])

    def test_an_http_error_is_not_retried(self):
        n, logs = [0], []

        def http(url, body):
            n[0] += 1
            raise RuntimeError("HTTP 400 from x")
        t, _ = self.tg(http, logs)
        self.assertEqual(t.send_one("x", "c"), "error")
        self.assertEqual(n[0], 1)


if __name__ == "__main__":
    unittest.main()
