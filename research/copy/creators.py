"""Coin creators and the rug ledger, shared by the desk (desk/memerug.py) and the C1 fast path (fastpath.py).

The creator of a mint is the fee payer of the mint's earliest transaction, the same rule as discovery's "dev" (section
19.A item 1), read with the same cached fetcher (discover.Fetch) into the same cache folder (C:\\Trading\\research\\copy\\cache).
One extra check: that earliest transaction must initialise the mint (initializeMint, directly or inside pump.fun's create).
If it does not, for example because the history was too long to page back to the start, the creator is unknown, never
a guess.

The ledger (ruggers.jsonl in the desk's data/accounts/meme folder) is append-only: every write is the old bytes plus one
line, written to a temp file, flushed to disk and swapped in with os.replace, so a reader never sees half a line. It is
display and study data only. No rule, screen, strict check, can't-sell block or paper fill reads it.
"""
import hashlib
import json
import os
from pathlib import Path

from research.copy import common as C

LEDGER = Path(os.environ.get("RUG_LEDGER") or (Path.home() / "trading-desk" / "data" / "accounts" / "meme" / "ruggers.jsonl"))
LOOKUP_PAGES = 3                 # getSignaturesForAddress pages (1,000 each) a lookup may read before it gives up
FAR = 4102444800                 # 2100-01-01: the desk's lookups have no T19 cut-off
INIT = ("initializeMint", "initializeMint2")
MISSING = object()


# ---- the creator -------------------------------------------------------------------------------------------------------------

def _instructions(tx):
    msg = ((tx or {}).get("transaction") or {}).get("message") or {}
    out = list(msg.get("instructions") or [])
    for inner in ((tx or {}).get("meta") or {}).get("innerInstructions") or []:
        out += inner.get("instructions") or []
    return out


def is_creation(tx, mint):
    """True when the transaction initialises this mint (jsonParsed initializeMint or initializeMint2, at any depth)."""
    for ins in _instructions(tx):
        p = ins.get("parsed") if isinstance(ins, dict) else None
        if isinstance(p, dict) and p.get("type") in INIT and (p.get("info") or {}).get("mint") == mint:
            return True
    return False


def creator_from_tx(tx, mint):
    """The fee payer of the mint's creation transaction, or None when tx does not create the mint."""
    return C.fee_payer(tx) if tx and is_creation(tx, mint) else None


def _cache_path(cache, kind, name):
    return Path(cache) / kind / (hashlib.sha256(name.encode()).hexdigest()[:40] + ".json")


class Creators:
    """creator(mint) with the discovery fetcher's cache. cached(mint) never touches the network (the fast path calls it
    before a push); lookup(mint) may, through helius (None = cache only)."""

    def __init__(self, helius=None, cache=None, pages=LOOKUP_PAGES):
        from research.copy import discover as D           # here, so a cache-only reader never loads the fetcher
        self.cache = Path(cache or (C.HOME / "cache"))
        self.fx = D.Fetch(helius, self.cache, t19=FAR)
        self.pages = pages

    def _read(self, kind, name):
        p = _cache_path(self.cache, kind, name)
        try:
            v = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return v if isinstance(v, dict) and "error" not in v else None

    def cached(self, mint):
        """The creator, None (looked up, unknown), or MISSING (never looked up). Disk only."""
        v = self._read("creator", mint)
        if v is not None:
            return v.get("creator")
        old = self._read("txs", "%s|%s|%s|%d" % (mint, None, C.T19, 1))     # discovery's first_txs(mint, 1)
        if old is not None and old.get("txs"):
            return creator_from_tx(old["txs"][0], mint)
        return MISSING

    def lookup(self, mint):
        hit = self.cached(mint)
        if hit is not MISSING or self.fx.h is None:
            return None if hit is MISSING else hit

        def go():
            first = None
            r = self.fx._gtfa(mint, {"transactionDetails": "full", "sortOrder": "asc", "limit": 1, "encoding": "jsonParsed",
                                     "maxSupportedTransactionVersion": C.TX_VERSION, "filters": {"status": "succeeded"}})
            if r is not None:
                first = (r.get("data") or [None])[0]
            else:
                sigs, trunc = self.fx._sigs(mint, None, FAR, max_pages=self.pages)
                if trunc:
                    return {"creator": None, "why": "more than %d signatures" % (1000 * self.pages)}
                if not sigs:
                    return {"creator": None, "why": "no transactions"}
                first = self.fx.h.rpc("getTransaction", [sigs[0]["signature"], {"encoding": "jsonParsed",
                                                                                "maxSupportedTransactionVersion": C.TX_VERSION}])
            c = creator_from_tx(first, mint)
            return {"creator": c, "why": None if c else "earliest transaction does not create the mint"}
        try:
            return self.fx._cached("creator", mint, go).get("creator")
        except (RuntimeError, C.CreditCap):
            return None                                   # not cached: a later lookup asks again


# ---- the ledger --------------------------------------------------------------------------------------------------------------

def read_ledger(path=None):
    """The ledger rows, oldest first. A missing or unreadable file is an empty ledger; a bad line is skipped."""
    p = Path(path or LEDGER)
    try:
        raw = p.read_bytes()
    except OSError:
        return []
    out = []
    for ln in raw.splitlines():
        try:
            r = json.loads(ln.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(r, dict) and isinstance(r.get("creator"), str) and isinstance(r.get("mint"), str):
            out.append(r)
    return out


def append_ledger(path, row):
    """One line, atomically: old bytes + the line to a temp file, fsync, os.replace. A mint already in the ledger is not
    written again (returns False). The path is always given: LEDGER is the readers' default only, never a write target."""
    if not path:
        raise ValueError("append_ledger needs an explicit path")
    p = Path(path)
    if any(r["mint"] == row["mint"] for r in read_ledger(p)):
        return False
    try:
        old = p.read_bytes()
    except FileNotFoundError:
        old = b""
    if old and not old.endswith(b"\n"):
        old += b"\n"
    C.atomic_write(p, (old + json.dumps(row, separators=(",", ":")).encode("utf-8") + b"\n").decode("utf-8"))
    return True


def by_creator(rows):
    """{creator: [{mint, symbol, ts}]}, one entry per rugged mint, in ledger order."""
    out, seen = {}, set()
    for r in rows:
        if r["mint"] in seen:
            continue
        seen.add(r["mint"])
        out.setdefault(r["creator"], []).append({"mint": r["mint"], "symbol": str(r.get("symbol") or ""), "ts": r.get("ts")})
    return out


def mark(creator, rows, mint=None):
    """{"n": coins this creator rugged before (this mint left out), "coins": [{mint, symbol}]}, or None when the
    creator is unknown. n is 0 for a known creator with no rug."""
    if not creator:
        return None
    coins = [c for c in by_creator(rows).get(creator, []) if c["mint"] != mint]
    return {"n": len(coins), "coins": [{"mint": c["mint"], "symbol": c["symbol"]} for c in coins]}


def badge_text(n):
    return "Creator rugged %d coin%s before" % (n, "" if n == 1 else "s")


def call_marks(creators, ledger=None):
    """For the fast path: rugs(mint, cache_only) -> mark (see mark()) or None. cache_only=True reads two small local
    files and never the network (used before a push); False may look the creator up (used after the push)."""
    state = {"mtime": None, "rows": []}
    path = Path(ledger or LEDGER)

    def rows():
        try:
            m = path.stat().st_mtime_ns
        except OSError:
            return []
        if m != state["mtime"]:
            state.update(mtime=m, rows=read_ledger(path))
        return state["rows"]

    def rugs(mint, cache_only=True):
        c = creators.cached(mint)
        if c is MISSING:
            if cache_only:
                return None
            c = creators.lookup(mint)
        return mark(c, rows(), mint)
    return rugs
