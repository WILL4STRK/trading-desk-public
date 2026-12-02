"""Instant copy alerts: the [COPY NOW] consensus push and the optional Telegram channel (research/copy/fastpath.py).
The paper files stay byte for byte the same with both on. Synthetic data in temp folders; no network."""
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from research.copy import common as C
from research.copy import fastpath as FP
from research.copy import follow as FO
from tests.test_copy_fastpath import Digest, PaperUnchanged, coin, note, trade_log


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

    @mock.patch.object(FP, "TG_STRONG_ONLY", False)
    def test_first_buys_and_sells_are_sent_repeat_buys_are_not(self):
        fp = self.make_c1(1)
        got = []
        fp.tg = lambda title, msg, cid=None: got.append(msg)
        a = coin(5)
        self.buy(fp, 0, a, 1)                                        # first buy
        self.buy(fp, 0, a, 2)                                        # a second buy of the same coin: not sent
        self.buy(fp, 0, a, 3, buy=False)                             # sell
        self.assertEqual(len(got), 2)
        self.assertTrue(got[0].startswith("🟡 C1-01 BUY "))          # the tiered line (TelegramTiers)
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
            self.assertEqual(t.send_one(*t.q.get_nowait()), "sent")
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

    @mock.patch.object(FP, "TG_STRONG_ONLY", False)
    def test_fills_identical_with_copy_now_and_telegram(self):
        a, b = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        orig = FP.FastPath.__init__
        msgs = []

        def init(self_, *args, **kw):
            kw.update(consensus_n=1, tg=lambda t, m, cid=None: msgs.append(m))
            orig(self_, *args, **kw)
        try:
            plain = self.run_engine(a, False)
            with mock.patch.object(FP.FastPath, "__init__", init):
                inst = self.run_engine(b, True)
            self.assertEqual(set(plain), {"events.jsonl", "fills.jsonl", "closes.jsonl", "state.json"})
            self.assertEqual(plain, inst)                             # fills, closes, events, state.json byte for byte
            self.assertEqual(len(FP.read_rows(b / FP.NOWS)), 1)       # it did fire
            self.assertEqual(len(msgs), 3)                            # the buy, the [COPY NOW] and the sell went to Telegram
        finally:
            shutil.rmtree(a, ignore_errors=True)
            shutil.rmtree(b, ignore_errors=True)


class TelegramTiers(Digest):
    """Telegram gets first buys of 1 SOL or more, their sells and every [COPY NOW]; each line starts with its tier."""

    strong_only = False                                              # these tests cover every tier; StrongOnly below covers the default

    def make(self, n_wallets, liq=25000.0, cant=None, rug=None):
        p = mock.patch.object(FP, "TG_STRONG_ONLY", getattr(self, "strong_only", False))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(FP, "TG_NOW_NO_SELLER", getattr(self, "now_no_seller", False))
        p.start()
        self.addCleanup(p.stop)
        fp = self.make_c1(n_wallets)
        self.got, self.asked = [], []
        fp.tg = lambda title, msg, cid=None: self.got.append(msg)
        prices = fp.prices
        fp.prices = lambda ms: {m: dict(v, liq=liq) for m, v in prices(ms).items()}

        def cs(m):
            self.asked.append(m)
            return [] if cant is None else cant
        fp.cant_sell_fn = cs
        fp.rugs = (lambda m, cache: rug) if rug else None
        return fp

    def trade(self, fp, wallet_i, mint, k, sol, buy=True):
        w = self.w[wallet_i]
        return fp.on_notification(w, note("%02d" % k + "7" * 85, [trade_log(mint, w, int(sol * 10**9), 10**12, buy, int(self.clk()))]), self.clk())

    def line(self, i):
        return self.got[i].split("\n")[0]

    def test_small_buys_and_their_sells_are_skipped_but_still_written(self):
        fp = self.make(1)
        a, b = coin(11), coin(12)
        self.trade(fp, 0, a, 1, 0.5)
        self.trade(fp, 0, a, 2, 0.5, buy=False)
        self.assertEqual(self.got, [])
        self.assertEqual([r["tg"] for r in FP.read_rows(self.dir / FP.CALLS)], [None, None])   # the Terminal has both
        self.trade(fp, 0, b, 3, 1.0)
        self.assertEqual(self.line(0), "🟡 C1-01 BUY S%s · 1.00 SOL · $0.0002000 · liq $25k · mcap ?" % b[:3])
        self.assertEqual(self.got[0].split("\n")[1], "https://dexscreener.com/solana/" + b)
        self.assertEqual(self.asked, [])                             # not a STRONG candidate: no can't-sell check

    def test_sells_green_in_profit_white_at_a_loss_and_a_restart_keeps_them(self):
        fp = self.make(1)
        a, b = coin(13), coin(14)
        self.trade(fp, 0, a, 1, 1.0)
        self.trade(fp, 0, b, 2, 1.0)
        self.trade(fp, 0, a, 3, 1.5, buy=False)                      # 1.5x the buy's own price
        self.assertEqual(self.line(2), "🟢 C1-01 SELL S%s · 1.50 SOL · +50%% since call · $0.0003000 · mcap ?" % a[:3])
        fp2 = self.make(1)                                           # a restart: b's buy was sent, so its sell goes
        self.trade(fp2, 0, b, 4, 0.5, buy=False)
        self.assertEqual(self.line(0), "⚪ C1-01 SELL S%s · 0.50 SOL · -50%% since call · $0.00010000 · mcap ?" % b[:3])

    def test_strong_three_wallets_in_ten_minutes(self):
        fp = self.make(3)
        a = coin(15)
        self.trade(fp, 0, a, 1, 1.0)
        self.clk.t += 120
        self.trade(fp, 1, a, 2, 1.0)
        self.clk.t += 240
        self.trade(fp, 2, a, 3, 1.2)
        self.assertEqual([self.line(i)[:1] for i in range(3)], ["🟡", "🟡", "🔴"])
        self.assertEqual(self.line(2), "🔴 STRONG · C1-03 BUY S%s · 1.20 SOL · 3 wallets in 6 min · $0.0002400 · liq $25k · mcap ?" % a[:3])
        self.assertEqual(self.asked, [a])

    def test_strong_a_top_five_wallet_with_two_sol(self):
        fp = self.make(6)
        a, b = coin(16), coin(17)
        self.trade(fp, 4, a, 1, 2.0)                                 # C1-05
        self.trade(fp, 5, b, 2, 3.0)                                 # C1-06: not top 5
        self.assertTrue(self.line(0).startswith("🔴 STRONG · C1-05 BUY "))
        self.assertTrue(self.line(1).startswith("🟡 C1-06 BUY "))

    def test_strong_needs_liquidity_a_clear_cant_sell_check_and_no_rug(self):
        k = 0
        for kw, start in (({"liq": 4900.0}, "🟡 C1-01"), ({"cant": ["honeypot (RugCheck)"]}, "🟡 C1-01"),
                          ({"cant": None}, "🔴 STRONG"), ({"rug": {"pulled": 1, "crash": 0, "rugcheck": 0}}, "🟡 ⚠️ C1-01")):
            fp = self.make(1, **kw)
            if "cant" in kw and kw["cant"] is None:
                fp.cant_sell_fn = lambda m: None                     # unknown: not STRONG
                start = "🟡 C1-01"
            k += 1
            self.trade(fp, 0, coin(18 + k), k, 2.5)
            self.assertTrue(self.line(0).startswith(start), (kw, self.line(0)))
            if "rug" in kw:
                self.assertIn("pulled liquidity", self.got[0].split("\n")[1])

    def test_copy_now_goes_to_telegram_whatever_the_size(self):
        fp = self.make(3)
        fp.consensus = FP.Consensus(3, last=fp.consensus.last)
        a = coin(30)
        for i in range(3):
            self.trade(fp, i, a, i + 1, 0.3)
            self.clk.t += 60
        self.assertEqual(len(self.got), 1)                           # only the [COPY NOW]: each buy was under 1 SOL
        self.assertEqual(self.line(0), "🔴 STRONG · [COPY NOW] S%s · 3 wallets in 2 min · $0.0002000 · liq $25k · mcap ?" % a[:3])

    def scenario(self, filter_on, n_sold):
        """5 wallets first-buy one coin (1.2 SOL each); n_sold of the first three sell before the 4th and 5th buy.
        Returns (files written, ntfy pushes, Telegram messages, the call rows' tg tiers) in a fresh folder."""
        self.dir = Path(tempfile.mkdtemp(prefix="tgrug-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clk.t = 1796058600.0
        with mock.patch.object(FP, "TG_RUG_FILTER", filter_on):
            fp = self.make(5)
            fp.consensus = FP.Consensus(5, last=fp.consensus.last)
            a = coin(50)
            for i in range(3):
                self.trade(fp, i, a, i + 1, 1.2)
                self.clk.t += 20
            for i in range(n_sold):
                self.trade(fp, i, a, i + 4, 1.2, buy=False)
                self.clk.t += 20
            for j, i in enumerate((3, 4)):
                self.trade(fp, i, a, j + 8, 1.2)
                self.clk.t += 20
            self.clk.t = 1796059205.0
            fp.digest()
        files = {p.name: p.read_bytes() for p in sorted(self.dir.glob("*.jsonl"))}
        return files, list(self.pushes), list(self.got), [r["tg"] for r in FP.read_rows(self.dir / FP.CALLS)]

    def test_rug_filter_marks_a_copy_now_whose_callers_mostly_sold(self):
        files, pushes, got, tiers = self.scenario(True, 3)
        firsts = [m.split("\n")[0] for m in got]
        buy4 = next(m for m in got if " BUY " in m and "4 wallets" in m)
        buy5 = next(m for m in got if " BUY " in m and "5 wallets" in m)
        now = next(m for m in got if "[COPY NOW]" in m)
        self.assertTrue(buy4.startswith("🟡 ⚠️ C1-04 BUY "))         # a STRONG candidate (4 wallets, liq $25k) with 3 sold: ⚠️
        self.assertEqual(buy4.split("\n")[1], "⚠️ 3 of 4 callers already sold")
        self.assertTrue(buy5.startswith("🟡 ⚠️ C1-05 BUY "))
        self.assertTrue(now.startswith("🟡 ⚠️ [COPY NOW] S"))
        self.assertEqual(now.split("\n")[1], "⚠️ 3 of 5 callers already sold")
        self.assertEqual(now.split("\n")[2][:30], "https://dexscreener.com/solana")
        self.assertEqual([x for x in firsts if x.startswith("🔴")][:1], [firsts[2]])   # the 3rd buy (3 wallets, none sold) is still STRONG

    def test_rug_filter_leaves_two_sold_alone_and_off_means_off(self):
        _, _, got, _ = self.scenario(True, 2)
        self.assertFalse(any("already sold" in m for m in got))
        self.assertTrue(next(m for m in got if "[COPY NOW]" in m).startswith("🔴 STRONG · [COPY NOW] S"))
        _, _, got, _ = self.scenario(False, 3)
        self.assertFalse(any("already sold" in m for m in got))
        self.assertTrue(next(m for m in got if "[COPY NOW]" in m).startswith("🔴 STRONG · [COPY NOW] S"))

    def test_rug_filter_changes_only_telegram_text(self):
        on = self.scenario(True, 3)
        off = self.scenario(False, 3)
        self.assertEqual(set(on[0]), {"calls.jsonl", "now-pushes.jsonl", "digests.jsonl"})
        self.assertEqual(on[0], off[0])                              # calls, now-pushes and digests byte for byte (ids and times from the clock)
        self.assertEqual(on[1], off[1])                              # ntfy: the [COPY NOW] push and the digest, same text
        self.assertEqual(on[3], off[3])                              # calls.jsonl keeps the unfiltered tier
        self.assertIn("strong", on[3])
        self.assertEqual(len(on[2]), len(off[2]))                    # same number of Telegram messages, only some texts differ
        self.assertNotEqual(on[2], off[2])
        self.assertEqual([m for m in on[2] if "already sold" not in m], [m for m in off[2] if m in on[2]])

    def test_a_restart_remembers_who_sold(self):
        self.scenario(True, 3)
        fp = self.make(5)                                            # same folder: the tracker is rebuilt from calls.jsonl
        self.assertEqual(len(fp.sold_tags[coin(50)]), 3)
        self.assertEqual(fp.sold_warn(coin(50), ["C1-01", "C1-02", "C1-03", "C1-04", "C1-05"]), "⚠️ 3 of 5 callers already sold")
        self.assertIsNone(fp.sold_warn(coin(50), ["C1-04", "C1-05"]))
        eight = ["C1-%02d" % i for i in range(1, 9)]
        self.assertIsNone(fp.sold_warn(coin(50), eight))             # 3 of 8 sold: fewer than half, no warning (the 2026-12-01 TOY win)
        fp.sold_tags[coin(50)].add("C1-04")
        self.assertEqual(fp.sold_warn(coin(50), eight), "⚠️ 4 of 8 callers already sold")

    def test_live_and_rebuilt_sold_tags_match(self):
        fp = self.make(5)
        a, b = coin(60), coin(61)
        self.trade(fp, 0, a, 1, 1.2)                                 # C1-01 buys a (first buy)
        self.clk.t += 5
        self.trade(fp, 0, a, 2, 0.2)                                 # ... and again, small and not a first buy
        self.trade(fp, 1, a, 3, 0.4, buy=False)                      # C1-02 sells a without any buy call: not counted
        self.trade(fp, 1, b, 4, 1.2)                                 # C1-02 buys b
        fp.open_buy.pop(("C1-02", b))                                # what check_dropped() does to a call that never landed
        self.trade(fp, 1, b, 5, 1.0, buy=False)                      # C1-02 sells b: counted, as the rebuild counts it
        self.trade(fp, 2, a, 6, 0.3)                                 # C1-03 buys a, sells a
        self.trade(fp, 2, a, 7, 0.4, buy=False)
        self.trade(fp, 0, a, 8, 0.5, buy=False)                      # C1-01 sells a
        self.assertEqual(fp.sold_tags, {a: {"C1-01", "C1-03"}, b: {"C1-02"}})
        rebuilt = self.make(5)                                       # same folder: rebuilt from calls.jsonl
        self.assertEqual(rebuilt.sold_tags, fp.sold_tags)
        self.assertEqual(rebuilt.bought, fp.bought)

    def test_the_settings(self):
        self.assertTrue(FP.TG_STRONG_ONLY and FP.TG_NOW_NO_SELLER)
        self.assertEqual((FP.TG_MIN_SOL, FP.STRONG_WALLETS, FP.STRONG_WINDOW_S, FP.STRONG_TOP_SOL, FP.STRONG_MIN_LIQ),
                         (1.0, 3, 600.0, 2.0, 5000.0))
        self.assertEqual((FP.TG_RUG_FILTER, FP.TG_SOLD_MIN), (True, 3))
        self.assertEqual(FP.STRONG_TOP, ("C1-01", "C1-02", "C1-03", "C1-04", "C1-05"))


class FollowCantSellWiring(TelegramTiers):
    """follow.make_cant_sell / make_busy, as start_fast wires them: the engine's cached answer decides; with no cache and
    a recent follower 429, no Helius call and no STRONG."""

    def wired(self, checks, r429):
        fp = self.make(1, liq=6000.0)                                # over the $5k bar
        self.helius = []
        eng = type("Eng", (), {"state": {"mint_checks": checks}})()
        follower = type("H", (), {"r429": r429})()
        own = lambda m: self.helius.append(m) or []                  # the fast path's own check (would be Helius)
        fp.cant_sell_fn = FO.make_cant_sell(eng, own, FO.make_busy(follower, clock=self.clk))
        return fp, checks

    def test_cached_cant_sell_is_yellow(self):
        a = coin(40)
        fp, checks = self.wired({a: {"why": ["freeze authority is set"], "t": 0}}, [])
        self.trade(fp, 0, a, 1, 2.5)                                 # C1-01, 2.5 SOL: STRONG-eligible
        self.assertTrue(self.line(0).startswith("🟡 C1-01 BUY "))
        self.assertEqual(self.helius, [])
        self.assertEqual(checks, {a: {"why": ["freeze authority is set"], "t": 0}})   # read, never written

    def test_cached_clear_is_red(self):
        a = coin(41)
        fp, checks = self.wired({a: {"why": [], "t": 0}}, [])
        self.trade(fp, 0, a, 1, 2.5)
        self.assertTrue(self.line(0).startswith("🔴 STRONG · C1-01 BUY "))
        self.assertEqual(self.helius, [])

    def test_no_cache_and_a_recent_follower_429_is_yellow_with_no_helius_call(self):
        a = coin(42)
        fp, checks = self.wired({}, [self.clk() - 10])               # 429 10 s ago (BUSY_S is 60)
        self.trade(fp, 0, a, 1, 2.5)
        self.assertTrue(self.line(0).startswith("🟡 C1-01 BUY "))
        self.assertEqual(self.helius, [])
        self.assertEqual(checks, {})


class StrongOnly(Digest):
    """TG_STRONG_ONLY: Telegram gets only final-🔴 buys and [COPY NOW], and the sells of buys it sent."""
    strong_only = True
    now_no_seller = True
    make, trade, scenario, line = TelegramTiers.make, TelegramTiers.trade, TelegramTiers.scenario, TelegramTiers.line

    def run3(self, **kw):
        """3 C1 wallets first-buy one coin (1.2 SOL each, 1 min apart); wallet 0 sells at the end; consensus at 3."""
        fp = self.make(3, **kw)
        fp.consensus = FP.Consensus(3, last=fp.consensus.last)
        a = coin(70)
        for i in range(3):
            self.trade(fp, i, a, i + 1, 1.2)
            self.clk.t += 60
        for i in range(3):
            self.trade(fp, i, a, i + 9, 1.0, buy=False)
        return fp

    def test_only_strong_goes_and_the_sells_of_what_was_sent(self):
        fp = self.run3()
        starts = [m.split("\n")[0] for m in self.got]
        self.assertEqual([x.split(" · ")[0] for x in starts[:2]], ["🔴 STRONG", "🔴 STRONG"])   # 3rd buy (3 wallets) and the [COPY NOW]
        self.assertTrue("BUY" in starts[0] and "[COPY NOW]" in starts[1])
        self.assertEqual(len(self.got), 3)                           # + the sell of C1-03, the only sent buy; C1-01 and C1-02 sells stay out
        self.assertTrue(self.got[2].split("\n")[0].startswith("🟢 C1-03 SELL") or "C1-03 SELL" in self.got[2].split("\n")[0])

    def test_non_strong_buys_and_their_sells_stay_out(self):
        self.run3(liq=4900.0)                                        # liquidity under STRONG_MIN_LIQ: every call is 🟡
        self.assertEqual(self.got, [])

    def test_rug_downgraded_strong_is_not_sent(self):
        self.scenario(True, 3)                                       # 3 of 4 / 5 callers sold: buys 4, 5 and the [COPY NOW] are ⚠️
        self.assertFalse(any("already sold" in m or m.startswith("🟡") for m in self.got))
        self.assertTrue(self.got)

    def test_off_sends_everything_again(self):
        self.strong_only = False
        _, _, off, _ = self.scenario(True, 3)
        self.strong_only = True
        _, _, on, _ = self.scenario(True, 3)
        self.assertLess(len(on), len(off))
        self.assertTrue(set(on) <= set(off) or all(m in off for m in on))

    def test_files_pushes_and_tiers_identical_either_way(self):
        self.strong_only = False
        off = self.scenario(True, 3)
        self.strong_only = True
        on = self.scenario(True, 3)
        self.assertEqual(on[0], off[0])                              # calls, now-pushes, digests byte for byte
        self.assertEqual(on[1], off[1])                              # ntfy
        self.assertEqual(on[3], off[3])                              # calls.jsonl keeps the tier

    def test_a_restart_remembers_which_buys_were_strong(self):
        fp = self.run3()
        again = self.make(3)                                         # same folder
        self.assertEqual(again.tg_sent, {("C1-03", coin(70))})

    def now_run(self, n_sold, **kw):
        """5 wallets first-buy one coin (1.2 SOL, 20 s apart); n_sold of the first two sell before the 4th buy. Returns (files, ntfy, Telegram)."""
        self.dir = Path(tempfile.mkdtemp(prefix="nowsell-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clk.t = 1796058600.0
        fp = self.make(5)
        fp.consensus = FP.Consensus(5, last=fp.consensus.last)
        a = coin(80)
        for i in range(2):
            self.trade(fp, i, a, i + 1, 1.2)
            self.clk.t += 20
        for i in range(n_sold):
            self.trade(fp, i, a, i + 4, 1.2, buy=False)
            self.clk.t += 20
        for j, i in enumerate((2, 3, 4)):
            self.trade(fp, i, a, j + 8, 1.2)
            self.clk.t += 20
        files = {p.name: p.read_bytes() for p in sorted(self.dir.glob("*.jsonl"))}
        return files, list(self.pushes), list(self.got)

    def test_one_seller_blocks_the_copy_now_only(self):
        files, pushes, got = self.now_run(1)
        self.assertEqual(len(FP.read_rows(self.dir / FP.NOWS)), 1)   # it fired (ntfy)
        self.assertFalse(any("[COPY NOW]" in m for m in got))
        self.assertTrue(any(" BUY " in m for m in got))              # the STRONG buys still go

    def test_no_seller_sends_the_strong_copy_now(self):
        _, _, got = self.now_run(0)
        self.assertEqual(len([m for m in got if "[COPY NOW]" in m]), 1)

    def test_single_wallet_strong_buy_unaffected(self):
        fp = self.make(1)
        a = coin(81)
        self.trade(fp, 0, a, 1, 2.5)                                 # STRONG_TOP wallet, 2.5 SOL
        self.assertTrue(self.got[0].startswith("🔴 STRONG · C1-01 BUY"))

    def test_off_and_files_identical(self):
        on = self.now_run(1)
        self.now_no_seller = False
        off = self.now_run(1)
        self.assertEqual(on[0], off[0])
        self.assertEqual(on[1], off[1])
        self.assertTrue(any("[COPY NOW]" in m for m in off[2]))
        self.assertFalse(any("[COPY NOW]" in m for m in on[2]))

    def test_a_restart_remembers_the_seller(self):
        self.now_run(1)
        fp = self.make(5)
        self.assertIn("C1-01", fp.sold_tags[coin(80)])

