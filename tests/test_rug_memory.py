"""The rug memory (desk/memerug.py, research/copy/creators.py): the rug signals, the creator lookup and its cache, the
append-only ledger, the mark on a new coin by a known rugger (Terminal, alerts, shadows, copy calls), the one-time
backfill, and the guarantee that none of it changes the screen, the strict check, a shadow or an account. No network."""
import copy
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from desk import meme
from desk import memerug as RG
from desk import memeterminal as MT
from desk import notify
from desk import settings as S
from research.copy import common as C
from research.copy import creators as CR
from research.copy import fastpath as FP
from tests.base import DeskCase
from tests.test_meme import SOL, T0, FakeAPI

SOL2 = "So2aNaMeme2222222222222222222222222222pump"
SOL3 = "So3aNaMeme3333333333333333333333333333pump"
DEV = "DevWa11etDevWa11etDevWa11etDevWa11etDevW"
DEV2 = "0therDevWa11et0therDevWa11et0therDevWa11e"


class FakeCreators:
    """cached(mint) answers from `disk`; lookup(mint) from `net` (counted). No Helius."""

    def __init__(self, disk=None, net=None):
        self.disk, self.net, self.looked = dict(disk or {}), dict(net or {}), []
        self.fx = type("Fx", (), {"h": None})()

    def cached(self, mint):
        return self.disk.get(mint, CR.MISSING)

    def lookup(self, mint):
        self.looked.append(mint)
        if mint in self.disk:
            return self.disk[mint]
        c = self.net.get(mint)
        self.disk[mint] = c
        return c


def creation_tx(mint, payer, sig="sig1"):
    return {"blockTime": 100, "transaction": {"signatures": [sig], "message": {
        "accountKeys": [{"pubkey": payer, "signer": True}, {"pubkey": mint, "signer": True}],
        "instructions": [{"programId": "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P", "accounts": [], "data": "x"}]}},
        "meta": {"err": None, "innerInstructions": [{"index": 0, "instructions": [
            {"program": "spl-token", "parsed": {"type": "initializeMint2", "info": {"mint": mint, "decimals": 6}}}]}]}}


def swap_tx(payer):
    return {"blockTime": 200, "transaction": {"signatures": ["s2"], "message": {
        "accountKeys": [{"pubkey": payer, "signer": True}], "instructions": []}}, "meta": {"err": None}}


# ---- the signals -------------------------------------------------------------------------------------------------------------

class Signals(unittest.TestCase):
    def test_liquidity_pulled_needs_a_10k_peak_first(self):
        w = {}
        self.assertIsNone(RG.signal(w, 12000, 1.0, 0))
        self.assertEqual(RG.signal(w, 900, 0.95, 60), "liquidity_pulled")
        w = {}
        self.assertIsNone(RG.signal(w, 9999, 1.0, 0))
        self.assertIsNone(RG.signal(w, 500, 0.95, 60))                   # never at $10k: not this signal
        w = {}
        self.assertIsNone(RG.signal(w, 12000, 1.0, 0))
        self.assertIsNone(RG.signal(w, None, 1.0, 60))                    # unknown liquidity is not a pull

    def test_price_drop_90_within_the_hour(self):
        w = {}
        RG.signal(w, None, 1.0, 0)
        self.assertIsNone(RG.signal(w, None, 0.11, 1800))
        self.assertEqual(RG.signal(w, None, 0.10, 3500), "price_drop_90")
        w = {}
        RG.signal(w, None, 1.0, 0)
        self.assertIsNone(RG.signal(w, None, 0.05, 3700))                 # the high is older than an hour


# ---- the creator lookup ------------------------------------------------------------------------------------------------------

class FakeHelius:
    def __init__(self, sigs, txs, plan_has_gtfa=False):
        self.sigs, self.txs, self.calls, self.credits = sigs, txs, [], 0
        self.gtfa = plan_has_gtfa

    def rpc(self, method, params):
        self.calls.append(method)
        self.credits += 1
        if method == "getTransactionsForAddress":
            if not self.gtfa:
                raise RuntimeError("getTransactionsForAddress error -32601: Method not found")
            return {"data": [self.txs[s["signature"]] for s in self.sigs[:1]]}
        if method == "getSignaturesForAddress":
            before = (params[1] or {}).get("before")
            newest_first = list(reversed(self.sigs))
            i = 0 if not before else [s["signature"] for s in newest_first].index(before) + 1
            return newest_first[i:i + 1000]
        if method == "getTransaction":
            return self.txs.get(params[0])
        raise AssertionError(method)


class Creators(unittest.TestCase):
    def setUp(self):
        self.cache = Path(tempfile.mkdtemp(prefix="creators-"))
        self.addCleanup(shutil.rmtree, self.cache, True)

    def test_creation_is_checked(self):
        self.assertEqual(CR.creator_from_tx(creation_tx(SOL, DEV), SOL), DEV)
        self.assertIsNone(CR.creator_from_tx(creation_tx(SOL2, DEV), SOL))     # creates another mint
        self.assertIsNone(CR.creator_from_tx(swap_tx(DEV), SOL))
        self.assertIsNone(CR.creator_from_tx(None, SOL))

    def test_reuses_the_discovery_cache_without_the_network(self):
        p = CR._cache_path(self.cache, "txs", "%s|%s|%s|%d" % (SOL, None, C.T19, 1))
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({"txs": [creation_tx(SOL, DEV)], "truncated": True}), encoding="utf-8")
        cr = CR.Creators(None, self.cache)
        self.assertEqual(cr.cached(SOL), DEV)
        self.assertIs(cr.cached(SOL2), CR.MISSING)
        self.assertIsNone(cr.lookup(SOL2))                                   # no Helius: unknown, not cached

    def test_fallback_lookup_is_cached_and_never_guesses(self):
        sigs = [{"signature": "a", "blockTime": 1, "err": None}, {"signature": "b", "blockTime": 2, "err": None}]
        h = FakeHelius(sigs, {"a": creation_tx(SOL, DEV), "b": swap_tx(DEV2)})
        cr = CR.Creators(h, self.cache)
        self.assertEqual(cr.lookup(SOL), DEV)
        n = len(h.calls)
        self.assertEqual(cr.lookup(SOL), DEV)                                # from the cache
        self.assertEqual(len(h.calls), n)
        self.assertEqual(CR.Creators(None, self.cache).cached(SOL), DEV)     # and for a cache-only reader
        h2 = FakeHelius([{"signature": "b", "blockTime": 2, "err": None}], {"b": swap_tx(DEV2)})
        self.assertIsNone(CR.Creators(h2, self.cache).lookup(SOL2))          # earliest is not the creation: unknown

    def test_a_history_too_long_is_unknown(self):
        sigs = [{"signature": "s%05d" % i, "blockTime": i, "err": None} for i in range(2500)]
        h = FakeHelius(sigs, {})
        self.assertIsNone(CR.Creators(h, self.cache, pages=2).lookup(SOL))
        self.assertEqual(h.calls.count("getTransaction"), 0)

    def test_gtfa_when_the_plan_has_it(self):
        sigs = [{"signature": "a", "blockTime": 1, "err": None}]
        h = FakeHelius(sigs, {"a": creation_tx(SOL, DEV)}, plan_has_gtfa=True)
        self.assertEqual(CR.Creators(h, self.cache).lookup(SOL), DEV)
        self.assertEqual(h.calls, ["getTransactionsForAddress"])


# ---- the ledger --------------------------------------------------------------------------------------------------------------

class Ledger(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ledger-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_append_only_atomic_and_one_line_per_mint(self):
        p = self.dir / "ruggers.jsonl"
        self.assertTrue(CR.append_ledger(p, {"creator": DEV, "mint": SOL, "symbol": "A"}))
        first = p.read_bytes()
        self.assertTrue(CR.append_ledger(p, {"creator": DEV, "mint": SOL2, "symbol": "B"}))
        self.assertFalse(CR.append_ledger(p, {"creator": DEV, "mint": SOL, "symbol": "A"}))
        self.assertTrue(p.read_bytes().startswith(first))
        self.assertEqual(len(p.read_bytes().splitlines()), 2)
        self.assertEqual([x.name for x in self.dir.iterdir()], ["ruggers.jsonl"])        # no temp file left
        with mock.patch.object(C.os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                CR.append_ledger(p, {"creator": DEV, "mint": SOL3, "symbol": "C"})
        self.assertEqual(len(CR.read_ledger(p)), 2)                          # a failed write leaves the old file whole

    def test_mark_counts_other_coins_only(self):
        rows = [{"creator": DEV, "mint": SOL, "symbol": "A"}, {"creator": DEV, "mint": SOL2, "symbol": "B"},
                {"creator": DEV2, "mint": SOL3, "symbol": "C"}]
        self.assertEqual(CR.mark(DEV, rows, SOL3)["n"], 2)
        self.assertEqual(CR.mark(DEV, rows, SOL)["n"], 1)
        self.assertEqual(CR.mark("nobody", rows, SOL), {"n": 0, "coins": []})
        self.assertIsNone(CR.mark(None, rows, SOL))
        self.assertEqual(CR.badge_text(1), "Creator rugged 1 coin before")
        self.assertEqual(CR.badge_text(3), "Creator rugged 3 coins before")


# ---- the desk ----------------------------------------------------------------------------------------------------------------

def strip(x):
    """The same data with every creator_rugs field removed (the one field the rug memory adds)."""
    if isinstance(x, dict):
        return {k: strip(v) for k, v in x.items() if k != "creator_rugs"}
    if isinstance(x, list):
        return [strip(v) for v in x]
    return x


class Desk(DeskCase):
    def setUp(self):
        super().setUp()
        self.api = FakeAPI()
        S.save({"meme_policy": "calm_aged"})

    def use(self, fake):
        RG._worker["creators"] = fake

    def run_at(self, t):
        with mock.patch("urllib.request.urlopen"):
            out = meme.run(now=t, fetch=self.api)
        RG.process()
        return out

    def ledger(self):
        return CR.read_ledger(meme.folder() / RG.LEDGER)

    def test_a_pulled_pool_records_its_creator(self):
        fake = FakeCreators(net={SOL: DEV})
        self.use(fake)
        self.run_at(T0)                                              # liquidity $100k: the peak
        self.assertEqual(fake.looked, [SOL])                         # a new coin: its creator is looked up once
        self.api.pairs[SOL] = FakeAPI.pair(SOL, "POOL1", 0.9, 500.0)
        self.run_at(T0 + 60)
        rows = self.ledger()
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["creator"], r["mint"], r["symbol"], r["signal"], r["peak_liq"], r["final_liq"], r["source"]),
                         (DEV, SOL, "MEME", "liquidity_pulled", 100000.0, 500.0, "live:dexscreener"))
        self.assertEqual(r["when"], "2026-11-18 11:07:40")
        self.run_at(T0 + 120)
        self.assertEqual(len(self.ledger()), 1)                       # recorded once

    def test_a_price_drop_records_the_coin(self):
        self.use(FakeCreators(disk={SOL: DEV}))
        self.run_at(T0)
        self.api.pairs[SOL] = FakeAPI.pair(SOL, "POOL1", 0.05, 60000.0)
        self.run_at(T0 + 60)
        self.assertEqual([r["signal"] for r in self.ledger()], ["price_drop_90"])

    def test_rugcheck_rugged_records_the_coin_and_changes_no_verdict(self):
        self.use(FakeCreators(disk={SOL: DEV}))
        plain = copy.deepcopy(self.api.rug)
        self.api.rug = dict(plain, rugged=True)
        self.run_at(T0)
        self.assertEqual([r["signal"] for r in self.ledger()], ["rugcheck"])
        sc = meme.read_json(meme.folder() / "screens.json", {})["solana:" + SOL]
        self.assertNotIn("rugged", sc["report"])
        self.assertEqual((sc["verdict"], sc["strict"]), meme.screen("solana", SOL, lambda u: plain)[0:4:3])

    def test_unknown_creator_writes_no_row(self):
        self.use(FakeCreators())
        self.run_at(T0)
        self.api.pairs[SOL] = FakeAPI.pair(SOL, "POOL1", 0.9, 500.0)
        self.run_at(T0 + 60)
        self.assertEqual(self.ledger(), [])

    def two_coins_by_a_rugger(self, fake):
        """SOL rugs (creator DEV); then SOL2 by DEV and SOL3 by DEV2 appear in the feeds."""
        self.use(fake)
        self.run_at(T0)
        self.api.pairs[SOL] = FakeAPI.pair(SOL, "POOL1", 0.9, 500.0)
        self.run_at(T0 + 60)
        self.api.feed = [{"chainId": "solana", "tokenAddress": a} for a in (SOL2, SOL3)]
        self.api.pairs = {a: FakeAPI.pair(a, "POOL" + a[2], 1.0, 100000.0) for a in (SOL2, SOL3)}
        self.run_at(T0 + 400)

    def test_a_new_coin_by_a_known_rugger_is_marked(self):
        self.two_coins_by_a_rugger(FakeCreators(disk={SOL: DEV, SOL2: DEV, SOL3: DEV2}))
        self.assertEqual(RG.mark("solana:" + SOL2), {"n": 1, "text": "Creator rugged 1 coin before",
                                                      "coins": [{"mint": SOL, "symbol": "MEME"}]})
        self.assertIsNone(RG.mark("solana:" + SOL3))
        self.assertEqual(RG.creator_rugs("solana:" + SOL3), 0)
        sh = [x for x in meme.load()["shadows"] if x["key"] in ("solana:" + SOL2, "solana:" + SOL3)]
        self.assertTrue(sh)
        self.assertEqual({x["key"]: x["creator_rugs"] for x in sh}, {"solana:" + SOL2: 1, "solana:" + SOL3: 0})
        t = MT.rugger("solana:" + SOL2)
        self.assertEqual(t["n"], 1)
        self.assertEqual(t["coins"][0]["links"]["dexscreener"], "https://dexscreener.com/solana/" + SOL)

    def test_a_creator_still_unknown_is_none_on_the_shadow(self):
        self.two_coins_by_a_rugger(FakeCreators(disk={SOL: DEV}, net={SOL2: DEV}))
        sh = {x["key"]: x for x in meme.load()["shadows"]}
        self.assertIsNone(sh["solana:" + SOL2]["creator_rugs"])      # looked up after the pass opened the shadow
        self.assertEqual(RG.mark("solana:" + SOL2)["n"], 1)          # the mark is there for the next look

    def test_the_mark_is_set_once_at_first_sight(self):
        self.two_coins_by_a_rugger(FakeCreators(disk={SOL: DEV, SOL2: DEV, SOL3: DEV2}))
        CR.append_ledger(meme.folder() / RG.LEDGER, {"creator": DEV2, "mint": "x" * 40, "symbol": "X"})
        self.run_at(T0 + 460)
        self.assertIsNone(RG.mark("solana:" + SOL3))

    def test_the_terminal_and_the_alerts_show_the_mark(self):
        self.two_coins_by_a_rugger(FakeCreators(disk={SOL: DEV, SOL2: DEV, SOL3: DEV2}))
        self.api.rug = None                                          # unscreened: the coins stay on the watchlist
        meme.write_json(meme.folder() / "screens.json", {})
        coins = {c["key"]: c for c in MT.view(now=T0 + 400)["coins"]}
        self.assertEqual(coins["solana:" + SOL2]["rugger"]["text"], "Creator rugged 1 coin before")
        self.assertIsNone(coins["solana:" + SOL3]["rugger"])
        ev = {"kind": "buy", "account": "main", "symbol": "MEME", "chain": "solana", "token": SOL2, "pool": "P",
              "rule": "calm_aged", "px": 1.0, "fill": 1.02, "size": 20.0, "stop": 0.85, "target": 1.3,
              "creator_rugs": RG.mark("solana:" + SOL2)}
        msg = notify.meme_message(ev)["message"].split("\n")
        self.assertIn("WARNING: Creator rugged 1 coin before", msg)
        self.assertIn("  MEME https://dexscreener.com/solana/" + SOL, msg)
        self.assertNotIn("WARNING", notify.meme_message(dict(ev, creator_rugs=None))["message"])

    def test_buy_alert_events_carry_the_mark(self):
        fake = FakeCreators(disk={SOL: DEV})
        self.use(fake)
        CR.append_ledger(meme.folder() / RG.LEDGER, {"creator": DEV, "mint": SOL3, "symbol": "OLD"})
        seen = []
        with mock.patch.object(notify, "send_meme", side_effect=lambda ev, st, demo: seen.extend(ev)):
            self.run_at(T0)
        buys = [e for e in seen if e["kind"] == "buy"]
        self.assertTrue(buys)
        self.assertEqual({e["creator_rugs"]["n"] for e in buys}, {1})

    def scenario(self, with_memory):
        """Three passes; with_memory: a ledger naming DEV and a creator lookup, else neither. Returns what the desk
        keeps: the model (accounts, books, tracked, shadows), the screens and the shadow log."""
        self.setUp_data()
        self.api = FakeAPI()
        S.save({"meme_policy": "calm_aged"})
        if with_memory:
            CR.append_ledger(meme.folder() / RG.LEDGER, {"creator": DEV, "mint": SOL3, "symbol": "OLD"})
            self.use(FakeCreators(disk={SOL: DEV, SOL2: DEV}))
        else:
            self.use(False)
        self.run_at(T0)
        self.api.pairs[SOL] = FakeAPI.pair(SOL, "POOL1", 0.80, 100000.0)
        self.run_at(T0 + 60)
        self.api.feed = [{"chainId": "solana", "tokenAddress": SOL2}]
        self.api.pairs[SOL2] = FakeAPI.pair(SOL2, "POOL2", 1.0, 100000.0)
        self.run_at(T0 + 400)
        self.api.pairs[SOL] = FakeAPI.pair(SOL, "POOL1", 0.05, 500.0)
        self.run_at(T0 + 460)
        f = meme.folder()
        return (meme.load(), (f / "screens.json").read_bytes(), meme._jsonl("shadows.jsonl"),
                [p.name for p in sorted(f.iterdir())])

    def setUp_data(self):
        d = tempfile.mkdtemp(prefix="desk-test-")
        self.addCleanup(shutil.rmtree, d, True)
        os.environ["DESK_DATA"] = d
        RG.reset_memory()

    def test_shadows_and_accounts_are_identical_with_and_without_the_ledger(self):
        off_model, off_screens, off_log, off_files = self.scenario(False)
        on_model, on_screens, on_log, on_files = self.scenario(True)
        self.assertGreater(len(on_log) + len(on_model["shadows"]), 0)
        self.assertTrue(any(x.get("creator_rugs") for x in on_model["shadows"] + on_log))   # the memory was on
        for k in ("account", "books", "tracked", "mig_pending"):
            self.assertEqual(json.dumps(off_model.get(k), sort_keys=True), json.dumps(on_model.get(k), sort_keys=True), k)
        self.assertEqual(strip(off_model), strip(on_model))
        self.assertEqual(off_screens, on_screens)                   # byte for byte
        self.assertEqual(strip(off_log), strip(on_log))
        self.assertEqual(set(on_files) - set(off_files), {RG.LEDGER, RG.WATCH} - set(off_files))

    def test_an_error_in_the_memory_never_reaches_the_scan(self):
        with mock.patch.object(RG, "observe", side_effect=RuntimeError("boom")), \
                mock.patch.object(RG, "note_rugcheck", side_effect=RuntimeError("boom")), \
                mock.patch.object(RG, "_coins", side_effect=RuntimeError("boom")), self.assertLogs("desk.meme", "WARNING"):
            out = meme.run(now=T0, fetch=self.api)
        self.assertEqual(out["bought"], 1)
        self.assertTrue(all(x["creator_rugs"] is None for x in meme.load()["shadows"]))


# ---- the backfill ------------------------------------------------------------------------------------------------------------

class Backfill(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix="desk-hist-"))
        self.addCleanup(shutil.rmtree, self.data, True)
        self.m = self.data / "accounts" / "meme"
        self.m.mkdir(parents=True)

    def write(self, name, rows):
        (self.m / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def test_counts_ruggers_and_repeat_ruggers_and_reads_only(self):
        A, B, Cc, D = ("solana:" + x for x in (SOL, SOL2, SOL3, "So4aNaMeme4444444444444444444444444444pump"))
        self.write("discoveries.jsonl", [{"key": A, "symbol": "A", "ts": 0, "liq": 20000, "px": 1.0},
                                         {"key": B, "symbol": "B", "ts": 0, "liq": 15000, "px": 1.0},
                                         {"key": Cc, "symbol": "C", "ts": 0, "liq": 5000, "px": 1.0},
                                         {"key": D, "symbol": "D", "ts": 0, "liq": 50000, "px": 1.0},
                                         {"key": "bsc:0xabc", "symbol": "E", "ts": 0, "liq": 50000, "px": 1.0}])
        self.write("shadows.jsonl", [{"key": A, "ts": 10, "px": 1.0, "f": {"liq": 20000}, "exit_ts": 500, "exit_px": 0.0,
                                      "why": "rug"},
                                     {"key": Cc, "ts": 10, "px": 1.0, "f": {"liq": 5000}, "exit_ts": 600, "exit_px": 0.05,
                                      "why": "stop"},
                                     {"key": D, "ts": 10, "px": 1.0, "f": {"liq": 50000}, "exit_ts": 7000, "exit_px": 0.5,
                                      "why": "time"}])
        self.write("moonshots.jsonl", [{"key": B, "event": "decide", "ts": 900, "liq": 800, "px": 0.5}])
        before = {p.name: p.read_bytes() for p in self.m.iterdir()}
        led = self.data / "out" / "ruggers.jsonl"
        creators = {SOL: DEV, SOL2: DEV, SOL3: DEV2}
        rep = RG.backfill(self.data, led, creators.get, log_=lambda *_: None)
        self.assertEqual({p.name: p.read_bytes() for p in self.m.iterdir()}, before)        # read only
        self.assertEqual((rep["rugged"], rep["creator_known"], rep["ruggers"], rep["repeat_ruggers"]), (3, 3, 2, 1))
        self.assertEqual(rep["by_signal"], {"liquidity_pulled": 2, "price_drop_90": 1})
        rows = {r["mint"]: r for r in CR.read_ledger(led)}
        self.assertEqual(rows[SOL]["source"], "backfill:shadows.jsonl")
        self.assertEqual(rows[SOL2]["source"], "backfill:moonshots.jsonl")
        self.assertEqual(rows[SOL3]["signal"], "price_drop_90")
        self.assertEqual(RG.backfill(self.data, led, creators.get, log_=lambda *_: None)["rows_written"], 0)   # once


# ---- the copy calls ----------------------------------------------------------------------------------------------------------

class CopyCalls(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rugcalls-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def make(self, rugs):
        from tests.test_copy_fastpath import Clock, roles, T
        self.order = []
        clk = Clock(T)

        def post(title, msg):
            self.order.append(("push", msg))
            return "sent"
        return FP.FastPath(self.dir, roles(), lambda m, p: None, post,
                           lambda ms: (self.order.append("price") or {m: {"px": 1.0, "pool": None, "symbol": "TST"} for m in ms}),
                           lambda refresh=False: 200.0, lambda m: "TST", lambda s: True, lambda m: None, clock=clk, rugs=rugs)

    def swap(self, fp):
        from tests.test_copy_fastpath import note, trade_log, W1, MINT, SIG, T
        return fp.on_notification(W1, note(SIG, [trade_log(MINT, W1, 10 ** 9, 10 ** 12, True, T)]), T)

    def test_a_cached_rugger_is_in_the_push_and_on_the_call(self):
        def rugs(mint, cache_only):
            self.order.append(("rugs", cache_only))
            return {"n": 2, "coins": [{"mint": SOL, "symbol": "OLD"}]}
        fp = self.make(rugs)
        row = self.swap(fp)[0]
        self.assertEqual(self.order[0], ("rugs", True))                 # local files only before the push
        self.assertIn("WARNING: Creator rugged 2 coins before", self.order[1][1])
        self.assertIn("OLD https://dexscreener.com/solana/" + SOL, self.order[1][1])
        self.assertEqual(row["creator_rugs"], 2)

    def test_an_unknown_creator_is_looked_up_after_the_push(self):
        def rugs(mint, cache_only):
            self.order.append(("rugs", cache_only))
            return None if cache_only else {"n": 0, "coins": []}
        row = self.swap(self.make(rugs))[0]
        kinds = [o if isinstance(o, str) else o[0] if o[0] == "push" else o for o in self.order]
        self.assertEqual(kinds, [("rugs", True), "push", "price", ("rugs", False)])
        self.assertNotIn("WARNING", self.order[1][1])
        self.assertEqual(row["creator_rugs"], 0)

    def test_no_memory_and_a_failing_memory_change_nothing_but_the_field(self):
        r1 = self.swap(self.make(None))[0]
        shutil.rmtree(self.dir)
        self.dir.mkdir()
        r2 = self.swap(self.make(lambda m, c: 1 / 0))[0]
        self.assertIsNone(r1["creator_rugs"])
        self.assertIsNone(r2["creator_rugs"])
        self.assertEqual({k: v for k, v in r1.items() if k not in ("t_push",)}, {k: v for k, v in r2.items() if k not in ("t_push",)})

    def test_call_marks_reads_the_ledger_and_the_cache(self):
        led = self.dir / "ruggers.jsonl"
        CR.append_ledger(led, {"creator": DEV, "mint": SOL, "symbol": "OLD"})
        fake = FakeCreators(disk={SOL2: DEV}, net={SOL3: DEV})
        rugs = CR.call_marks(fake, led)
        self.assertEqual(rugs(SOL2, True)["n"], 1)
        self.assertIsNone(rugs(SOL3, True))                              # not cached: no lookup before a push
        self.assertEqual(fake.looked, [])
        self.assertEqual(rugs(SOL3, False)["n"], 1)
        self.assertEqual(fake.looked, [SOL3])


# ---- the page ----------------------------------------------------------------------------------------------------------------

class Page(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_badge_and_panel_are_escaped_and_links_checked(self):
        from tests.test_meme_terminal import node
        evil = '<img src=x onerror=alert(1)>'
        c = {"key": "k", "symbol": evil, "name": evil, "mint": SOL, "swap": "confirm", "failed": [], "cant_sell": [],
             "record": {}, "links": {},
             "rugger": {"n": 2, "text": evil, "coins": [{"symbol": evil, "mint": SOL, "links": {"dexscreener": "https://dexscreener.com/solana/" + SOL}},
                                                         {"symbol": "bad", "mint": "x", "links": {"dexscreener": "javascript:alert(1)"}}]}}
        out = json.loads(node("""const c = %s;
          process.stdout.write(JSON.stringify([T.rowHtml(c, "r1"), T.tokenPanel(c), T.rowHtml(Object.assign({}, c, {rugger: null}), "r2"),
                                               T.rugN({rugger: {n: "3<b>"}}), T.rugN({rugger: {n: -1}})]))""" % json.dumps(c)))
        row, panel, plain, bad_n, neg = out
        self.assertNotIn("<img", row + panel)
        self.assertIn("Creator rugged 2 coins before", row + panel)
        self.assertIn(">rug 2<", row)
        self.assertNotIn("javascript:", panel)
        self.assertIn("https://dexscreener.com/solana/" + SOL, panel)
        self.assertIn(" hidden>", plain)
        self.assertEqual((bad_n, neg), (0, 0))


if __name__ == "__main__":
    unittest.main()
