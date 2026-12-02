"""Telegram text: no disclaimer line, the market cap from the same DexScreener read as price/liq, and the time the message
was built (New York time with UTC). ntfy pushes, digests and every file stay byte for byte the same. No network."""
import datetime
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from research.copy import common as C
from research.copy import fastpath as FP
from research.copy import follow as F
from tests.test_copy_fastpath import Digest, PaperUnchanged, coin
from tests import test_copy_instant as TI


def utc(*a):
    return datetime.datetime(*a, tzinfo=datetime.timezone.utc).timestamp()


class Pieces(unittest.TestCase):
    def test_mcap_text(self):
        self.assertEqual(FP._mcap(None), "mcap ?")
        self.assertEqual(FP._mcap(0), "mcap ?")
        self.assertEqual(FP._mcap(123456.0), "mcap $123k")
        self.assertEqual(FP._mcap(999400.0), "mcap $999k")
        self.assertEqual(FP._mcap(999600.0), "mcap $1.0M")
        self.assertEqual(FP._mcap(1260000.0), "mcap $1.3M")

    def test_built_time_new_york_with_utc(self):
        self.assertEqual(FP._built(utc(2026, 12, 2, 4, 31, 7)), "🕒 23:31:07 ET (04:31:07Z)")     # EST, the day before in NY

    def test_built_time_across_both_dst_changes(self):
        self.assertEqual(FP._built(utc(2026, 3, 8, 6, 59, 59)), "🕒 01:59:59 ET (06:59:59Z)")     # EST (UTC-5)
        self.assertEqual(FP._built(utc(2026, 3, 8, 7, 0, 0)), "🕒 03:00:00 ET (07:00:00Z)")       # EDT (UTC-4): 2 am skipped
        self.assertEqual(FP._built(utc(2026, 11, 1, 5, 59, 59)), "🕒 01:59:59 ET (05:59:59Z)")    # EDT
        self.assertEqual(FP._built(utc(2026, 11, 1, 6, 0, 0)), "🕒 01:00:00 ET (06:00:00Z)")      # EST: 1 am again

    def test_tg_text_ends_with_the_time_not_the_disclaimer(self):
        t = utc(2026, 12, 2, 4, 31, 7)
        for kw in ({"side": "buy"}, {"side": "sell", "since": 12.0}, {"side": "buy", "now": True, "n_wallets": 3}):
            side = kw.pop("side")
            msg = FP.tg_text("normal", "C1-01", side, "SYM", "MINT", 1.0, 0.001, liq=25000.0, mcap=123456.0, t=t, **kw)
            self.assertNotIn(C.ALERT_DISCLAIMER, msg)
            self.assertEqual(msg.split("\n")[-1], "🕒 23:31:07 ET (04:31:07Z)")
            self.assertIn(" · mcap $123k", msg.split("\n")[0])

    def test_mcap_missing_shows_a_question_mark(self):
        msg = FP.tg_text("normal", "C1-01", "buy", "SYM", "MINT", 1.0, 0.001, liq=25000.0, t=0)
        self.assertTrue(msg.split("\n")[0].endswith(" · liq $25k · mcap ?"))


class DexMcap(unittest.TestCase):
    def test_market_cap_else_fdv_else_none_and_nothing_else_changes(self):
        F._SOL.update(t=-1e18, v=None)
        pair = lambda m, **kw: dict({"baseToken": {"address": m, "symbol": "X"}, "quoteToken": {"address": C.SOL_MINT},
                                     "priceUsd": "0.5", "priceNative": "0.0025", "liquidity": {"usd": 1000}, "pairAddress": "p"}, **kw)
        a, b, c = coin(1), coin(2), coin(3)
        rows = [pair(a, marketCap=120000, fdv=150000, dexId="pumpswap"), pair(b, fdv=150000), pair(c)]
        got = F.dex_prices([a, b, c], http=lambda url: rows, clock=lambda: 5.0)
        self.assertEqual([got[m]["mcap"] for m in (a, b, c)], [120000, 150000, None])
        self.assertEqual([got[m]["dex"] for m in (a, b, c)], ["pumpswap", None, None])
        self.assertEqual({k: v for k, v in got[a].items() if k not in ("mcap", "dex")},
                         {"px": 0.5, "liq": 1000, "native": 0.0025, "pool": "p", "symbol": "X", "t": 5.0})


class PumpLink(unittest.TestCase):
    """https://pump.fun/coin/<mint> on its own line under the DexScreener link, only for pump.fun coins."""

    def msgs(self, mint, dex):
        return [FP.tg_text("normal", "C1-01", "buy", "S", mint, 1.0, 0.001, liq=1.0, dex=dex, t=0),
                FP.tg_text(None, "C1-01", "sell", "S", mint, 1.0, 0.001, since=5.0, dex=dex, t=0),
                FP.tg_text("normal", None, "buy", "S", mint, 0, 0.001, liq=1.0, n_wallets=3, now=True, dex=dex, t=0)]

    def test_pump_coins_get_the_line(self):
        for mint, dex in (("AbCdpump", None), ("AbCdpump", "raydium"), ("AbCd", "pumpfun"), ("AbCd", "pumpswap")):
            for m in self.msgs(mint, dex):
                lines = m.split("\n")
                i = lines.index("https://dexscreener.com/solana/" + mint)
                self.assertEqual(lines[i + 1], "https://pump.fun/coin/" + mint, (mint, dex))

    def test_other_coins_do_not(self):
        for dex in (None, "raydium", "meteora"):
            for m in self.msgs("AbCdPumpX", dex):
                self.assertNotIn("pump.fun", m)


class NoTimeZoneData(unittest.TestCase):
    """tzdata missing: importing still works, and the time shows in UTC only."""

    def test_import_and_message_without_tzdata(self):
        import subprocess
        import sys
        code = ("import zoneinfo\n"
                "def boom(*a, **k):\n"
                "    raise zoneinfo.ZoneInfoNotFoundError('No time zone found with key America/New_York')\n"
                "zoneinfo.ZoneInfo = boom\n"
                "from research.copy import fastpath as FP\n"
                "assert FP.NEW_YORK is None\n"
                "print(FP.tg_text('normal', 'C1-01', 'buy', 'S', 'M', 1.0, 0.001, liq=1.0, t=1796185867.0).split(chr(10))[-1])\n")
        root = Path(__file__).resolve().parents[1]
        out = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=root, capture_output=True, text=True,
                             encoding="utf-8", timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "🕒 04:31:07Z")

    def test_built_falls_back_when_the_zone_fails(self):
        class Broken(datetime.tzinfo):
            def utcoffset(self, dt):
                raise ValueError("bad zone data")
        t = utc(2026, 12, 2, 4, 31, 7)
        with mock.patch.object(FP, "NEW_YORK", Broken()):
            self.assertEqual(FP._built(t), "🕒 04:31:07Z")
        with mock.patch.object(FP, "NEW_YORK", None):
            self.assertEqual(FP._built(t), "🕒 04:31:07Z")

    def test_logged_once(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        logs = []
        with mock.patch.object(FP, "NEW_YORK", None), mock.patch.object(FP, "_TZ_LOGGED", [False]):
            for _ in range(2):
                FP.FastPath(d, {}, lambda m, p: None, lambda t, m: "sent", lambda ms: {}, lambda refresh=False: 200.0,
                            lambda m: None, lambda s: True, logs.append)
        self.assertEqual([x for x in logs if "America/New_York" in x],
                         ["telegram: time zone America/New_York unavailable; Telegram times show UTC only"])


class TelegramLive(Digest):
    """The same calls through FastPath: buy, sell and [COPY NOW] carry mcap and the build time; ntfy and files do not change."""

    def make(self, n_wallets, liq=25000.0, cant=None, rug=None, mcap=None, dex=None):
        fp = TI.TelegramTiers.make(self, n_wallets, liq=liq, cant=cant, rug=rug)
        prices = fp.prices
        extra = dict({} if mcap is None else {"mcap": mcap}, **({} if dex is None else {"dex": dex}))
        fp.prices = lambda ms: {m: dict(v, **extra) for m, v in prices(ms).items()}
        return fp

    trade = TI.TelegramTiers.trade

    def pump_run(self, dex):
        fp = self.make(3, dex=dex)
        fp.consensus = FP.Consensus(3, last=fp.consensus.last)
        a = coin(43)
        for i in range(3):
            self.trade(fp, i, a, i + 1, 1.0)
            self.clk.t += 60
        self.trade(fp, 0, a, 9, 1.5, buy=False)
        self.assertEqual(len(self.got), 5)                           # 3 buys, the [COPY NOW], the sell
        return a

    def test_pump_line_from_the_reads_dex_id(self):
        a = self.pump_run("pumpswap")
        for m in self.got:
            lines = m.split("\n")
            self.assertEqual(lines[lines.index("https://dexscreener.com/solana/" + a) + 1], "https://pump.fun/coin/" + a)

    def test_no_pump_line_for_other_coins(self):
        self.pump_run("raydium")
        self.assertFalse(any("pump.fun" in m for m in self.got))

    def test_buy_sell_and_copy_now_lines(self):
        fp = self.make(3, mcap=250000.0)
        fp.consensus = FP.Consensus(3, last=fp.consensus.last)
        a = coin(40)
        for i in range(3):
            self.trade(fp, i, a, i + 1, 1.0)
            self.clk.t += 60
        self.trade(fp, 0, a, 9, 1.5, buy=False)
        firsts = [m.split("\n")[0] for m in self.got]
        self.assertEqual(len(self.got), 5)                           # 3 buys, the [COPY NOW], the sell
        self.assertTrue(all(x.endswith(" · mcap $250k") for x in firsts), firsts)
        self.assertTrue(any("[COPY NOW]" in x for x in firsts))
        self.assertTrue(firsts[-1].startswith("🟢 C1-01 SELL "))
        for m in self.got:
            self.assertNotIn(C.ALERT_DISCLAIMER, m)
            self.assertRegex(m.split("\n")[-1], r"^🕒 \d\d:\d\d:\d\d ET \(\d\d:\d\d:\d\dZ\)$")
        self.assertEqual(self.got[0].split("\n")[-1], FP._built(1796058600.0))   # built at the clock's time (12:10:00 ET)
        self.assertEqual(FP._built(1796058600.0), "🕒 12:10:00 ET (17:10:00Z)")

    def test_mcap_missing_from_the_read(self):
        fp = self.make(1)
        self.trade(fp, 0, coin(41), 1, 1.0)
        self.assertTrue(self.got[0].split("\n")[0].endswith(" · liq $25k · mcap ?"))

    def run_mcap(self, mcap):
        self.dir = Path(tempfile.mkdtemp(prefix="tgtext-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clk.t, self.pushes = 1796058600.0, []
        fp = self.make(3, mcap=mcap)
        fp.consensus = FP.Consensus(3, last=fp.consensus.last)
        a = coin(42)
        for i in range(3):
            self.trade(fp, i, a, i + 1, 1.2)
            self.clk.t += 30
        self.trade(fp, 1, a, 7, 1.2, buy=False)
        self.clk.t = 1796059205.0
        fp.digest()
        files = {p.name: p.read_bytes() for p in sorted(self.dir.glob("*.jsonl"))}
        return files, list(self.pushes), list(self.got)

    def test_only_telegram_text_changes(self):
        on, off = self.run_mcap(321000.0), self.run_mcap(None)
        self.assertEqual(set(on[0]), {"calls.jsonl", "now-pushes.jsonl", "digests.jsonl"})
        self.assertEqual(on[0], off[0])                              # calls, now-pushes, digests byte for byte
        self.assertEqual(on[1], off[1])                              # ntfy: the [COPY NOW] and the digest, same text
        self.assertEqual(len(on[1]), 2)
        for title, msg in on[1]:                                     # ntfy keeps the disclaimer, gets no mcap or time
            self.assertEqual(msg.split("\n")[-1], C.ALERT_DISCLAIMER)
            self.assertNotIn("mcap", msg)
            self.assertNotIn("🕒", msg)
        self.assertEqual([m.replace("mcap $321k", "mcap ?") for m in on[2]], off[2])
        self.assertNotIn(b"mcap", b"".join(on[0].values()))


class PaperUnchangedWithMcap(PaperUnchanged):
    """The paper engine's files are byte-identical whether the DexScreener read carries mcap or not."""

    def test_paper_files_identical_with_mcap_in_the_read(self):
        a, b = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        orig = F.Engine.__init__

        def init(self_, home, roles, prices, *args, **kw):
            orig(self_, home, roles, lambda ms: {m: dict(v, mcap=777000.0) for m, v in prices(ms).items()}, *args, **kw)
        try:
            plain = self.run_engine(a, True)
            with mock.patch.object(F.Engine, "__init__", init):
                withm = self.run_engine(b, True)
            self.assertEqual(set(plain), {"events.jsonl", "fills.jsonl", "closes.jsonl", "state.json"})
            self.assertEqual(plain, withm)
        finally:
            shutil.rmtree(a, ignore_errors=True)
            shutil.rmtree(b, ignore_errors=True)


del Digest, PaperUnchanged                                    # run their tests once, in their own modules


if __name__ == "__main__":
    unittest.main()
