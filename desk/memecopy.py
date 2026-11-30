"""The Terminal's "Copy calls" panel: a read-only view of the C1 follower's fast-path calls (research/copy/fastpath.py).

Reads C:\\Trading\\research\\copy\\calls.jsonl and call-drops.jsonl (the calls), and the paper copy's own logs (fills, skips,
closes, state.json's can't-sell checks) to put the C1 paper result next to each call. Every file is read through a handle
that shares read, write and delete (memeseasons.read_shared), so the follower's atomic replace is never blocked for long
and a missing file is an empty list. Nothing here writes a file, holds a key or sends a transaction, and nothing here
opens a swap: the panel shows links and a chart only. The page names a call by its id, never an address; the desk takes
the mint and pool from the call's own line and checks them as base58 before any link or chart request.
"""
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from . import meme
from . import memeseasons
from . import memeterminal as MT

HOME = Path(os.environ.get("COPY_HOME", r"C:\Trading\research\copy"))
DEX = "https://api.dexscreener.com/tokens/v1/solana/%s"
PRICE_CACHE = 20.0
CHART_CACHE = 60.0
LATENCY_LAST = 50
MAX_CALLS = 300
_CID = re.compile(r"[1-9A-HJ-NP-Za-km-z]{64,90}:[1-9A-HJ-NP-Za-km-z]{32,44}:[A-Za-z0-9]{1,8}:(buy|sell)")
_PUB = re.compile(r"[0-9a-f]{16}")
_px = {"at": -1e18, "mints": (), "v": {}}
_charts = {}
_plock = threading.Lock()


class CopyError(Exception):
    pass


def _rows(name, home=None):
    raw = memeseasons.read_shared((home or HOME) / name)
    out = []
    for ln in raw.splitlines():
        try:
            r = json.loads(ln.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def _state(home=None):
    try:
        s = json.loads(memeseasons.read_shared((home or HOME) / "state.json").decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        s = {}
    return s if isinstance(s, dict) else {}


def _f(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x else None


def pub(cid):
    """The id the page sees for a call: 16 hex characters of its SHA-256, so no wallet address or signature leaves the desk."""
    return hashlib.sha256(cid.encode("utf-8")).hexdigest()[:16] if isinstance(cid, str) else None


def _pct(a, b):
    return round((a / b - 1) * 100, 2) if a is not None and b else None


def now_prices(mints, fetch=None, now=None):
    """{mint: priceUsd} from DexScreener for the open BUY calls' mints, cached PRICE_CACHE s. {} on any failure."""
    now = time.time() if now is None else now
    ms = tuple(sorted(m for m in set(mints) if MT.valid_mint(m)))[:30]
    if not ms:
        return {}
    with _plock:
        if ms == _px["mints"] and now - _px["at"] < PRICE_CACHE:
            return _px["v"]
    try:
        pairs = (fetch or meme.get)(DEX % ",".join(ms)) or []
    except Exception:
        return {}
    best = {}
    for p in pairs if isinstance(pairs, list) else []:
        base = (p.get("baseToken") or {}).get("address")
        liq = _f((p.get("liquidity") or {}).get("usd")) or 0
        if base in ms and (base not in best or liq > best[base][0]):
            try:
                best[base] = (liq, float(p.get("priceUsd")))
            except (TypeError, ValueError):
                continue
    v = {m: px for m, (_, px) in best.items()}
    with _plock:
        _px.update(at=now, mints=ms, v=v)
    return v


def _paper(call, fills, skips, closes):
    """The C1 paper copy of a BUY call: its id is the paper buy leg's id (signature:wallet:arm:buy)."""
    pid = call.get("buy_id") if call.get("side") == "sell" else call.get("id")
    if not pid:
        return {"status": "none"}
    if pid in closes:
        return {"status": "closed", "net_pct": _f(closes[pid].get("net_pct")), "why": closes[pid].get("why")}
    if pid in fills:
        return {"status": "open"}
    if pid in skips:
        return {"status": "skipped", "why": str(skips[pid].get("why") or "")}
    return {"status": "pending"}


def latency(calls, last=LATENCY_LAST):
    xs = [c["t_push"] - c["t_chain"] for c in calls if _f(c.get("t_push")) is not None and _f(c.get("t_chain")) is not None]
    xs = sorted(xs[-last:])
    if not xs:
        return {"n": 0, "median_s": None}
    m = len(xs) // 2
    med = xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2
    return {"n": len(xs), "median_s": round(med, 2)}


def view(home=None, fetch=None, now=None):
    """What /api/meme/copycalls returns: the calls, newest first, with no wallet address and no signature (ids are pub())."""
    now = time.time() if now is None else now
    raw = sorted(_rows("calls.jsonl", home), key=lambda r: _f(r.get("t_push")) or 0)
    drops = {r.get("call"): r for r in _rows("call-drops.jsonl", home)}
    fills = {r.get("id") for r in _rows("fills.jsonl", home)}
    skips = {r.get("id"): r for r in _rows("skips.jsonl", home)}
    closes = {r.get("id"): r for r in _rows("closes.jsonl", home)}
    checks = _state(home).get("mint_checks") or {}
    sold = {r.get("buy_id") for r in raw if r.get("side") == "sell" and r.get("buy_id")}
    byid = {r.get("id"): r for r in raw}
    open_mints = [r.get("mint") for r in raw if r.get("side") == "buy" and r.get("id") not in sold and r.get("id") not in drops]
    px_now = now_prices(open_mints, fetch, now)
    out = []
    for r in raw[-MAX_CALLS:]:
        cid, mint, side = r.get("id"), r.get("mint"), r.get("side")
        if not isinstance(cid, str) or not _CID.fullmatch(cid) or side not in ("buy", "sell"):
            continue
        ok = MT.valid_mint(mint)
        call_px = _f(r.get("own_px_usd"))
        c = {"id": pub(cid), "tag": str(r.get("tag") or ""), "side": side, "symbol": str(r.get("symbol") or ""),
             "mint": mint if ok else None, "px_call": call_px, "px_call_sol": _f(r.get("own_px_sol")),
             "px_push": _f(r.get("px_push")), "sol": _f(r.get("sol")), "t_chain": _f(r.get("t_chain")),
             "t_push": _f(r.get("t_push")), "push": str(r.get("push") or ""),
             "dropped": (drops.get(cid) or {}).get("why"), "links": MT.links(mint, mint) if ok else MT.links(None, None),
             "cant_sell": [str(x) for x in ((checks.get(mint) or {}).get("why") or [])] if ok else [],
             "paper": _paper(r, fills, skips, closes)}
        if side == "buy":
            c["open"] = cid not in sold and not c["dropped"]
            if c["open"]:
                c["now_px"] = px_now.get(mint)
                c["since_call_pct"] = _pct(c["now_px"], call_px)
        else:
            b = byid.get(r.get("buy_id")) or {}
            c["buy_px"] = _f(b.get("own_px_usd"))
            c["sell_px"] = call_px
            c["move_pct"] = _pct(_f(r.get("own_px_sol")), _f(b.get("own_px_sol")))
            c["buy_id"] = pub(r.get("buy_id")) if b else None
        out.append(c)
    out.reverse()
    return {"calls": out, "latency": latency(raw), "now": now, "files": bool(raw)}


def chart(cid, ivl="5m", home=None, fetch=None):
    """Candles for one call's coin (GeckoTerminal, the pool the follower priced at t_push) and a marker for every call
    on the same coin and tag, at its price and time."""
    if not isinstance(cid, str) or not _PUB.fullmatch(cid):
        raise CopyError("unknown call")
    if ivl not in meme.CHART_IVL:
        raise CopyError("interval must be 5m, 15m or 1h")
    rows = _rows("calls.jsonl", home)
    c = next((r for r in rows if isinstance(r.get("id"), str) and _CID.fullmatch(r["id"]) and pub(r["id"]) == cid), None)
    if not c:
        raise CopyError("unknown call")
    mint, pool = c.get("mint"), c.get("pool")
    if not MT.valid_mint(mint) or not MT.valid_mint(pool):
        raise CopyError("no pool is known for this call yet")
    hit = _charts.get((pool, ivl))
    if hit and time.time() - hit[0] < CHART_CACHE:
        bars = hit[1]
    else:
        unit, agg = meme.CHART_IVL[ivl]
        d = (fetch or meme.get)("%s/networks/solana/pools/%s/ohlcv/%s?aggregate=%d&limit=300&currency=usd"
                                % (meme.GT, pool, unit, agg)) or {}
        lst = ((d.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
        bars = [{"time": int(x[0]), "open": x[1], "high": x[2], "low": x[3], "close": x[4], "volume": x[5]} for x in sorted(lst)]
        _charts[(pool, ivl)] = (time.time(), bars)
    marks = [{"time": _f(r.get("t_chain")) or _f(r.get("t_push")), "side": r.get("side"), "price": _f(r.get("own_px_usd")),
              "id": pub(r.get("id"))}
             for r in rows if r.get("mint") == mint and r.get("tag") == c.get("tag") and r.get("side") in ("buy", "sell")]
    return {"id": cid, "tag": str(c.get("tag") or ""), "symbol": str(c.get("symbol") or ""), "ivl": ivl, "bars": bars,
            "marks": sorted([m for m in marks if m["time"] is not None], key=lambda m: m["time"]),
            "links": MT.links(mint, pool)}
