"""S1 Chainstack candidate scan (docs/MEME.md section 26): unit counting by the docs' rules, the day / phase / coin caps, the
retry and provider-stop rules, URL masking, paging, one-day coin selection, SHA-256 order, the early-buyer rules on a synthetic chain,
resume without duplicates, the lock, and the files written. Synthetic data in temp folders; the network is blocked."""
import hashlib
import json
import shutil
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from research.copy import common as C
from research.scan import scan as S

DAY = "2026-12-01"
A, B = S.day_bounds(DAY)
SOL = 1e9
FAST = C.Pacer(10 ** 9, 1.0)            # tests do not wait for the 4-a-second pace


def mint(i):
    return ("M%d" % i).ljust(43, "1")


def wal(i):
    return ("W%d" % i).ljust(43, "2")


def swap_tx(sig, ts, signer, m, tok, lam, slot=500_000):
    pre, post = [], []
    if tok[0]:
        pre.append({"accountIndex": 1, "mint": m, "owner": signer, "uiTokenAmount": {"amount": str(int(tok[0] * 1e6)), "decimals": 6}})
    if tok[1]:
        post.append({"accountIndex": 1, "mint": m, "owner": signer, "uiTokenAmount": {"amount": str(int(tok[1] * 1e6)), "decimals": 6}})
    return {"slot": slot, "blockTime": ts,
            "meta": {"err": None, "preBalances": [int(lam[0]), 0], "postBalances": [int(lam[1]), 0], "preTokenBalances": pre,
                     "postTokenBalances": post, "innerInstructions": []},
            "transaction": {"signatures": [sig], "message": {"accountKeys": [{"pubkey": signer, "signer": True},
                                                                              {"pubkey": "TokAcct", "signer": False}],
                                                             "instructions": []}}}


class Chain:
    """A synthetic node: signatures per address (newest first) and transactions per signature."""

    def __init__(self):
        self.sigs, self.txs, self.calls, self.first = {}, {}, [], 400_000
        self.fail = None

    def add(self, addr, sig, ts, tx=None, err=None, slot=500_000):
        self.sigs.setdefault(addr, []).append({"signature": sig, "blockTime": ts, "err": err, "slot": slot})
        self.sigs[addr].sort(key=lambda s: (-s["blockTime"], s["signature"]))
        if tx is not None:
            self.txs[sig] = tx

    def post(self, url, body):
        m, p = body["method"], body["params"]
        self.calls.append(m)
        if self.fail:
            raise RuntimeError(self.fail)
        if m == "getFirstAvailableBlock":
            return {"result": self.first}
        if m == "getSignaturesForAddress":
            lst = list(self.sigs.get(p[0], []))
            cfg = p[1]
            names = [s["signature"] for s in lst]
            if cfg.get("until") in names:
                lst = lst[:names.index(cfg["until"])]
                names = names[:len(lst)]
            if cfg.get("before") in names:
                lst = lst[names.index(cfg["before"]) + 1:]
            return {"result": lst[:cfg.get("limit", 1000)]}
        if m == "getTransaction":
            return {"result": self.txs.get(p[0])}
        return {"error": {"code": -32601, "message": "no"}}


class Temp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="scantest-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        p = mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("network in a test"))
        p.start()
        self.addCleanup(p.stop)

    def client(self, chain, meter=None, **kw):
        m = meter or S.Meter()
        return S.Chainstack("https://node.example/TOKENTOKEN12345", m, post=chain.post, sleep=lambda s: None, pace=kw.pop("pace", FAST), **kw), m


class Units(Temp):
    def test_signatures_cost_2_and_getfirstavailable_2(self):
        ch = Chain()
        cs, m = self.client(ch)
        cs.first_available()
        cs.sigs("X")
        self.assertEqual(m.used, 4)
        self.assertEqual(m.units["getSignaturesForAddress"], 2)

    def test_transaction_1_ru_recent_2_ru_old_and_2_when_boundary_unknown(self):
        ch = Chain()
        ch.txs["recent"] = swap_tx("recent", 1, "W", "M", (0, 1), (1, 0), slot=500_000)
        ch.txs["old"] = swap_tx("old", 1, "W", "M", (0, 1), (1, 0), slot=100)
        cs, m = self.client(ch)
        cs.tx("recent")
        self.assertEqual((m.used, m.tx_ru2), (2, 1))          # boundary unknown: 2 RU
        cs.first_available()                                  # +2; boundary = 405,000
        cs.tx("recent")
        cs.tx("old")
        self.assertEqual(m.tx_ru1, 1)
        self.assertEqual(m.tx_ru2, 2)
        self.assertEqual(m.used, 2 + 2 + 1 + 2)

    def test_day_cap_stops_before_the_call_is_sent(self):
        ch = Chain()
        cs, m = self.client(ch, S.Meter(day_cap=5))
        cs.sigs("X")
        cs.sigs("X")
        with self.assertRaises(S.DayCap):
            cs.sigs("X")
        self.assertEqual(len(ch.calls), 2)
        self.assertEqual(m.used, 4)

    def test_phase2_cap_and_coin_cap(self):
        ch = Chain()
        m = S.Meter(phase2_cap=4, coin_cap=100)
        cs, _ = self.client(ch, m)
        m.phase = "phase1"
        cs.sigs("X")
        cs.sigs("X")
        cs.sigs("X")                                         # phase 1 units do not count against phase 2
        m.phase = "phase2"
        cs.sigs("X")
        cs.sigs("X")
        with self.assertRaises(S.PhaseCap):
            cs.sigs("X")
        m2 = S.Meter(coin_cap=4)
        cs2, _ = self.client(ch, m2)
        m2.coin_used = 0
        cs2.sigs("X")
        cs2.sigs("X")
        with self.assertRaises(S.CoinCap):
            cs2.sigs("X")

    def test_every_attempt_is_counted_and_three_failed_calls_stop_the_day(self):
        ch = Chain()
        ch.fail = "HTTP 429"
        cs, m = self.client(ch)
        with self.assertRaises(S.ProviderFail):
            cs.sigs("X")
        self.assertEqual(len(ch.calls), 5)                    # first try + waits of 1, 2, 4, 8 s
        self.assertEqual(m.used, 10)
        with self.assertRaises(S.ProviderFail):
            cs.sigs("X")
        with self.assertRaises(S.ProviderStop):
            cs.sigs("X")

    def test_a_success_resets_the_failure_streak(self):
        ch = Chain()
        cs, _ = self.client(ch)
        ch.fail = "HTTP 500"
        for _ in range(2):
            with self.assertRaises(S.ProviderFail):
                cs.sigs("X")
        ch.fail = None
        cs.sigs("X")
        ch.fail = "HTTP 500"
        with self.assertRaises(S.ProviderFail):
            cs.sigs("X")

    def test_rate_is_4_a_second(self):
        cs, _ = self.client(Chain(), pace=None)
        self.assertEqual((cs.pace.per, cs.pace.window), (4, 1.0))

    def test_missing_transaction_is_counted_not_raised(self):
        ch = Chain()
        ch.post = lambda url, body: {"error": {"code": -32009, "message": "Slot was skipped, or missing in long-term storage"}}
        cs, _ = self.client(ch)
        self.assertIsNone(cs.tx("sig"))
        self.assertEqual(sum(cs.rpc_errors.values()), 1)


class Secrets(Temp):
    def test_url_never_reaches_an_error_or_a_log_line(self):
        f = self.dir / "chainstack.url"
        f.write_text("https://solana-mainnet.core.chainstack.com/abcdef0123456789abcdef0123456789\n", encoding="utf-8")
        url = S.load_url(f)
        for text in ("failed " + url, "host solana-mainnet.core.chainstack.com", "token abcdef0123456789abcdef0123456789"):
            masked = C.mask(text)
            self.assertNotIn("abcdef0123456789", masked)
            self.assertNotIn("chainstack.com", masked)
        def boom(u, body):
            raise RuntimeError("HTTP 500")
        cs = S.Chainstack(url, S.Meter(), post=boom, sleep=lambda s: None, pace=FAST)
        with self.assertRaises(S.ProviderFail) as cm:
            cs.sigs("X")
        self.assertNotIn("abcdef0123456789", str(cm.exception))

    def test_default_post_error_has_no_url(self):
        with self.assertRaises(RuntimeError) as cm:
            S._post("https://solana-mainnet.core.chainstack.com/abcdef0123456789", {})
        self.assertNotIn("chainstack", str(cm.exception))

    def test_no_helius_in_the_scan(self):
        src = (Path(S.__file__)).read_text(encoding="utf-8")
        self.assertNotIn("research_helius", src)
        self.assertNotIn("helius.key", src)
        self.assertNotIn("Helius(", src)


class Paging(Temp):
    def test_pages_back_to_the_stop_time(self):
        ch = Chain()
        for i in range(2500):
            ch.add("X", "s%04d" % i, 10_000 + i)
        cs, m = self.client(ch)
        sg, reached = S.sigs_back(cs, "X", 10_000 + 1800)
        self.assertTrue(reached)
        self.assertEqual(len(sg), 700)
        self.assertEqual(m.calls["getSignaturesForAddress"], 1)         # the newest 1,000 already reach below the stop time
        sg, reached = S.sigs_back(cs, "X", 0, to_end=True)
        self.assertEqual(len(sg), 2500)

    def test_page_cap_means_not_reached(self):
        ch = Chain()
        for i in range(2500):
            ch.add("X", "s%04d" % i, 10_000 + i)
        cs, _ = self.client(ch)
        sg, reached = S.sigs_back(cs, "X", 0, to_end=True, max_pages=2)
        self.assertFalse(reached)


class Selection(Temp):
    def test_only_coins_whose_window_ended_that_day(self):
        first = {}
        for k, ts in (("in", A - 86400 + 5), ("also", B - 86400 - 5), ("early", A - 86400 - 5), ("late", B - 86400 + 5)):
            first["solana:" + k] = {"ts": ts, "pool": "P", "px": 1.0}
        first["solana:nopool"] = {"ts": A - 86400 + 5, "pool": None, "px": 1.0}
        got = S.day_coins(first, DAY)
        self.assertEqual(sorted(got), ["solana:also", "solana:in"])

    def test_sha_order_is_by_hash_of_the_address_only(self):
        xs = ["a", "b", "c", "d"]
        want = sorted(xs, key=lambda x: hashlib.sha256(x.encode()).hexdigest())
        self.assertEqual(S.sha_order(xs), want)
        self.assertEqual(S.sha_order(list(reversed(xs))), want)


def fake_fx(bars_by_pool, creators):
    class FX:
        def candles(self, pool, ts0):
            b = bars_by_pool.get(pool)
            return {"error": "x"} if b is None else {"bars": b}

        def creator(self, m):
            return creators.get(m)
    return FX()


class World:
    """Six runners (M0..M5) and two flat coins on DAY. Wallet 1 buys early in 5 runners and sells one at a profit; wallet 2 the same
    at a loss; wallet 3 in 4 runners; 100 whales buy big in M0 (so exclusion 5 leaves wallets 1 to 3 in the pool)."""

    def __init__(self):
        self.ch = Chain()
        self.desk = []
        self.bars, self.creators = {}, {}
        self.d0 = A - 20 * 86400
        self.desk.append({"ts": self.d0, "chain": "base", "key": "base:0xold"})
        for i in range(8):
            ts0 = A - 86400 + 3600 * (i + 1)
            m, p = mint(i), "P%d" % i
            self.desk.append({"ts": ts0, "chain": "solana", "key": "solana:" + m, "pool": p, "px": 1.0, "features": {"age_h": 0}})
            self.desk.append({"ts": ts0 + 600, "chain": "solana", "key": "solana:" + m, "pool": p, "px": 9.0})   # later line: ignored
            run = i < 6
            self.bars[p] = [[ts0 + 300, 1, 1, 1, 1.3 if run else 1.0, 0], [ts0 + 900, 1, 1, 1, 2.5 if run else 1.1, 0]]
            self.creators[m] = wal(900 + i)
            self.ch.add(m, "create%d" % i, ts0 - 3600, swap_tx("create%d" % i, ts0 - 3600, "Dev%d" % i, m, (0, 1), (SOL, SOL - 1e8)))
            if run:
                for w, win in ((1, 1), (2, 1), (3, 1 if i < 4 else 0)):
                    if win:
                        self.buy(m, w, "b%d_%d" % (i, w), ts0 + 60 + w, 1.0)
                self.buy(m, 901, "late%d" % i, ts0 + 9000, 1.0)          # outside both windows
        for j in range(100):
            self.buy(mint(0), 1000 + j, "whale%d" % j, A - 86400 + 3600 + 100 + j, 50.0)
        # histories: wallet 1 sells M0 at a profit, wallet 2 at a loss
        self.sell(1, mint(0), "sell1", A + 100, 1.5)
        self.sell(2, mint(0), "sell2", A + 100, 0.5)

    def buy(self, m, w, sig, ts, sol):
        tx = swap_tx(sig, ts, wal(w), m, (0, 100), ((sol + 10) * SOL, 10 * SOL))
        self.ch.add(m, sig, ts, tx)
        self.ch.add(wal(w), sig, ts, tx)

    def sell(self, w, m, sig, ts, sol):
        tx = swap_tx(sig, ts, wal(w), m, (100, 0), (10 * SOL, (10 + sol) * SOL))
        self.ch.add(wal(w), sig, ts, tx)

    def raw(self):
        return "\n".join(json.dumps(d) for d in self.desk).encode()


class Run(Temp):
    def go(self, meter=None, world=None, ledger=None):
        w = world or World()
        led = ledger or S.Ledger(self.dir / "scan.db")
        self.addCleanup(led.c.close)
        m = meter or S.Meter()
        cs = S.Chainstack("https://node.example/TOKEN123456", m, post=w.ch.post, sleep=lambda s: None, pace=FAST)
        fx = fake_fx(w.bars, w.creators)
        s, rows = S.run_day(DAY, led, cs, fx, m, w.raw(), log=lambda x: None, now=A + 86400 + 6 * 3600)
        return w, led, m, s, rows

    def test_one_day_end_to_end(self):
        w, led, m, s, rows = self.go()
        self.assertEqual((s["coins"], s["runners"], s["done"]), (8, 6, 6))
        self.assertEqual([r["address"] for r in rows], [wal(1)])           # wallet 2 loses, wallet 3 has 4 runners
        r = rows[0]
        self.assertEqual((r["runners"], r["early_buys"]), (6, 6))
        self.assertAlmostEqual(r["realized_sol"], 0.5, places=6)
        self.assertEqual(r["first_day"], DAY)
        self.assertEqual(s["excluded"].get("not_profitable"), 1)
        self.assertEqual(s["wallets_5_runners"], 2)
        self.assertEqual(s["excluded_top_volume"], 100)
        self.assertEqual(s["runner_spread"], {"1": 100, "4": 1, "6": 2})
        self.assertEqual(s["meter"]["units_total"], m.used)
        self.assertGreater(m.by_phase["phase2"], 0)
        self.assertGreater(m.by_phase["phase3"], 0)
        self.assertEqual(m.by_phase["phase1"], 0)
        self.assertEqual(s["meter"]["getTransaction_at_1_RU"] + s["meter"]["getTransaction_at_2_RU"], m.calls["getTransaction"])
        early = led.early_table()
        self.assertNotIn(wal(901), early)                                  # bought outside both windows

    def test_dev_wallets_are_not_early_buyers(self):
        w = World()
        w.buy(mint(0), 900, "devbuy", A - 86400 + 3600 + 30, 2.0)         # the RugCheck creator of M0 is wal(900)
        w.buy(mint(1), 55, "feebuy", A - 86400 + 7200 + 30, 2.0)
        w.ch.sigs[mint(1)] = [x for x in w.ch.sigs[mint(1)] if x["signature"] != "create1"]
        w.ch.add(mint(1), "create1", A - 86400 + 7200 - 3600, swap_tx("create1", A - 86400 + 3600, wal(55), mint(1), (0, 1), (SOL, SOL)))
        _, led, _, _, _ = self.go(world=w)
        early = led.early_table()
        self.assertNotIn(wal(900), early)
        self.assertNotIn(wal(55), early)                                  # fee payer of the mint's earliest transaction

    def test_day_cap_skips_the_rest_and_still_writes_files(self):
        w, led, m, s, rows = self.go(meter=S.Meter(day_cap=60))
        self.assertEqual(s["stopped"], "DayCap")
        self.assertGreater(s["skipped_cap"], 0)
        self.assertLessEqual(m.used, 60)
        S.write_outputs(self.dir, DAY, s, rows)
        self.assertTrue((self.dir / ("candidates-%s.jsonl" % DAY)).exists())
        self.assertTrue((self.dir / ("summary-%s.json" % DAY)).exists())
        # nothing partial: every coin with early rows is "done"
        done = {r[0].split(":", 1)[1] for r in led.c.execute("SELECT key FROM coins WHERE status='done'")}
        have = {r[0] for r in led.c.execute("SELECT DISTINCT mint FROM early")}
        self.assertLessEqual(have, done)

    def test_phase2_cap_moves_on_to_phase3(self):
        w, led, m, s, rows = self.go(meter=S.Meter(phase2_cap=60))
        self.assertTrue(s.get("phase2_capped"))
        self.assertGreater(s["skipped_cap"], 0)
        self.assertLessEqual(m.by_phase["phase2"], 60)

    def test_coin_cap_drops_one_coin(self):
        w, led, m, s, rows = self.go(meter=S.Meter(coin_cap=10))
        self.assertGreater(s["dropped_coin_cap"], 0)
        self.assertEqual(s["done"] + s["dropped_coin_cap"] + s["dropped_history"] + s["dropped_fail"] + s["skipped_cap"], 6)

    def test_provider_stop_ends_the_run(self):
        w = World()
        w.ch.fail = "HTTP 503"
        w, led, m, s, rows = self.go(world=w)
        self.assertTrue(s["provider_stop"])
        self.assertEqual(rows, [])

    def test_rerun_same_day_changes_nothing_and_costs_little(self):
        w, led, m, s, rows = self.go()
        n1 = led.c.execute("SELECT COUNT(*), SUM(buys) FROM early").fetchone()
        used1 = m.used
        w2, led2, m2, s2, rows2 = self.go(world=w, ledger=led)
        self.assertEqual(led.c.execute("SELECT COUNT(*), SUM(buys) FROM early").fetchone(), n1)
        self.assertEqual([r["address"] for r in rows2], [r["address"] for r in rows])
        self.assertLess(m2.used, used1 // 10 + 5)

    def test_history_is_extended_not_reread(self):
        w, led, m, s, rows = self.go()
        h = led.hist(wal(1))
        self.assertEqual(h["day"], DAY)
        w.sell(1, mint(1), "later", A + 5000, 0.1)       # a new transaction by wallet 1 after the first scan
        led.c.execute("UPDATE hist SET day='2026-11-30' WHERE address=?", (wal(1),))
        led.c.commit()
        w.ch.calls.clear()
        cs = S.Chainstack("https://node.example/TOKEN123456", S.Meter(), post=w.ch.post, sleep=lambda s: None, pace=FAST)
        h2 = S.update_history(cs, led, wal(1), led.meta("d0"), DAY)
        self.assertEqual(h2["n_sigs"], h["n_sigs"] + 1)
        self.assertEqual(w.ch.calls.count("getTransaction"), 1)

    def test_exchange_and_too_active_wallets_are_not_scored(self):
        w = World()
        for i in range(S.D.HIST_CAP + 1):
            w.ch.add(wal(1), "x%05d" % i, A + 10 + i, swap_tx("x%05d" % i, A + 10 + i, wal(1), mint(7), (0, 1), (SOL, SOL - 1)))
        w, led, m, s, rows = self.go(world=w)
        self.assertEqual(led.hist(wal(1))["status"], "too_active")
        self.assertEqual(rows, [])
        self.assertLess(w.ch.calls.count("getTransaction"), 300)       # its 3,001 transactions were never fetched


class Misc(Temp):
    def test_second_lock_exits(self):
        a = S.Lock(self.dir / "scan.lock")
        with self.assertRaises(SystemExit):
            S.Lock(self.dir / "scan.lock")
        a.release()
        S.Lock(self.dir / "scan.lock").release()

    def test_geckoterminal_under_10_a_minute(self):
        fx = S.SFetch(self.dir / "cache", http=lambda u: {}, sleep=lambda s: None)
        self.assertEqual((fx.gt.per, fx.gt.window), (S.GT_PER_MIN, 60.0))
        self.assertLess(S.GT_PER_MIN, 10)

    def test_yesterday_and_unfinished_day(self):
        self.assertEqual(S.yesterday(A + 6 * 3600), "2026-11-30")

    def test_budget_numbers_are_the_registered_ones(self):
        self.assertEqual((S.DAILY_CAP, S.PHASE2_CAP, S.COIN_CAP, S.RPS, S.WIN_TX_CAP), (60000, 45000, 6000, 4, 2000))

    def test_register_script_time_is_outside_the_trading_window(self):
        txt = (Path(S.__file__).parent / "register_scan.ps1").read_text(encoding="utf-8")
        self.assertIn("06:15", txt)
        self.assertIn("S4U", txt)
        self.assertNotIn("Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null\nStart-ScheduledTask", txt)


if __name__ == "__main__":
    unittest.main()
