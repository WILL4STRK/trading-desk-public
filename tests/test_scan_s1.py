"""S1 Alchemy candidate scan (docs/MEME.md section 26 as amended by 26.1): CU counting, the cu.json budget, the day / phase / coin caps, the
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
FAST = C.Pacer(10 ** 9, 1.0)            # tests do not wait for the pace
COST = {"getSignaturesForAddress": 2, "getTransaction": 1}      # test figures, not the dashboard's


def M(day_cap=10 ** 9, phase2_cap=10 ** 9, coin_cap=10 ** 9):
    return S.Meter(day_cap, phase2_cap, coin_cap)


def rpc(chain, meter=None, url="https://node.example/TOKEN123456", **kw):
    return S.Rpc(url, meter or M(), COST, post=chain.post, sleep=lambda s: None, pace=kw.pop("pace", FAST),
                 sig_pace=kw.pop("sig_pace", FAST), **kw)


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
        self.sigs, self.txs, self.calls, self.tx_sigs, self.pages = {}, {}, [], [], []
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
        if m == "getSignaturesForAddress":
            self.pages.append(p[0])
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
            self.tx_sigs.append(p[0])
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
        m = meter or M()
        return rpc(chain, m, url="https://node.example/TOKENTOKEN12345", **kw), m


class Units(Temp):
    def test_each_method_is_booked_at_its_own_cost(self):
        ch = Chain()
        ch.txs["t"] = swap_tx("t", 1, "W", "M", (0, 1), (1, 0))
        cs, m = self.client(ch)
        cs.sigs("X")
        cs.tx("t")
        cs.tx("t")
        self.assertEqual((m.units["getSignaturesForAddress"], m.units["getTransaction"], m.used), (2, 2, 4))
        self.assertEqual((m.calls["getSignaturesForAddress"], m.calls["getTransaction"]), (1, 2))
        self.assertNotIn("getFirstAvailableBlock", ch.calls)

    def test_day_cap_stops_before_the_call_is_sent(self):
        ch = Chain()
        cs, m = self.client(ch, M(day_cap=5))
        cs.sigs("X")
        cs.sigs("X")
        with self.assertRaises(S.DayCap):
            cs.sigs("X")
        self.assertEqual(len(ch.calls), 2)
        self.assertEqual(m.used, 4)

    def test_phase2_cap_and_coin_cap(self):
        ch = Chain()
        m = M(phase2_cap=4, coin_cap=100)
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
        m2 = M(coin_cap=4)
        cs2, _ = self.client(ch, m2)
        m2.coin_used = 0
        cs2.sigs("X")
        cs2.sigs("X")
        with self.assertRaises(S.CoinCap):
            cs2.sigs("X")

    def test_a_failed_call_is_retried_three_times_unbooked_and_three_failed_calls_stop_the_day(self):
        ch = Chain()
        ch.fail = "HTTP 429"
        waits = []
        cs, m = self.client(ch)
        cs.sleep = waits.append
        with self.assertRaises(S.ProviderFail):
            cs.sigs("X")
        self.assertEqual(len(ch.calls), 4)                    # first try + 3 retries
        self.assertEqual(waits, [5, 15, 45])                  # 26.1d.B: signature pages
        self.assertEqual(m.used, 0)                           # 26.1c.A: failed attempts are not charged, so not booked
        with self.assertRaises(S.ProviderFail):
            cs.sigs("X")
        with self.assertRaises(S.ProviderStop):
            cs.sigs("X")

    def test_retry_after_is_honoured_up_to_60_s_else_the_call_fails(self):
        ch, waits = Chain(), []
        left = {"n": 2}
        real = ch.post

        def post(url, body):
            if left["n"]:
                left["n"] -= 1
                raise S.CallFail("HTTP 429", "http", 429, {"Retry-After": "7", "X-Other": "no"})
            return real(url, body)
        ch.post = post
        cs, m = self.client(ch)
        cs.sleep = waits.append
        cs.sigs("X")
        self.assertEqual((waits, m.used), ([7, 7], 2))
        waits.clear()
        cs.post = lambda url, body: (_ for _ in ()).throw(S.CallFail("HTTP 429", "http", 429, {"retry-after": "61"}))
        with self.assertRaises(S.ProviderFail):
            cs.sigs("X")
        self.assertEqual(waits, [])                           # 61 s is not waited for: failed after that attempt
        cs.post = lambda url, body: (_ for _ in ()).throw(S.CallFail("HTTP 429", "http", 429, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}))
        cs.fails = 0
        with self.assertRaises(S.ProviderFail):
            cs.sigs("X")
        self.assertEqual(waits, [5, 15, 45])                  # an HTTP-date is ignored: the backoff applies

    def test_signature_retry_waits_are_5_15_45_for_every_failure_kind(self):
        for fail in (S.CallFail("HTTP 429", "http", 429), S.CallFail("HTTP 503", "http", 503), S.CallFail("URLError", "transport")):
            waits = []
            cs, _ = self.client(Chain())
            cs.post = lambda url, body, f=fail: (_ for _ in ()).throw(f)
            cs.sleep = waits.append
            with self.assertRaises(S.ProviderFail):
                cs.sigs("X")
            self.assertEqual(waits, [5, 15, 45], str(fail))

    def test_get_transaction_keeps_2_4_8(self):
        for fail in (S.CallFail("HTTP 429", "http", 429), S.CallFail("HTTP 500", "http", 500), S.CallFail("URLError", "transport")):
            waits = []
            cs, _ = self.client(Chain())
            cs.post = lambda url, body, f=fail: (_ for _ in ()).throw(f)
            cs.sleep = waits.append
            with self.assertRaises(S.ProviderFail):
                cs.rpc("getTransaction", ["s", {}])
            self.assertEqual(waits, [2, 4, 8], str(fail))

    def test_retry_after_rule_is_the_same_for_both_methods(self):
        for method, call in ((S.SIG, lambda cs: cs.sigs("X")), ("getTransaction", lambda cs: cs.rpc("getTransaction", ["s", {}]))):
            waits = []
            cs, _ = self.client(Chain())
            cs.post = lambda url, body: (_ for _ in ()).throw(S.CallFail("HTTP 429", "http", 429, {"Retry-After": "20"}))
            cs.sleep = waits.append
            with self.assertRaises(S.ProviderFail):
                call(cs)
            self.assertEqual(waits, [20, 20, 20], method)
            waits.clear()
            cs.post = lambda url, body: (_ for _ in ()).throw(S.CallFail("HTTP 429", "http", 429, {"Retry-After": "61"}))
            cs.fails = 0
            with self.assertRaises(S.ProviderFail):
                call(cs)
            self.assertEqual(waits, [], method)

    def test_both_pacers_wait_for_signature_pages_only_the_shared_one_for_transactions(self):
        ch = Chain()
        ch.txs["t"] = swap_tx("t", 1, "W", "M", (0, 1), (1, 0))
        seen = []

        class P:
            def __init__(self, name):
                self.name = name

            def wait(self):
                seen.append(self.name)
        cs, _ = self.client(ch, pace=P("shared"), sig_pace=P("sig"))
        cs.sigs("X")
        cs.tx("t")
        self.assertEqual(seen, ["sig", "shared", "shared"])
        seen.clear()
        ch.fail = "HTTP 429"
        with self.assertRaises(S.ProviderFail):
            cs.sigs("X")
        self.assertEqual(seen, ["sig", "shared"] * 4)                         # retries included

    def test_signature_pacer_spaces_attempts_3_s_apart_on_a_fake_clock(self):
        t = [0.0]
        slept = []

        def sleep(x):
            slept.append(round(x, 2))
            t[0] += x
        sig = C.Pacer(1, S.SIG_GAP, clock=lambda: t[0], sleep=sleep)
        shared = C.Pacer(1.5, 1.0, clock=lambda: t[0], sleep=sleep)
        cs, _ = self.client(Chain(), pace=shared, sig_pace=sig)
        cs.sleep = sleep
        stamps = []
        for _ in range(3):
            cs.sigs("X")
            stamps.append(t[0])
        self.assertTrue(all(b - a >= 3.0 for a, b in zip(stamps, stamps[1:])), stamps)

    def test_429_shares_per_method_and_phase_and_the_10_minute_burst_table(self):
        ch = Chain()
        ch.txs["t"] = swap_tx("t", 1, "W", "M", (0, 1), (1, 0))
        now = [1_764_756_000.0]                                 # 2025-12-03 10:00:00Z
        cs, m = self.client(ch, clock=lambda: now[0])
        seq = {"n": 0}
        real = ch.post

        def post(url, body):
            seq["n"] += 1
            if body["method"] == S.SIG and seq["n"] in (1, 4):
                raise S.CallFail("HTTP 429", "http", 429)
            return real(url, body)
        cs.post = post
        m.phase = "phase2"
        cs.sigs("X")                     # 429 then ok        window 10:00
        cs.tx("t")                       # ok
        now[0] += 601                    # 10:10:01
        cs.sigs("X")                     # 429 then ok        window 10:10
        m.phase = "phase3"
        cs.tx("t")
        r = cs.rate_report()
        self.assertEqual(r["by_method"][S.SIG], {"attempts": 4, "http_429": 2, "share": 0.5})
        self.assertEqual(r["by_method"]["getTransaction"], {"attempts": 2, "http_429": 0, "share": 0.0})
        self.assertEqual(r["by_phase"]["phase2"], {"attempts": 5, "http_429": 2, "share": 0.4})
        self.assertEqual(r["by_phase"]["phase3"], {"attempts": 1, "http_429": 0, "share": 0.0})
        self.assertEqual(r["first_try_by_10min"], [
            {"window_utc": "2025-12-03T10:00Z", "first_tries": 2, "first_try_429": 1, "share": 0.5},
            {"window_utc": "2025-12-03T10:10Z", "first_tries": 2, "first_try_429": 1, "share": 0.5}])

    def test_stop_by_time_sends_no_call_and_ends_the_day_cleanly(self):
        ch = Chain()
        cs, _ = self.client(ch, clock=lambda: 2_000.0, stop_by=1_000.0)
        with self.assertRaises(S.ClockStop):
            cs.sigs("X")
        self.assertEqual(ch.calls, [])
        self.assertTrue(issubclass(S.ClockStop, S.Stop))

    def test_http_errors_other_than_429_and_5xx_are_not_retried(self):
        ch = Chain()
        ch.fail = "HTTP 403"
        cs, _ = self.client(ch)
        with self.assertRaises(S.ProviderFail):
            cs.sigs("X")
        self.assertEqual(len(ch.calls), 1)

    def test_retries_go_through_the_same_pacer(self):
        ch = Chain()
        ch.fail = "HTTP 429"
        n = {"w": 0}

        class P:
            def wait(self):
                n["w"] += 1
        cs, _ = self.client(ch, pace=P())
        with self.assertRaises(S.ProviderFail):
            cs.sigs("X")
        self.assertEqual((n["w"], len(ch.calls)), (4, 4))     # every attempt, retries included, waits its turn

    def test_every_failed_attempt_is_logged_without_the_url_or_key(self):
        ch, f = Chain(), self.dir / "errors.jsonl"
        left = {"n": 3}
        real = ch.post

        def post(url, body):
            if left["n"]:
                left["n"] -= 1
                if left["n"] == 1:
                    raise S.CallFail("URLError", "transport")
                raise S.CallFail("HTTP 429", "http", 429, {"Retry-After": "3", "X-RateLimit-Remaining": "0", "Set-Cookie": "k=SECRETVALUE"})
            return real(url, body)
        ch.post = post
        cs, _ = self.client(ch, errors=f, clock=lambda: 1_700_000_000.123)
        cs.sleep = lambda s: None
        cs.m.phase = "phase2"
        cs.sigs("X")
        rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["attempt"], r["kind"], r["status"], r["method"], r["phase"]) for r in rows],
                         [(1, "http", 429, "getSignaturesForAddress", "phase2"), (2, "transport", None, "getSignaturesForAddress", "phase2"),
                          (3, "http", 429, "getSignaturesForAddress", "phase2")])
        self.assertEqual(rows[0]["ts"], "2023-11-14T22:13:20.123Z")
        self.assertEqual(rows[0]["headers"], {"Retry-After": "3", "X-RateLimit-Remaining": "0"})
        self.assertEqual(rows[0]["wait"], 3)
        txt = f.read_text(encoding="utf-8")
        for bad in ("TOKENTOKEN12345", "node.example", "SECRETVALUE"):
            self.assertNotIn(bad, txt)
        self.assertEqual(dict(cs.err_lines), {"http 429": 2, "transport URLError": 1})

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

    def test_rate_comes_from_the_budget(self):
        cs = S.Rpc("https://node.example/T", M(), COST, post=Chain().post, rps=3.75)
        self.assertEqual((cs.sig_pace.per, cs.sig_pace.window), (1, 3.0))         # 26.1d.A
        self.assertEqual((cs.pace.per, cs.pace.window), (3.75, 1.0))

    def test_missing_transaction_is_counted_not_raised(self):
        ch = Chain()
        ch.post = lambda url, body: {"error": {"code": -32009, "message": "Slot was skipped, or missing in long-term storage"}}
        cs, _ = self.client(ch)
        self.assertIsNone(cs.tx("sig"))
        self.assertEqual(sum(cs.rpc_errors.values()), 1)


class Secrets(Temp):
    def test_url_never_reaches_an_error_or_a_log_line(self):
        f = self.dir / "alchemy.url"
        f.write_text("https://solana-mainnet.g.alchemy.com/v2/abcdef0123456789abcdef0123456789\n", encoding="utf-8")
        url = S.load_url(f)
        for text in ("failed " + url, "host solana-mainnet.g.alchemy.com", "token abcdef0123456789abcdef0123456789"):
            masked = C.mask(text)
            self.assertNotIn("abcdef0123456789", masked)
            self.assertNotIn("alchemy.com", masked)
        def boom(u, body):
            raise RuntimeError("HTTP 500")
        cs = S.Rpc(url, M(), COST, post=boom, sleep=lambda s: None, pace=FAST, sig_pace=FAST)
        with self.assertRaises(S.ProviderFail) as cm:
            cs.sigs("X")
        self.assertNotIn("abcdef0123456789", str(cm.exception))

    def test_default_post_error_has_no_url(self):
        with self.assertRaises(RuntimeError) as cm:
            S._post("https://solana-mainnet.g.alchemy.com/v2/abcdef0123456789", {})
        self.assertNotIn("alchemy", str(cm.exception))

    def test_no_helius_in_the_scan(self):
        src = (Path(S.__file__)).read_text(encoding="utf-8")
        self.assertNotIn("research_helius", src)
        self.assertNotIn("helius.key", src)
        self.assertNotIn("Helius(", src)
        self.assertNotIn("chainstack", src.lower())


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
    """Six runners (M0..M5) and two flat coins on DAY; everything is on the pool addresses (P0..P7). Wallet 1 buys early in 6 runners
    and sells one at a profit; wallet 2 the same at a loss; wallet 3 in 4 runners; 100 whales buy big in M0 (so exclusion 5 leaves
    wallets 1 to 3 in the pool)."""

    def __init__(self):
        self.ch = Chain()
        self.desk = []
        self.bars, self.creators, self.pool = {}, {}, {}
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
            self.pool[m] = p
            self.ch.add(p, "create%d" % i, ts0 - 3600, swap_tx("create%d" % i, ts0 - 3600, "Dev%d" % i, m, (0, 1), (SOL, SOL - 1e8)))
            if run:
                for w, win in ((1, 1), (2, 1), (3, 1 if i < 4 else 0)):
                    if win:
                        self.buy(m, w, "b%d_%d" % (i, w), ts0 + 60 + w, 1.0)
        for j in range(100):
            self.buy(mint(0), 1000 + j, "whale%d" % j, A - 86400 + 3600 + 100 + j, 50.0)
        # histories: wallet 1 sells M0 at a profit, wallet 2 at a loss
        self.sell(1, mint(0), "sell1", A + 100, 1.5)
        self.sell(2, mint(0), "sell2", A + 100, 0.5)

    def buy(self, m, w, sig, ts, sol):
        tx = swap_tx(sig, ts, wal(w), m, (0, 100), ((sol + 10) * SOL, 10 * SOL))
        self.ch.add(self.pool[m], sig, ts, tx)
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
        m = meter or M()
        cs = rpc(w.ch, m)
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
        self.assertEqual(s["meter"]["calls_by_method"]["getTransaction"], m.calls["getTransaction"])
        self.assertEqual(s["skipped_runner_limit"], 0)
        self.assertNotIn("getFirstAvailableBlock", w.ch.calls)

    def test_only_the_pool_is_paged_never_the_mint(self):
        w, led, m, s, rows = self.go()
        self.assertEqual(w.ch.calls.count("getSignaturesForAddress"), len(w.ch.pages))
        self.assertFalse([a for a in w.ch.pages if a in w.pool])           # no signatures call on any mint address
        self.assertTrue(any(a in w.pool.values() for a in w.ch.pages))

    def test_early_window_is_first_400_plus_100_before_the_run(self):
        ch = Chain()
        pool, m = "POOL", mint(0)
        for i in range(450):                                                # 450 buyers right after creation
            ch.add(pool, "a%03d" % i, 1000 + i, swap_tx("a%03d" % i, 1000 + i, wal(i), m, (0, 1), (2 * SOL, SOL)))
        for i in range(150):                                                # 150 more, about a day later, just before the run
            ch.add(pool, "b%03d" % i, 100_000 + i, swap_tx("b%03d" % i, 100_000 + i, wal(1000 + i), m, (0, 1), (2 * SOL, SOL)))
        ch.add(pool, "fail", 1001, err={"InstructionError": 1})              # failed: never fetched
        ch.add(pool, "after", 100_500, swap_tx("after", 100_500, wal(5000), m, (0, 1), (2 * SOL, SOL)))   # after t_run
        cs = rpc(ch)
        early, dev, info = S.coin_early(cs, m, pool, 1000, 100_300, None)
        self.assertEqual(set(early), {wal(i) for i in range(1, 400)} | {wal(1000 + i) for i in range(100)})   # wal(0) is the dev
        self.assertEqual(info["txs"], 500)
        self.assertEqual(len(ch.tx_sigs), 500)
        self.assertNotIn("fail", ch.tx_sigs)
        self.assertEqual(dev, {C.fee_payer(ch.txs["a000"])})                # fee payer of the pool's earliest transaction

    def test_a_pool_not_reached_in_150_pages_is_dropped(self):
        ch = Chain()
        for i in range(151_000):
            ch.sigs.setdefault("POOL", []).append({"signature": "s%05d" % i, "blockTime": 10 + i, "err": None})
        ch.sigs["POOL"].sort(key=lambda s: -s["blockTime"])
        with self.assertRaises(S.HistoryTooLong):
            S.coin_early(rpc(ch), mint(0), "POOL", 0, 10 ** 6, None)
        self.assertEqual(ch.calls.count("getSignaturesForAddress"), S.POOL_PAGES)

    def test_heavy_pool_is_dropped_listed_and_not_retried(self):
        w = World()
        for i in range(151_000):
            w.ch.sigs["P3"].append({"signature": "h%05d" % i, "blockTime": A - 86400 + 4 * 3600 - 7000 + i % 5000, "err": None})
        w.ch.sigs["P3"].sort(key=lambda x: (-x["blockTime"], x["signature"]))
        w, led, m, s, rows = self.go(world=w)
        self.assertEqual(s["dropped_history"], 1)
        self.assertEqual(s["dropped_history_list"], [{"mint": mint(3), "pool": "P3"}])
        self.assertEqual(led.status("solana:" + mint(3)), "dropped_history")
        self.assertEqual(w.ch.pages.count("P3"), S.POOL_PAGES)
        self.assertEqual(s["failed_once"], 0)
        w2, led2, m2, s2, _ = self.go(world=w, ledger=led)                      # a rerun does not retry it
        self.assertEqual(w.ch.pages.count("P3"), S.POOL_PAGES)
        self.assertEqual(s2["runners"], 6)

    def test_persistent_failure_is_retried_once_the_next_day_then_dropped(self):
        w = World()
        real = w.ch.post
        bad = {"on": True}

        def post(url, body):
            if bad["on"] and body["method"] == "getSignaturesForAddress" and body["params"][0] == "P2":
                raise RuntimeError("HTTP 429")
            return real(url, body)
        w.ch.post = post
        w, led, m, s, rows = self.go(world=w)
        k = "solana:" + mint(2)
        self.assertEqual((led.status(k), s["failed_once"], s["dropped_fail"], s["done"]), ("failed_once", 1, 0, 5))
        self.go(world=w, ledger=led)                                              # same day again: not retried
        self.assertEqual(led.status(k), "failed_once")
        # next day: a different day's coin set (none), the carried runner is retried once and fails again
        day2 = "2026-12-02"
        raw = w.raw()
        cs = rpc(w.ch, M())
        s2, _ = S.run_day(day2, led, cs, fake_fx({}, w.creators), M(), raw, log=lambda x: None, now=B + 86400 + 3600)
        self.assertEqual((s2["retried"], s2["retry_dropped"], s2["dropped_fail"], s2["retry_recovered"]), (1, 1, 1, 0))
        self.assertEqual(led.status(k), "dropped_fail")
        s3, _ = S.run_day("2026-12-03", led, rpc(w.ch, M()), fake_fx({}, w.creators), M(), raw, log=lambda x: None, now=B + 2 * 86400 + 3600)
        self.assertEqual(s3["retried"], 0)                                        # once only

    def test_retry_that_succeeds_is_recovered_and_cut_off_retry_stays_carried(self):
        w = World()
        real = w.ch.post
        bad = {"on": True}

        def post(url, body):
            if bad["on"] and body["method"] == "getSignaturesForAddress" and body["params"][0] == "P2":
                raise RuntimeError("HTTP 429")
            return real(url, body)
        w.ch.post = post
        _, led, _, s, _ = self.go(world=w)
        k = "solana:" + mint(2)
        day2, raw = "2026-12-02", w.raw()
        s_cut, _ = S.run_day(day2, led, rpc(w.ch, M(day_cap=1)), fake_fx({}, w.creators), M(day_cap=1), raw, log=lambda x: None, now=B + 3600)
        self.assertEqual(led.status(k), "failed_once")                            # cut off by the cap: not a retry made
        bad["on"] = False
        m3 = M()
        s3, _ = S.run_day(day2, led, rpc(w.ch, m3), fake_fx({}, w.creators), m3, raw, log=lambda x: None, now=B + 3600)
        self.assertEqual((s3["retried"], s3["retry_recovered"]), (1, 1))
        self.assertEqual(led.status(k), "done")

    def test_at_most_20_runners_a_day_the_rest_counted(self):
        with mock.patch.object(S, "MAX_RUNNERS", 4):
            w, led, m, s, rows = self.go()
        self.assertEqual((s["runners"], s["skipped_runner_limit"], s["done"]), (6, 2, 4))
        self.assertEqual(led.c.execute("SELECT COUNT(DISTINCT mint) FROM early").fetchone()[0] <= 4, True)

    def test_at_most_20_wallet_histories_a_day_the_rest_counted(self):
        with mock.patch.object(S, "MAX_WALLETS", 1):
            w, led, m, s, rows = self.go()
        self.assertEqual((s["wallets_5_runners"], s["wallets_skipped_limit"]), (2, 1))
        self.assertLessEqual(s["histories_read"], 1)

    def test_dev_wallets_are_not_early_buyers(self):
        w = World()
        w.buy(mint(0), 900, "devbuy", A - 86400 + 3600 + 30, 2.0)         # the RugCheck creator of M0 is wal(900)
        w.buy(mint(1), 55, "feebuy", A - 86400 + 7200 + 30, 2.0)
        w.ch.sigs["P1"] = [x for x in w.ch.sigs["P1"] if x["signature"] != "create1"]
        w.ch.add("P1", "create1", A - 86400 + 7200 - 3600, swap_tx("create1", A - 86400 + 3600, wal(55), mint(1), (0, 1), (SOL, SOL)))
        _, led, _, _, _ = self.go(world=w)
        early = led.early_table()
        self.assertNotIn(wal(900), early)
        self.assertNotIn(wal(55), early)                                  # fee payer of the pool's earliest transaction

    def test_day_cap_skips_the_rest_and_still_writes_files(self):
        w, led, m, s, rows = self.go(meter=M(day_cap=60))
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
        w, led, m, s, rows = self.go(meter=M(phase2_cap=60))
        self.assertTrue(s.get("phase2_capped"))
        self.assertGreater(s["skipped_cap"], 0)
        self.assertLessEqual(m.by_phase["phase2"], 60)

    def test_coin_cap_drops_one_coin(self):
        w, led, m, s, rows = self.go(meter=M(coin_cap=10))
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
        cs = rpc(w.ch)
        h2 = S.update_history(cs, led, wal(1), led.meta("d0"), DAY)
        self.assertEqual(h2["n_sigs"], h["n_sigs"] + 1)
        self.assertEqual(w.ch.calls.count("getTransaction"), 1)

    def test_exchange_and_too_active_wallets_are_not_scored(self):
        w = World()
        for i in range(S.HIST_TX_CAP + 1):
            w.ch.add(wal(1), "x%05d" % i, A + 10 + i, swap_tx("x%05d" % i, A + 10 + i, wal(1), mint(7), (0, 1), (SOL, SOL - 1)))
        w, led, m, s, rows = self.go(world=w)
        self.assertEqual(led.hist(wal(1))["status"], "too_active")
        self.assertEqual(rows, [])
        self.assertFalse([g for g in w.ch.tx_sigs if g.startswith("x")])     # its 301 extra transactions were never fetched


class AlchemyLockTests(Temp):
    def lock(self, start_of, pid=111, log=None):
        return S.AlchemyLock(self.dir / "alchemy.lock", log or (lambda m: None), pid=pid, start_of=start_of)

    def test_free_lock_is_taken_holds_pid_and_start_and_is_removed(self):
        k = self.lock(lambda pid: 5000 + pid)
        rec = json.loads((self.dir / "alchemy.lock").read_text(encoding="utf-8"))
        self.assertEqual((rec["pid"], rec["start"]), (111, 5111))
        k.release()
        self.assertFalse((self.dir / "alchemy.lock").exists())

    def test_live_holder_means_busy_and_no_call(self):
        self.lock(lambda pid: 5000 + pid, pid=222)
        ch = Chain()
        with self.assertRaises(S.AlchemyBusy) as cm:
            self.lock(lambda pid: 5000 + pid, pid=333)
        self.assertEqual(cm.exception.holder["pid"], 222)
        self.assertEqual(ch.calls, [])
        self.assertEqual(json.loads((self.dir / "alchemy.lock").read_text(encoding="utf-8"))["pid"], 222)    # the holder's file is untouched

    def test_dead_pid_is_stale_replaced_and_logged(self):
        self.lock(lambda pid: 5000 + pid, pid=222)
        msgs = []
        k = self.lock(lambda pid: None if pid == 222 else 7, pid=333, log=msgs.append)
        self.assertEqual(json.loads((self.dir / "alchemy.lock").read_text(encoding="utf-8"))["pid"], 333)
        self.assertTrue(any("stale" in m for m in msgs))
        k.release()

    def test_reused_pid_with_a_different_start_time_is_stale(self):
        self.lock(lambda pid: 5000, pid=222)
        msgs = []
        self.lock(lambda pid: 9999 if pid == 222 else 7, pid=333, log=msgs.append)      # pid 222 is alive but started later
        self.assertTrue(any("stale" in m for m in msgs))

    def age(self, seconds):
        import os
        import time
        t = time.time() - seconds
        os.utime(self.dir / "alchemy.lock", (t, t))

    def test_unreadable_lock_older_than_30_s_is_stale(self):
        for body in ("not json", "", '{"pid": 222, "start": "5000"}', '{"pid": 222}', "[1, 2]"):
            (self.dir / "alchemy.lock").write_text(body, encoding="utf-8")
            self.age(31)
            msgs = []
            k = self.lock(lambda pid: 1, log=msgs.append)
            self.assertTrue(any("stale" in m for m in msgs), body)
            k.release()
            self.assertFalse((self.dir / "alchemy.lock").exists())

    def test_unreadable_or_half_written_lock_younger_than_30_s_is_busy(self):
        for body in ("", '{"pid": 222, "sta', "not json"):
            (self.dir / "alchemy.lock").write_text(body, encoding="utf-8")
            self.age(29)
            with self.assertRaises(S.AlchemyBusy) as cm:
                self.lock(lambda pid: 1, pid=333)
            self.assertTrue(cm.exception.holder["unreadable"])
            self.assertEqual((self.dir / "alchemy.lock").read_text(encoding="utf-8"), body)     # left alone

    def test_lock_file_uses_the_shared_format(self):
        k = S.AlchemyLock(self.dir / "alchemy.lock", lambda m: None, pid=111, start_of=lambda pid: 133_000_000_000_000_000 + pid,
                          clock=lambda: 1_764_756_000.0)
        rec = json.loads((self.dir / "alchemy.lock").read_text(encoding="utf-8"))
        self.assertEqual(rec, {"pid": 111, "start": 133_000_000_000_000_111, "user": "S1 scan", "taken_utc": "2025-12-03T10:00:00Z"})
        k.release()

    def test_another_users_lock_in_the_shared_format_is_honoured(self):
        (self.dir / "alchemy.lock").write_text(json.dumps({"pid": 222, "start": 777, "user": "pumpgroups", "taken_utc": "x"}),
                                               encoding="utf-8")
        with self.assertRaises(S.AlchemyBusy) as cm:
            self.lock(lambda pid: 777 if pid == 222 else 1, pid=333)
        self.assertEqual(cm.exception.holder["user"], "pumpgroups")

    def test_release_never_removes_someone_elses_lock(self):
        k = self.lock(lambda pid: 1, pid=111)
        (self.dir / "alchemy.lock").write_text('{"pid": 5}', encoding="utf-8")
        k.release()
        self.assertTrue((self.dir / "alchemy.lock").exists())

    def test_real_process_start_time_of_this_process_is_found_and_a_dead_pid_is_not(self):
        t = S.proc_start(__import__("os").getpid())
        self.assertIsInstance(t, int)
        self.assertEqual(S.proc_start(__import__("os").getpid()), t)
        self.assertIsNone(S.proc_start(4_000_000_000 if __import__("os").name != "nt" else 0x7FFFFFF0))

    def run_main(self, *extra, fail_in_run=False, busy_first=False):
        home = self.dir / "home"
        env = {"SCAN_HOME": str(home), "ALCHEMY_LOCK": str(self.dir / "alchemy.lock")}
        (self.dir / "u.url").write_text("https://node.example/TOKENTOKEN12345", encoding="utf-8")
        calls = []

        def run_day(*a, **k):
            calls.append(1)
            if fail_in_run:
                raise RuntimeError("boom")
            return {"coins": 0, "runners": 0, "candidates": 0, "stopped": None}, []
        with mock.patch.object(S, "ROOT", home), mock.patch.object(S, "ALCHEMY_LOCK", self.dir / "alchemy.lock"), \
                mock.patch.object(S, "URL_FILE", self.dir / "u.url"), mock.patch.object(S, "CU_FILE", self.dir / "cu.json"), \
                mock.patch.object(S, "run_day", run_day), mock.patch.object(S, "SFetch", lambda p: None), \
                mock.patch("desk.memeseasons.read_shared", lambda p: []):
            (self.dir / "cu.json").write_text(json.dumps({"cu_sig": 40, "cu_tx": 40, "monthly_free_cu": 30_000_000, "cups": 300,
                                                          "verified": {k: True for k in S.CU_KEYS}}), encoding="utf-8")
            try:
                S.main(["run", "--day", "2026-11-30", "--dry"] + list(extra))
                code = 0
            except SystemExit as e:
                code = e.code
            except RuntimeError:
                code = "error"
        return code, calls, home

    def test_main_takes_and_removes_the_lock_on_a_normal_run(self):
        code, calls, home = self.run_main()
        self.assertEqual((code, len(calls)), (0, 1))
        self.assertFalse((self.dir / "alchemy.lock").exists())

    def test_main_removes_the_lock_on_an_error_exit(self):
        code, calls, home = self.run_main(fail_in_run=True)
        self.assertEqual((code, len(calls)), ("error", 1))
        self.assertFalse((self.dir / "alchemy.lock").exists())

    def test_main_exits_alchemy_busy_with_zero_calls_when_the_lock_is_held(self):
        S.AlchemyLock(self.dir / "alchemy.lock", pid=222, start_of=S.proc_start) if False else None
        import os
        S.AlchemyLock(self.dir / "alchemy.lock", pid=os.getpid(), start_of=S.proc_start)        # held by a live process (this one)
        code, calls, home = self.run_main()
        self.assertEqual((code, calls), (3, []))
        summ = json.loads((home / "dryrun" / "summary-2026-11-30.json").read_text(encoding="utf-8"))
        self.assertTrue(summ["alchemy_busy"])
        self.assertIn("alchemy_busy", (home / "dryrun" / "scan.log").read_text(encoding="utf-8"))
        self.assertTrue((self.dir / "alchemy.lock").exists())                       # the holder's lock stays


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

    def test_registered_numbers(self):
        self.assertEqual((S.EARLY_FIRST, S.EARLY_RUN, S.POOL_PAGES, S.MAX_RUNNERS, S.MAX_WALLETS, S.HIST_TX_CAP, S.HIST_PAGES),
                         (400, 100, 150, 20, 20, 300, 11))
        self.assertEqual((S.DAY_SHARE, S.PHASE2_SHARE, S.PACE_SHARE, S.PACE_MAX), (0.4, 0.75, 0.4, 1.5))

    def budget_file(self, verified, **over):
        f = self.dir / "cu.json"
        d = {"cu_sig": 40, "cu_tx": 40, "monthly_free_cu": 30_000_000, "cups": 300, "verified": {k: verified for k in S.CU_KEYS}}
        d.update(over)
        f.write_text(json.dumps(d), encoding="utf-8")
        return f

    def test_budget_is_a_formula_of_the_four_figures(self):
        b = S.load_budget(self.budget_file(True), dry=False)
        self.assertEqual((b["day_cap"], b["phase2_cap"], b["rps"], b["provisional"]), (400_000, 300_000, 1.5, False))      # 0.4 x 300 / 40 = 3, capped at 1.5
        self.assertEqual(b["coin_cap"], 150 * 40 + 500 * 40)
        b = S.load_budget(self.budget_file(True, cu_sig=10, cu_tx=20, monthly_free_cu=15_000_000, cups=30), dry=False)
        self.assertEqual((b["day_cap"], b["rps"], b["coin_cap"]), (200_000, 0.6, 150 * 10 + 500 * 20))     # 0.4 x 30 / 20 < 1.5

    def test_a_real_run_needs_every_figure_verified_a_dry_run_does_not(self):
        with self.assertRaises(SystemExit):
            S.load_budget(self.budget_file(False), dry=False)
        with self.assertRaises(SystemExit):
            S.load_budget(self.dir / "missing.json", dry=False)
        b = S.load_budget(self.budget_file(False), dry=True)
        self.assertTrue(b["provisional"])
        b = S.load_budget(self.dir / "missing.json", dry=True)
        self.assertEqual((b["provisional"], b["day_cap"]), (True, 400_000))

    def test_register_script_time_is_outside_the_trading_window(self):
        txt = (Path(S.__file__).parent / "register_scan.ps1").read_text(encoding="utf-8")
        self.assertIn("06:15", txt)
        self.assertIn("S4U", txt)
        self.assertIn("-ExecutionTimeLimit (New-TimeSpan -Hours 7 -Minutes 45)", txt)

    def test_run_script_stops_by_1345_and_retries_busy_once_at_0715(self):
        txt = (Path(S.__file__).parent / "run_scan.ps1").read_text(encoding="utf-8")
        self.assertIn("'T13:45:00Z'", txt)
        self.assertIn("run --stop-by $stopBy", txt)
        self.assertIn("AddHours(7).AddMinutes(15)", txt)
        self.assertIn("foreach ($try in 1, 2)", txt)
        self.assertIn("giving up for the day", txt)
        self.assertNotIn("Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null\nStart-ScheduledTask", txt)


if __name__ == "__main__":
    unittest.main()
