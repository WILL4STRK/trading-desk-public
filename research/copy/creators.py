"""Coin creators and the rug ledger, shared by the desk (desk/memerug.py) and the C1 fast path (fastpath.py).

The creator of a mint is the fee payer of the mint's earliest transaction, the same rule as discovery's "dev" (section
19.A item 1), read with the same cached fetcher (discover.Fetch) into the same cache folder (C:\\Trading\\research\\copy\\cache).
One extra check: that earliest transaction must initialise the mint (initializeMint, directly or inside pump.fun's create).
If it does not, for example because the history was too long to page back to the start, the creator is unknown, never
a guess.

The ledger (ruggers.jsonl in the desk's data/accounts/meme folder) is append-only: every write is the old bytes plus one
line, written to a temp file, flushed to disk and swapped in with os.replace, so a reader never sees half a line. It is
display and study data only. No rule, screen, strict check, can't-sell block or paper fill reads it, except CF1's
no_rug filter (cf1.py, docs/MEME.md section 24), which reads it and never writes it.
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
        """The creator, or None (unknown, or a lookup that failed and will be asked again)."""
        c = self.try_lookup(mint)
        return None if c is MISSING else c

    def try_lookup(self, mint):
        """Like lookup(), but MISSING when the network failed (a 429, a timeout, the credit cap): nothing is cached, so a
        later call asks again. None means looked up and unknown, and that is cached."""
        hit = self.cached(mint)
        if hit is not MISSING or self.fx.h is None:
            return hit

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
            return MISSING                                # not cached: a later lookup asks again


# ---- the ledger --------------------------------------------------------------------------------------------------------------

TYPES = ("pulled", "crash", "rugcheck")
OLD_NAMES = {"liquidity_pulled": "pulled", "price_drop_90": "crash"}   # the first backfill's names
ORDER = ("pulled", "rugcheck", "crash")                                 # red evidence first
BADGE = {"pulled": "pulled liquidity before (%d)", "crash": "earlier coin crashed -90%% (%d)",
         "rugcheck": "RugCheck marked an earlier coin rugged (%d)"}
TONE = {"pulled": "bad", "crash": "warn", "rugcheck": "bad"}
ALERT = {"pulled": "WARNING: creator pulled liquidity before (%d)",
         "crash": "Caution: creator's earlier coin crashed -90%% (%d)",
         "rugcheck": "WARNING: RugCheck marked an earlier coin by this creator rugged (%d)"}


def rug_type(row):
    """pulled, crash or rugcheck for a ledger row (older names mapped), or None."""
    t = row.get("signal") if isinstance(row, dict) else None
    t = OLD_NAMES.get(t, t)
    return t if t in TYPES else None


def parse_ledger(raw):
    """Rows from the ledger's bytes; a bad line or an unknown type is skipped, and older type names are mapped."""
    out = []
    for ln in (raw or b"").splitlines():
        try:
            r = json.loads(ln.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(r, dict) and isinstance(r.get("creator"), str) and isinstance(r.get("mint"), str) and rug_type(r):
            out.append(dict(r, signal=rug_type(r)))
    return out


def read_ledger(path=None):
    """The ledger rows, oldest first. A missing or unreadable file is an empty ledger."""
    try:
        raw = Path(path or LEDGER).read_bytes()
    except OSError:
        return []
    return parse_ledger(raw)


def append_many(path, rows):
    """Rows whose mint is not in the ledger yet, in one atomic write: old bytes + the lines to a temp file, fsync,
    os.replace. Returns how many were written. The path is always given: LEDGER is the readers' default only."""
    if not path:
        raise ValueError("the ledger write needs an explicit path")
    p = Path(path)
    have = {r["mint"] for r in read_ledger(p)}
    new = []
    for r in rows:
        if r["mint"] not in have:
            have.add(r["mint"])
            new.append(r)
    if not new:
        return 0
    try:
        old = p.read_bytes()
    except FileNotFoundError:
        old = b""
    if old and not old.endswith(b"\n"):
        old += b"\n"
    lines = b"".join(json.dumps(r, separators=(",", ":")).encode("utf-8") + b"\n" for r in new)
    C.atomic_write(p, (old + lines).decode("utf-8"))
    return len(new)


def append_ledger(path, row):
    """One row (see append_many). False when its mint is already in the ledger."""
    return append_many(path, [row]) == 1


def by_creator(rows):
    """{creator: [{mint, symbol, type, ts}]}, one entry per rugged mint, in ledger order."""
    out, seen = {}, set()
    for r in rows:
        if r["mint"] in seen or not rug_type(r):
            continue
        seen.add(r["mint"])
        out.setdefault(r["creator"], []).append({"mint": r["mint"], "symbol": str(r.get("symbol") or ""),
                                                 "type": rug_type(r), "ts": r.get("ts")})
    return out


def mark(creator, rows, mint=None):
    """{"pulled": n, "crash": n, "rugcheck": n, "coins": [{mint, symbol, type}]} for the creator's earlier rugged coins
    (this mint left out), or None when the creator is unknown. All zero for a known creator with no rug."""
    if not creator:
        return None
    coins = [c for c in by_creator(rows).get(creator, []) if c["mint"] != mint]
    out = {t: sum(1 for c in coins if c["type"] == t) for t in TYPES}
    out["coins"] = [{"mint": c["mint"], "symbol": c["symbol"], "type": c["type"]} for c in coins]
    return out


def counts(m):
    """{pulled, crash, rugcheck} of a mark (the creator_rugs study field), or None."""
    return {t: int(m.get(t) or 0) for t in TYPES} if isinstance(m, dict) else None


def any_rug(m):
    return isinstance(m, dict) and any(int(m.get(t) or 0) > 0 for t in TYPES)


def badges(m):
    """[{"type", "n", "tone" (bad = red, warn = amber), "text"}], one per rug type the creator has, red ones first."""
    if not any_rug(m):
        return []
    return [{"type": t, "n": int(m[t]), "tone": TONE[t], "text": BADGE[t] % int(m[t])}
            for t in ORDER if int(m.get(t) or 0) > 0]


def alert_lines(m, links=3):
    """Alert text: one line per rug type, then up to `links` of the earlier coins as DexScreener links."""
    if not any_rug(m):
        return []
    out = [ALERT[t] % int(m[t]) for t in ORDER if int(m.get(t) or 0) > 0]
    for c in (m.get("coins") or [])[:links]:
        out.append("  %s (%s) https://dexscreener.com/solana/%s" % (c.get("symbol") or "?", c.get("type"), c.get("mint")))
    return out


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
