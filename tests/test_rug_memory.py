"""The rug memory (desk/memerug.py, research/copy/creators.py): the rug signals, the creator lookup and its cache, the
append-only ledger, the mark on a new coin by a known rugger (Terminal, alerts, shadows, copy calls), the one-time
backfill, and the guarantee that none of it changes the screen, the strict check, a shadow or an account. No network."""
import collections
import copy
import json
import time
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
        self.disk, self.net, self.looked, self.fail = dict(disk or {}), dict(net or {}), [], set()
        self.fx = type("Fx", (), {"h": None})()

    def cached(self, mint):
        return self.disk.get(mint, CR.MISSING)

    def try_lookup(self, mint):
        if mint in self.fail:
            self.looked.append(mint)
            return CR.MISSING
        return self.lookup(mint)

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
        self.assertEqual(RG.signal(w, 900, 0.95, 60), "pulled")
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
        self.assertEqual(RG.signal(w, None, 0.10, 3500), "crash")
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
        self.assertTrue(CR.append_ledger(p, {"creator": DEV, "mint": SOL, "symbol": "A", "signal": "pulled"}))
        first = p.read_bytes()
        self.assertTrue(CR.append_ledger(p, {"creator": DEV, "mint": SOL2, "symbol": "B", "signal": "pulled"}))
        self.assertFalse(CR.append_ledger(p, {"creator": DEV, "mint": SOL, "symbol": "A", "signal": "pulled"}))
        self.assertTrue(p.read_bytes().startswith(first))
        self.assertEqual(len(p.read_bytes().splitlines()), 2)
        self.assertEqual([x.name for x in self.dir.iterdir()], ["ruggers.jsonl"])        # no temp file left
        with mock.patch.object(C.os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                CR.append_ledger(p, {"creator": DEV, "mint": SOL3, "symbol": "C", "signal": "pulled"})
        self.assertEqual(len(CR.read_ledger(p)), 2)                          # a failed write leaves the old file whole

    def test_the_mark_splits_the_evidence_by_type(self):
        rows = [{"creator": DEV, "mint": SOL, "symbol": "A", "signal": "pulled"},
                {"creator": DEV, "mint": SOL2, "symbol": "B", "signal": "crash"},
                {"creator": DEV, "mint": "x" * 40, "symbol": "X", "signal": "price_drop_90"},       # the first backfill's name
                {"creator": DEV2, "mint": SOL3, "symbol": "C", "signal": "rugcheck"},
                {"creator": DEV2, "mint": "y" * 40, "symbol": "Y", "signal": "nonsense"}]           # unknown type: skipped
        rows = CR.parse_ledger(b"".join(json.dumps(r).encode() + b"\n" for r in rows))
        m = CR.mark(DEV, rows, SOL3)
        self.assertEqual(CR.counts(m), {"pulled": 1, "crash": 2, "rugcheck": 0})
        self.assertEqual([c["type"] for c in m["coins"]], ["pulled", "crash", "crash"])
        self.assertEqual(CR.counts(CR.mark(DEV, rows, SOL)), {"pulled": 0, "crash": 2, "rugcheck": 0})
        self.assertEqual(CR.mark("nobody", rows, SOL), {"pulled": 0, "crash": 0, "rugcheck": 0, "coins": []})
        self.assertIsNone(CR.mark(None, rows, SOL))
        self.assertEqual([(b["tone"], b["text"]) for b in CR.badges(m)],
                         [("bad", "pulled liquidity before (1)"), ("warn", "earlier coin crashed -90% (2)")])
        self.assertEqual([b["text"] for b in CR.badges(CR.mark(DEV2, rows, SOL))], ["RugCheck marked an earlier coin rugged (1)"])
        self.assertEqual(CR.alert_lines(m)[:2], ["WARNING: creator pulled liquidity before (1)",
                                                 "Caution: creator's earlier coin crashed -90% (2)"])
        self.assertEqual(CR.badges(CR.mark("nobody", rows)), [])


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
                         (DEV, SOL, "MEME", "pulled", 100000.0, 500.0, "live:dexscreener"))
        self.assertEqual(r["when"], "2026-11-18 11:07:40")
        self.run_at(T0 + 120)
        self.assertEqual(len(self.ledger()), 1)                       # recorded once

    def test_a_price_drop_records_the_coin(self):
        self.use(FakeCreators(disk={SOL: DEV}))
        self.run_at(T0)
        self.api.pairs[SOL] = FakeAPI.pair(SOL, "POOL1", 0.05, 60000.0)
        self.run_at(T0 + 60)
        self.assertEqual([r["signal"] for r in self.ledger()], ["crash"])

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
        self.assertEqual(RG.mark("solana:" + SOL2), {"pulled": 1, "crash": 0, "rugcheck": 0,
                                                      "badges": [{"type": "pulled", "n": 1, "tone": "bad",
                                                                  "text": "pulled liquidity before (1)"}],
                                                      "coins": [{"mint": SOL, "symbol": "MEME", "type": "pulled"}]})
        self.assertIsNone(RG.mark("solana:" + SOL3))
        self.assertEqual(RG.creator_rugs("solana:" + SOL3), {"pulled": 0, "crash": 0, "rugcheck": 0})
        sh = [x for x in meme.load()["shadows"] if x["key"] in ("solana:" + SOL2, "solana:" + SOL3)]
        self.assertTrue(sh)
        self.assertEqual({x["key"]: x["creator_rugs"] for x in sh}, {"solana:" + SOL2: {"pulled": 1, "crash": 0, "rugcheck": 0}, "solana:" + SOL3: {"pulled": 0, "crash": 0, "rugcheck": 0}})
        t = MT.rugger("solana:" + SOL2)
        self.assertEqual((t["pulled"], t["crash"], t["rugcheck"]), (1, 0, 0))
        self.assertEqual(t["coins"][0]["links"]["dexscreener"], "https://dexscreener.com/solana/" + SOL)

    def test_a_creator_still_unknown_is_none_on_the_shadow(self):
        self.two_coins_by_a_rugger(FakeCreators(disk={SOL: DEV}, net={SOL2: DEV}))
        sh = {x["key"]: x for x in meme.load()["shadows"]}
        self.assertIsNone(sh["solana:" + SOL2]["creator_rugs"])      # looked up after the pass opened the shadow
        self.assertEqual(RG.mark("solana:" + SOL2)["pulled"], 1)     # the mark is there for the next look

    def test_the_mark_is_set_once_at_first_sight(self):
        self.two_coins_by_a_rugger(FakeCreators(disk={SOL: DEV, SOL2: DEV, SOL3: DEV2}))
        CR.append_ledger(meme.folder() / RG.LEDGER, {"creator": DEV2, "mint": "x" * 40, "symbol": "X", "signal": "pulled"})
        self.run_at(T0 + 460)
        self.assertIsNone(RG.mark("solana:" + SOL3))

    def test_the_terminal_and_the_alerts_show_the_mark(self):
        self.two_coins_by_a_rugger(FakeCreators(disk={SOL: DEV, SOL2: DEV, SOL3: DEV2}))
        self.api.rug = None                                          # unscreened: the coins stay on the watchlist
        meme.write_json(meme.folder() / "screens.json", {})
        coins = {c["key"]: c for c in MT.view(now=T0 + 400)["coins"]}
        self.assertEqual([b["text"] for b in coins["solana:" + SOL2]["rugger"]["badges"]], ["pulled liquidity before (1)"])
        self.assertIsNone(coins["solana:" + SOL3]["rugger"])
        ev = {"kind": "buy", "account": "main", "symbol": "MEME", "chain": "solana", "token": SOL2, "pool": "P",
              "rule": "calm_aged", "px": 1.0, "fill": 1.02, "size": 20.0, "stop": 0.85, "target": 1.3,
              "creator_rugs": RG.mark("solana:" + SOL2)}
        msg = notify.meme_message(ev)["message"].split("\n")
        self.assertIn("WARNING: creator pulled liquidity before (1)", msg)
        self.assertIn("  MEME (pulled) https://dexscreener.com/solana/" + SOL, msg)
        self.assertNotIn("WARNING", notify.meme_message(dict(ev, creator_rugs=None))["message"])

    def test_buy_alert_events_carry_the_mark(self):
        fake = FakeCreators(disk={SOL: DEV})
        self.use(fake)
        CR.append_ledger(meme.folder() / RG.LEDGER, {"creator": DEV, "mint": SOL3, "symbol": "OLD", "signal": "pulled"})
        seen = []
        with mock.patch.object(notify, "send_meme", side_effect=lambda ev, st, demo: seen.extend(ev)):
            self.run_at(T0)
        buys = [e for e in seen if e["kind"] == "buy"]
        self.assertTrue(buys)
        self.assertEqual({e["creator_rugs"]["pulled"] for e in buys}, {1})

    def scenario(self, with_memory):
        """Three passes; with_memory: a ledger naming DEV and a creator lookup, else neither. Returns what the desk
        keeps: the model (accounts, books, tracked, shadows), the screens and the shadow log."""
        self.setUp_data()
        self.api = FakeAPI()
        S.save({"meme_policy": "calm_aged"})
        if with_memory:
            CR.append_ledger(meme.folder() / RG.LEDGER, {"creator": DEV, "mint": SOL3, "symbol": "OLD", "signal": "pulled"})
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
        self.assertEqual(rep["by_signal"], {"pulled": 2, "crash": 1})
        rows = {r["mint"]: r for r in CR.read_ledger(led)}
        self.assertEqual(rows[SOL]["source"], "backfill:shadows.jsonl")
        self.assertEqual(rows[SOL2]["source"], "backfill:moonshots.jsonl")
        self.assertEqual(rows[SOL3]["signal"], "crash")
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
            return {"pulled": 0, "crash": 2, "rugcheck": 0, "coins": [{"mint": SOL, "symbol": "OLD", "type": "crash"}]}
        fp = self.make(rugs)
        row = self.swap(fp)[0]
        self.assertEqual(self.order[0], ("rugs", True))                 # local files only, before anything else
        self.assertEqual(row["creator_rugs"], {"pulled": 0, "crash": 2, "rugcheck": 0})
        fp.clock.t = (int(fp.clock.t // FP.DIGEST_S) + 1) * FP.DIGEST_S + 1
        fp.digest()
        msg = [o for o in self.order if isinstance(o, tuple) and o[0] == "push"][0][1]
        self.assertIn("earlier coin crashed -90% (2)", msg)            # the digest line carries the rug badge

    def test_an_unknown_creator_is_looked_up_after_the_push(self):
        def rugs(mint, cache_only):
            self.order.append(("rugs", cache_only))
            return None if cache_only else {"pulled": 0, "crash": 0, "rugcheck": 0, "coins": []}
        row = self.swap(self.make(rugs))[0]
        kinds = [o if isinstance(o, str) else o[0] if o[0] == "push" else o for o in self.order]
        self.assertEqual(kinds, [("rugs", True), "price", ("rugs", False)])     # no push per call; lookup after the price
        self.assertEqual(row["creator_rugs"], {"pulled": 0, "crash": 0, "rugcheck": 0})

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
        CR.append_ledger(led, {"creator": DEV, "mint": SOL, "symbol": "OLD", "signal": "pulled"})
        fake = FakeCreators(disk={SOL2: DEV}, net={SOL3: DEV})
        rugs = CR.call_marks(fake, led)
        self.assertEqual(rugs(SOL2, True)["pulled"], 1)
        self.assertIsNone(rugs(SOL3, True))                              # not cached: no lookup before a push
        self.assertEqual(fake.looked, [])
        self.assertEqual(rugs(SOL3, False)["pulled"], 1)
        self.assertEqual(fake.looked, [SOL3])


# ---- the page ----------------------------------------------------------------------------------------------------------------

class Page(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is not installed")
    def test_badge_and_panel_are_escaped_and_links_checked(self):
        from tests.test_meme_terminal import node
        evil = '<img src=x onerror=alert(1)>'
        c = {"key": "k", "symbol": evil, "name": evil, "mint": SOL, "swap": "confirm", "failed": [], "cant_sell": [],
             "record": {}, "links": {},
             "rugger": {"pulled": 2, "crash": 1, "rugcheck": 0, "text": evil, "coins": [{"symbol": evil, "mint": SOL, "links": {"dexscreener": "https://dexscreener.com/solana/" + SOL}},
                                                         {"symbol": "bad", "mint": "x", "links": {"dexscreener": "javascript:alert(1)"}}]}}
        out = json.loads(node("""const c = %s;
          process.stdout.write(JSON.stringify([T.rowHtml(c, "r1"), T.tokenPanel(c), T.rowHtml(Object.assign({}, c, {rugger: null}), "r2"),
                                               T.rugN({rugger: {pulled: "3<b>"}}), T.rugN({rugger: {crash: -1}})]))""" % json.dumps(c)))
        row, panel, plain, bad_n, neg = out
        self.assertNotIn("<img", row + panel)
        self.assertIn('class="wl-badge bad wl-rug" title="pulled liquidity before (2)">pulled liquidity before (2)<', row)
        self.assertIn('class="wl-badge warn wl-rug" title="earlier coin crashed -90% (1)">earlier coin crashed -90% (1)<', row)
        self.assertIn("pulled liquidity before (2)", panel)
        self.assertIn("earlier coin crashed -90% (1)", panel)
        self.assertNotIn("javascript:", panel)
        self.assertIn("https://dexscreener.com/solana/" + SOL, panel)
        self.assertIn(" hidden>", plain)
        self.assertEqual((bad_n, neg), (0, 0))


# ---- Helius priority: the C1 follower first -----------------------------------------------------------------------------------

class HeliusPriority(DeskCase):
    """The desk's lookups: 0.5 calls a second, 60 s off after any 429, and none while the follower had a recent 429. A
    skipped lookup stays queued and the creator stays unknown until it runs."""

    def setUp(self):
        super().setUp()
        self.fake = FakeCreators(net={SOL: DEV})
        RG._worker["creators"] = self.fake
        self.state = Path(self.tmp) / "follower-state.json"
        p = mock.patch.object(RG, "FOLLOWER_STATE", self.state)
        p.start()
        self.addCleanup(p.stop)
        with RG._lock:
            RG._coins()["solana:" + SOL] = {"mint": SOL, "symbol": "A", "first": T0, "creator": None, "looked": False,
                                            "mark": None}
            RG._q.append(("new", "solana:" + SOL))

    def follower(self, *times):
        self.state.write_text(json.dumps({"heartbeat": T0, "helius_429": list(times)}), encoding="utf-8")

    def test_a_recent_follower_429_keeps_the_desk_off_and_the_lookup_queued(self):
        self.follower(T0 - 30)
        self.assertEqual(RG.process(now=T0), 0)
        self.assertEqual(self.fake.looked, [])                          # Helius not asked
        self.assertEqual(list(RG._q), [("new", "solana:" + SOL)])        # still queued
        self.assertIsNone(RG.creator_rugs("solana:" + SOL))             # unknown, not 0
        self.assertIn("follower", RG.blocked(T0))
        self.assertEqual(RG.process(now=T0 + RG.FOLLOWER_429_S + 1), 1)  # the 429 is old now: it runs
        self.assertEqual(self.fake.looked, [SOL])
        self.assertEqual(RG.creator_rugs("solana:" + SOL), {"pulled": 0, "crash": 0, "rugcheck": 0})

    def test_no_follower_state_and_no_429_let_it_run(self):
        self.assertIsNone(RG.blocked(T0))                               # no state file: the follower is not running
        self.follower()
        self.assertIsNone(RG.blocked(T0))
        self.assertEqual(RG.process(now=T0), 1)

    def test_a_429_of_its_own_stops_it_for_60_s_and_retries_later(self):
        from research.copy import common as C

        class H429:
            credits, r429 = 0, collections.deque()

            def rpc(self, method, params, tries=4):
                self.r429.append(T0)
                raise RuntimeError("HTTP 429 from https://mainnet.helius-rpc.com/")
        clock = Clock(T0)
        dh = RG.DeskHelius(H429(), clock=clock)
        self.assertEqual((dh.h.pace.per, dh.h.pace.window), (1, 2.0))    # 0.5 calls a second
        with self.assertRaises(RuntimeError):
            dh.rpc("getSignaturesForAddress", [SOL, {}])
        self.assertEqual(RG._gate["until"], T0 + 60)
        self.assertIn("429", RG.blocked(T0 + 59))
        self.assertIsNone(RG.blocked(T0 + 61))
        self.fake.fail.add(SOL)                                          # the lookup itself fails: back of the queue
        RG._gate["until"] = 0
        self.assertEqual(RG.process(now=T0), 0)
        self.assertEqual(list(RG._q), [("new", "solana:" + SOL)])
        self.assertIsNone(RG.creator_rugs("solana:" + SOL))
        self.fake.fail.clear()
        self.assertEqual(RG.process(now=T0), 1)

    def test_a_real_helius_records_429s_and_the_follower_writes_recent_ones(self):
        from research.copy import common as C
        from research.copy import follow as F
        answers = [RuntimeError("HTTP 429 from x"), {"error": {"code": -32429, "message": "rate"}}, {"result": 5}]

        def post(url, body):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        key = "dummy-test-key-not-a-real-helius-key-0001"
        h = C.Helius(key, rps=100, post=post)
        self.addCleanup(C._KEYS.discard, key)               # mask() must not keep hiding this text in later tests
        with mock.patch.object(C.time, "sleep"):
            self.assertEqual(h.rpc("getSlot", []), 5)
        self.assertEqual(len(h.r429), 2)
        now = time.time()
        h.r429.append(now - 700)
        self.assertEqual(len(F.recent_429(h, None, now=now)), 2)         # only the last 10 minutes


# ---- the seed: read only, merged by the desk itself ---------------------------------------------------------------------------

class Seed(DeskCase):
    def setUp(self):
        super().setUp()
        self.seed = Path(self.tmp) / "research" / "ruggers.jsonl"
        self.seed.parent.mkdir()
        rows = [{"creator": DEV, "mint": SOL3, "symbol": "OLD", "signal": "liquidity_pulled", "source": "backfill:x"},
                {"creator": DEV2, "mint": "x" * 40, "symbol": "X", "signal": "price_drop_90", "source": "backfill:y"}]
        self.seed.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in rows))
        p = mock.patch.object(RG, "SEED", self.seed)
        p.start()
        self.addCleanup(p.stop)

    def test_merged_once_into_the_desk_ledger_and_never_written(self):
        before = self.seed.read_bytes()
        own = meme.folder() / RG.LEDGER
        CR.append_ledger(own, {"creator": DEV, "mint": SOL3, "symbol": "OLD", "signal": "pulled", "source": "live:dexscreener"})
        from desk import memeseasons
        with mock.patch.object(memeseasons, "read_shared", wraps=memeseasons.read_shared) as rs:
            with mock.patch("urllib.request.urlopen"):
                meme.run(now=T0, fetch=FakeAPI())
            self.assertIn(self.seed, [c.args[0] for c in rs.call_args_list])           # the share-safe handle
        rows = CR.read_ledger(own)
        self.assertEqual([(r["mint"], r["signal"], r["source"]) for r in rows],
                         [(SOL3, "pulled", "live:dexscreener"), ("x" * 40, "crash", "backfill:y")])  # only what it lacked
        self.assertEqual(self.seed.read_bytes(), before)
        self.assertEqual(sorted(x.name for x in self.seed.parent.iterdir()), ["ruggers.jsonl"])
        self.seed.write_bytes(before + json.dumps({"creator": DEV, "mint": "z" * 40, "symbol": "Z", "signal": "crash"}).encode() + b"\n")
        with mock.patch("urllib.request.urlopen"):
            meme.run(now=T0 + 60, fetch=FakeAPI())
        self.assertEqual(len(CR.read_ledger(own)), 2)                     # once per start, not every pass

    def test_no_seed_file_is_fine(self):
        self.seed.unlink()
        with mock.patch("urllib.request.urlopen"):
            out = meme.run(now=T0, fetch=FakeAPI())
        self.assertIn("equity", out)
        self.assertEqual(CR.read_ledger(meme.folder() / RG.LEDGER), [])

    def test_a_seeded_rugger_marks_a_new_coin(self):
        RG._worker["creators"] = FakeCreators(disk={SOL: DEV})
        with mock.patch("urllib.request.urlopen"):
            meme.run(now=T0, fetch=FakeAPI())
        self.assertEqual(RG.mark("solana:" + SOL)["pulled"], 1)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


if __name__ == "__main__":
    unittest.main()
