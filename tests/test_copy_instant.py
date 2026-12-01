"""Instant copy alerts: the [COPY NOW] consensus push and the optional Telegram channel (research/copy/fastpath.py).
The paper files stay byte for byte the same with both on. Synthetic data in temp folders; no network."""
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from research.copy import common as C
from research.copy import fastpath as FP
from tests.test_copy_fastpath import Digest, PaperUnchanged, coin


class CopyNow(Digest):
    """N distinct C1 wallets first-buy one coin within 10 minutes: one ntfy push at once, one per coin per 24 h."""

    def make_n(self, n_wallets, n, rugs=None):
        fp = self.make_c1(n_wallets)
        fp.consensus = FP.Consensus(n, last=fp.consensus.last)
        fp.rugs = rugs
        return fp

    def test_the_nth_wallet_fires_one_push_at_once_in_the_set_format(self):
        fp = self.make_n(4, 3, rugs=lambda m, cache: {"pulled": 2, "crash": 0, "rugcheck": 0})
        a = coin(1)
        self.buy(fp, 0, a, 1)                                        # own price 1e-3 SOL at $200 = $0.2... per token unit
        self.clk.t += 120
        self.buy(fp, 1, a, 2)
        self.assertEqual(self.pushes, [])                            # 2 of 3
        self.clk.t += 180
        self.now_px[a] = 0.0003
        self.buy(fp, 2, a, 3)                                        # the third wallet, 5 min after the first
        self.assertEqual(len(self.pushes), 1)                        # at once: no digest slot has ended
        title, msg = self.pushes[0]
        self.assertEqual(title, "[COPY NOW] S%s · 3 wallets in 5 min · first at $0.0002000 · now $0.0003000 (+50%%)" % a[:3])
        lines = msg.split("\n")
        self.assertIn("2", lines[1])                                 # the rug badge line (2 pulled)
        self.assertEqual(lines[2], "https://dexscreener.com/solana/" + a)
        self.assertEqual(lines[-1], C.ALERT_DISCLAIMER)
        self.clk.t += 60
        self.buy(fp, 3, a, 4)                                        # a fourth wallet the same day: no second push
        self.assertEqual(len(self.pushes), 1)
        rec = FP.read_rows(self.dir / FP.NOWS)
        self.assertEqual([(r["tags"], r["push"]) for r in rec], [(["C1-01", "C1-02", "C1-03"], "sent")])

    def test_wallets_more_than_ten_minutes_apart_do_not_fire(self):
        fp = self.make_n(3, 3)
        a = coin(2)
        self.buy(fp, 0, a, 1)
        self.clk.t += 400
        self.buy(fp, 1, a, 2)
        self.clk.t += 400                                            # 800 s after the first: out of its window
        self.buy(fp, 2, a, 3)
        self.assertEqual(self.pushes, [])

    def test_a_restart_keeps_the_24_hour_quiet_and_the_ntfy_block_holds(self):
        fp = self.make_n(4, 2)
        a, b = coin(3), coin(4)
        self.buy(fp, 0, a, 1)
        self.buy(fp, 1, a, 2)
        self.assertEqual(len(self.pushes), 1)
        fp2 = self.make_n(4, 2)                                      # a restart in the same folder (new push list)
        self.clk.t += 3600
        self.buy(fp2, 2, a, 3)
        self.buy(fp2, 3, a, 4)
        self.assertEqual(self.pushes, [])                            # still quiet on a
        C.ntfy_block("test", "HTTP 429", self.clk())
        self.buy(fp2, 0, b, 5)
        self.buy(fp2, 1, b, 6)
        self.assertEqual(self.pushes, [])
        self.assertEqual(FP.read_rows(self.dir / FP.NOWS)[-1]["push"], "ntfy_blocked")

    def test_quiet_ends_after_24_hours(self):
        c = FP.Consensus(2)
        self.assertIsNone(c.add("m", "A", 0))
        self.assertEqual([x[1] for x in c.add("m", "B", 60)], ["A", "B"])
        self.assertIsNone(c.add("m", "C", 3600))
        self.assertIsNone(c.add("m", "D", 3700))
        self.assertIsNone(c.add("m", "E", 86460))
        self.assertIsNotNone(c.add("m", "F", 86470))

    def test_replay_counts_by_n(self):
        buys = [(0, "m", "A"), (100, "m", "B"), (200, "m", "C"), (5000, "k", "A"), (5100, "k", "B")]
        self.assertEqual(len(FP.replay_consensus(buys, 2)), 2)
        self.assertEqual(len(FP.replay_consensus(buys, 3)), 1)
        self.assertEqual(len(FP.replay_consensus(buys, 4)), 0)

    def test_the_chosen_n(self):
        self.assertEqual((FP.CONSENSUS_N, FP.CONSENSUS_WINDOW_S, FP.CONSENSUS_QUIET_S), (5, 600.0, 86400.0))


class TelegramChannel(Digest):
    """Every first buy and every sell to Telegram, at most 1 a second, from a queue; the token never in a log."""
    TOKEN = "123456:SECRET-token-value"

    def tg(self, http, logs, **kw):
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            self.clk.t += s
        return FP.Telegram(self.TOKEN, -100, logs.append, http=http, clock=self.clk, sleep=sleep, **kw), sleeps

    def test_no_file_no_telegram_and_a_bad_file_never_logs_its_text(self):
        logs, p = [], self.dir / "telegram.json"
        self.assertIsNone(FP.Telegram.load(logs.append, path=p))
        p.write_text('{"token": "%s"' % self.TOKEN, encoding="utf-8")   # torn JSON
        self.assertIsNone(FP.Telegram.load(logs.append, path=p))
        self.assertTrue(logs)
        self.assertFalse(any(self.TOKEN in x for x in logs))
        p.write_text(json.dumps({"token": self.TOKEN, "chat_id": 7}), encoding="utf-8")
        self.assertIsInstance(FP.Telegram.load(logs.append, path=p), FP.Telegram)

    def test_first_buys_and_sells_are_sent_repeat_buys_are_not(self):
        fp = self.make_c1(1)
        got = []
        fp.tg = lambda title, msg: got.append(msg)
        a = coin(5)
        self.buy(fp, 0, a, 1)                                        # first buy
        self.buy(fp, 0, a, 2)                                        # a second buy of the same coin: not sent
        self.buy(fp, 0, a, 3, buy=False)                             # sell
        self.assertEqual(len(got), 2)
        self.assertTrue(got[0].startswith("[COPY] C1-01 BUY "))      # the call's own text, as the old per-call push
        self.assertIn(" SELL ", got[1].split("\n")[0])
        self.assertIn("https://dexscreener.com/solana/" + a, got[0])

    def test_one_message_a_second_and_a_flood_429_waits_as_told(self):
        sent, logs, n = [], [], [0]

        def http(url, body):
            n[0] += 1
            if n[0] == 2:
                raise RuntimeError(C.mask("HTTP 429 from %s (retry-after 3)" % url))
            sent.append((self.clk(), body["text"]))
        t, _ = self.tg(http, logs)
        for i in range(3):
            t("title", "m%d" % i)
        t0 = self.clk()
        for _ in range(3):
            self.assertEqual(t.send_one(t.q.get_nowait()), "sent")
        self.assertEqual([x[1] for x in sent], ["m0", "m1", "m2"])
        self.assertEqual(sent[0][0], t0)
        self.assertEqual(sent[1][0] - t0, 1.0 + 3.0)                  # one second, then the 429's 3 s
        self.assertEqual(sent[2][0] - sent[1][0], 1.0)
        self.assertFalse(any(self.TOKEN in x for x in logs))

    def test_errors_never_show_the_token_and_a_full_queue_drops(self):
        logs = []

        def http(url, body):
            raise RuntimeError("HTTP 400 from %s" % url)             # a raw URL, token included
        t, _ = self.tg(http, logs, maxq=1)
        self.assertEqual(t.send_one("x"), "error")
        self.assertTrue(logs)
        self.assertFalse(any(self.TOKEN in x for x in logs))
        t("t", "a")
        t("t", "b")
        self.assertEqual(t.dropped, 1)


class PaperUnchangedWithInstantAlerts(PaperUnchanged):
    """The paper files stay byte-identical with the [COPY NOW] push (N=1, so it fires) and a Telegram sender attached."""

    def test_fills_identical_with_copy_now_and_telegram(self):
        a, b = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        orig = FP.FastPath.__init__
        msgs = []

        def init(self_, *args, **kw):
            kw.update(consensus_n=1, tg=lambda t, m: msgs.append(m))
            orig(self_, *args, **kw)
        try:
            plain = self.run_engine(a, False)
            with mock.patch.object(FP.FastPath, "__init__", init):
                inst = self.run_engine(b, True)
            self.assertEqual(set(plain), {"events.jsonl", "fills.jsonl", "closes.jsonl", "state.json"})
            self.assertEqual(plain, inst)                             # fills, closes, events, state.json byte for byte
            self.assertEqual(len(FP.read_rows(b / FP.NOWS)), 1)       # it did fire
            self.assertEqual(len(msgs), 2)                            # the buy and the sell went to Telegram
        finally:
            shutil.rmtree(a, ignore_errors=True)
            shutil.rmtree(b, ignore_errors=True)
