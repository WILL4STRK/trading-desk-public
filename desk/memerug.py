"""Rugger memory: a ledger of creators whose tracked coins were rugged, and a mark on new coins by those creators.

Display and study data only. Nothing here changes the screen verdict, the strict check, the can't-sell block, a rule's
decision, a shadow's entry or exit, a practice account or a cost. The scan (desk/meme.py) calls observe() after its
snapshots and note_rugcheck() after each RugCheck report, both wrapped so an error here never reaches the scan; it reads
creator_rugs() into a shadow's creator_rugs field and mark() into the buy and sell alerts. The Terminal reads mark().

A tracked Solana coin is rugged when one of these is seen (the first one is recorded as its type):
  pulled    pool liquidity under $1,000 after it had been at least $10,000 (DexScreener snapshots)
  crash     the price is 90 % or more under its highest sample of the last hour
  rugcheck  RugCheck's report says rugged
Its creator (research/copy/creators.py: fee payer of the mint's earliest transaction, cached) is then written to the
desk's own ruggers.jsonl: creator, mint, symbol, when, the type, peak and final liquidity, and the source. A coin the desk
sees for the first time whose creator is in the ledger gets a mark with a count per type: red "pulled liquidity before
(N)", amber "earlier coin crashed -90% (N)", red "RugCheck marked an earlier coin rugged (N)". The mark is set once, at
first sight, and never changes after.

Seed: on its first pass the desk reads SEED (the one-time backfill, C:\\Trading\\research\\rug-backfill\\ruggers.jsonl)
through a share-safe read-only handle, and merges the rows it does not have into its own ledger. It never writes SEED.

Helius comes second to the C1 follower. Lookups that need the network run on one background thread at most one call every
LOOKUP_EVERY_S seconds and DAY_CREDITS a day. After any rate-limit answer (429) they stop for BACKOFF_S. While the
follower's state.json lists a 429 in its last 10 minutes, they do not run at all. A skipped or failed lookup stays queued:
the creator stays unknown and is asked again later. Until a coin's creator is known its creator_rugs is None, never 0.

    python -m desk.memerug backfill --data <desk data folder> --ledger <out file>   one read-only pass over the history
"""
import argparse
import collections
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

from .paths import data_dir
from .skills import read_json, write_json

log = logging.getLogger("desk.memerug")

LEDGER = "ruggers.jsonl"
WATCH = "rugwatch.json"
SEED = Path(os.environ.get("RUG_SEED") or r"C:\Trading\research\rug-backfill\ruggers.jsonl")
FOLLOWER_STATE = Path(os.environ.get("COPY_HOME") or r"C:\Trading\research\copy") / "state.json"
PEAK_LIQ = 10000.0
FLOOR_LIQ = 1000.0
DROP = 0.90
DROP_WINDOW = 3600
KEEP_DAYS = 8                  # a watch entry not seen for this long is dropped (the scan tracks a coin at most 7 days)
DAY_CREDITS = 20000            # Helius credits the desk's creator lookups may use in a UTC day
LOOKUP_EVERY_S = 2.0           # at most 0.5 Helius calls a second
BACKOFF_S = 60.0               # after a 429 the desk's lookups wait this long
FOLLOWER_429_S = 600           # a follower 429 this recent keeps the desk's lookups off
THREAD = True                  # tests set False and call process() themselves

_lock = threading.Lock()
_w = {"path": None, "coins": None}
_q = collections.deque()
_worker = {"thread": None, "creators": None, "day": None, "start_credits": 0}
_gate = {"until": 0.0}
_seeded = set()


def folder():
    return data_dir() / "accounts" / "meme"


def _CR():
    from research.copy import creators as CR
    return CR


class DeskHelius:
    """The desk's Helius: one call every LOOKUP_EVERY_S, one try per call, and a 429 closes the gate for BACKOFF_S."""

    def __init__(self, h, clock=time.time):
        from research.copy import common as C
        self.h, self.clock = h, clock
        h.pace = C.Pacer(1, LOOKUP_EVERY_S)

    @property
    def credits(self):
        return self.h.credits

    def rpc(self, method, params):
        n = len(self.h.r429)
        try:
            return self.h.rpc(method, params, tries=1)
        finally:
            if len(self.h.r429) > n:
                _gate["until"] = self.clock() + BACKOFF_S


def make_lookup():
    try:
        from research.copy import common as C
        return _CR().Creators(DeskHelius(C.Helius(C.load_key(C.RESEARCH_KEY_FILE))))   # never the follower's key
    except Exception as e:                                 # no key, no package: lookups off
        log.warning("rug memory: creator lookups off: %s", e)
        return None


def _creators():
    """The shared creator lookup, built once. None when it cannot be built (no key file, no research package)."""
    if _worker["creators"] is None:
        _worker["creators"] = make_lookup() or False
    return _worker["creators"] or None


def follower_429s(now=None, path=None):
    """How many Helius 429s the C1 follower's state.json lists in the last FOLLOWER_429_S seconds (0 if unreadable)."""
    from . import memeseasons
    now = time.time() if now is None else now
    try:
        st = json.loads(memeseasons.read_shared(path or FOLLOWER_STATE).decode("utf-8") or "{}")
    except (OSError, ValueError, UnicodeDecodeError):
        return 0
    ts = st.get("helius_429") if isinstance(st, dict) else None
    return sum(1 for t in ts or [] if isinstance(t, (int, float)) and now - t < FOLLOWER_429_S)


def blocked(now=None):
    """Why the desk may not call Helius now, or None."""
    now = time.time() if now is None else now
    if now < _gate["until"]:
        return "own 429: backing off"
    if follower_429s(now) or _calls_429(now):
        return "the C1 follower had a 429 in the last %d min" % (FOLLOWER_429_S // 60)
    return None


def _calls_429(now):
    """The follower's call log (helius-calls.jsonl) has a 429 in the last FOLLOWER_429_S seconds."""
    try:
        from research.copy import common as C
        return C.follower_429_since(now - FOLLOWER_429_S, FOLLOWER_STATE.parent / "helius-calls.jsonl")
    except Exception:
        return False


def _coins():
    p = folder() / WATCH
    if _w["coins"] is None or _w["path"] != p:
        v = read_json(p, {}) or {}
        _w.update(path=p, coins=v.get("coins") if isinstance(v.get("coins"), dict) else {})
    return _w["coins"]


def _save():
    write_json(folder() / WATCH, {"coins": _w["coins"]})


def reset_memory():
    """Forget what is in memory (tests; a changed data folder)."""
    with _lock:
        _w.update(path=None, coins=None)
        _q.clear()
        _seeded.clear()
        _gate["until"] = 0.0


def merge_seed(seed=None):
    """Once per data folder and process: rows of SEED whose mint is not in the desk's ledger are added to it (one atomic
    write). SEED is read through a share-safe handle and never written. Returns how many rows were added."""
    from . import memeseasons
    own = folder() / LEDGER
    if str(own) in _seeded:
        return 0
    _seeded.add(str(own))
    CR = _CR()
    rows = CR.parse_ledger(memeseasons.read_shared(Path(seed or SEED)))
    n = CR.append_many(own, rows) if rows else 0
    if n:
        log.info("rug memory: %d seed rows merged", n)
    return n


# ---- signals -----------------------------------------------------------------------------------------------------------------

def signal(w, liq, px, now):
    """Update one coin's watch entry with a sample and return the rug type it shows (pulled, crash), or None."""
    if isinstance(liq, (int, float)) and liq == liq:
        w["peak_liq"] = max(w.get("peak_liq") or 0.0, float(liq))
        w["liq"] = float(liq)
    hist = [h for h in w.get("px") or [] if now - h[0] <= DROP_WINDOW]
    hit = None
    if isinstance(px, (int, float)) and px > 0:
        hi = max((h[1] for h in hist), default=None)
        if hi and px / hi <= (1 - DROP) + 1e-9:
            hit = "crash"
        hist.append([now, float(px)])
    w["px"] = hist[-120:]
    if (w.get("peak_liq") or 0) >= PEAK_LIQ and isinstance(liq, (int, float)) and liq < FLOOR_LIQ:
        hit = "pulled"
    return hit


def _rug(w, key, sig, now, source):
    if w.get("rug"):
        return
    w["rug"] = {"signal": sig, "ts": now, "peak_liq": w.get("peak_liq"), "final_liq": w.get("liq"), "source": source}
    if not w.get("looked") and _creators():
        _q.append(("rug", key))


# ---- the scan's hooks ---------------------------------------------------------------------------------------------------------

def observe(tracked, snap, now):
    """After the scan's snapshots: watch every tracked Solana coin with a sample. Reads tracked and snap only."""
    with _lock:
        try:
            merge_seed()
        except Exception as e:                            # a bad seed never stops the watch
            log.warning("rug memory: seed not merged: %s", e)
        coins = _coins()
        CR = _CR()
        for k in snap:
            t = tracked.get(k) or {}
            if t.get("chain") != "solana" or not t.get("addr"):
                continue
            w = coins.get(k)
            if w is None:
                w = coins[k] = {"mint": t["addr"], "symbol": t.get("symbol"), "first": now, "creator": None,
                                "looked": False, "mark": None}
                cr = _creators()
                c = cr.cached(t["addr"]) if cr else CR.MISSING
                if c is CR.MISSING:
                    if cr:                                # no lookup (no key): the creator stays unknown
                        _q.append(("new", k))
                else:
                    _resolve(w, c)
            w["seen"] = now
            w["symbol"] = t.get("symbol") or w.get("symbol")
            sig = signal(w, t.get("liq"), t.get("px"), now)
            if sig:
                _rug(w, k, sig, now, "live:dexscreener")
        for k in [k for k, w in coins.items() if now - (w.get("seen") or w.get("first") or 0) > KEEP_DAYS * 86400]:
            del coins[k]
        _drain_known()
        _save()
    _start_worker()


def note_rugcheck(key, rep, now, symbol=None):
    """After a RugCheck report: rugged true records the coin. Never changes the report or the screen."""
    if not isinstance(rep, dict) or rep.get("rugged") is not True or not str(key).startswith("solana:"):
        return
    with _lock:
        coins = _coins()
        w = coins.setdefault(key, {"mint": key.split(":", 1)[1], "symbol": symbol, "first": now, "seen": now,
                                   "creator": None, "looked": False, "mark": None})
        _rug(w, key, "rugcheck", now, "live:rugcheck")
        _drain_known()
        _save()
    _start_worker()


def _resolve(w, creator):
    """Creator now known (or known unknown). The mark is set here, once, from the ledger as it is now."""
    w["creator"], w["looked"] = creator, True
    if w.get("mark") is None and creator:
        w["mark"] = _CR().mark(creator, _CR().read_ledger(folder() / LEDGER), w["mint"])


def _record(w):
    r = w.get("rug")
    if not r or w.get("logged") or not w.get("looked"):
        return
    w["logged"] = True
    if not w.get("creator"):
        return
    _CR().append_ledger(folder() / LEDGER, {
        "creator": w["creator"], "mint": w["mint"], "symbol": w.get("symbol"),
        "when": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(r["ts"])), "ts": r["ts"], "signal": r["signal"],
        "peak_liq": r.get("peak_liq"), "final_liq": r.get("final_liq"), "source": r["source"]})


def _drain_known():
    """Ledger rows for rugged coins whose creator is already known (under _lock)."""
    for w in _coins().values():
        if w.get("rug") and not w.get("logged") and w.get("looked"):
            _record(w)


def process(n=None, now=None):
    """Run queued creator lookups (n at most). Stops, leaving the queue as it is, while Helius is off limits or the day's
    credits are spent; a lookup that fails goes back to the end of the queue. The worker thread calls this; tests call it
    directly. Returns the number of lookups finished."""
    done = 0
    while _q and (n is None or done < n):
        with _lock:
            if not _q:
                break
            kind, k = _q[0]
            w = _coins().get(k)
            if not w or w.get("looked"):
                _q.popleft()
                if w:
                    _record(w)
                    _save()
                continue
        cr = _creators()
        if cr is None:
            with _lock:
                _q.clear()
            break
        if blocked(now) or not _budget(cr):
            break
        with _lock:
            if _q and _q[0] == (kind, k):
                _q.popleft()
        c = cr.try_lookup(w["mint"])
        if c is _CR().MISSING:                           # a 429 or a network error: asked again later
            with _lock:
                _q.append((kind, k))
            break
        with _lock:
            _resolve(w, c)
            _record(w)
            _save()
        done += 1
    return done


def _budget(cr):
    """True while today's Helius credits for lookups are under DAY_CREDITS."""
    h = getattr(cr.fx, "h", None)
    if h is None:
        return True
    day = time.strftime("%Y-%m-%d", time.gmtime())
    if _worker["day"] != day:
        _worker.update(day=day, start_credits=h.credits)
    return h.credits - _worker["start_credits"] < DAY_CREDITS


def _start_worker():
    if not THREAD or not _q or _creators() is None:
        return
    th = _worker["thread"]
    if th is not None and th.is_alive():
        return

    def loop():
        while True:
            try:
                if not process(1):
                    time.sleep(5.0)
            except Exception as e:                       # a lookup error never stops the thread
                log.warning("rug memory: %s", e)
                time.sleep(5.0)
    th = threading.Thread(target=loop, name="rug-creators", daemon=True)
    _worker["thread"] = th
    th.start()


# ---- what others read ---------------------------------------------------------------------------------------------------------

def creator_rugs(key):
    """For shadows: {"pulled", "crash", "rugcheck"} counts of the creator's earlier rugged coins (all 0 = known, none),
    or None (creator unknown or not looked up yet)."""
    try:
        with _lock:
            w = _coins().get(key)
            m = (w or {}).get("mark")
            if m is not None:
                return _CR().counts(m)
            return _CR().counts({}) if w and w.get("looked") and w.get("creator") else None
    except Exception:
        return None


def mark(key):
    """For the Terminal and alerts: {"pulled", "crash", "rugcheck", "badges": [{type, n, tone, text}], "coins": [{mint,
    symbol, type}]} when the creator has at least one earlier rugged coin, else None."""
    try:
        CR = _CR()
        with _lock:
            m = ((_coins().get(key) or {}).get("mark")) or None
        if not CR.any_rug(m):
            return None
        return dict(CR.counts(m), badges=CR.badges(m),
                    coins=[{"mint": c["mint"], "symbol": c.get("symbol") or "", "type": c.get("type")}
                           for c in m.get("coins") or []][:10])
    except Exception:
        return None


def shadow_field(key):
    return {"creator_rugs": creator_rugs(key)}


# ---- the one-time backfill ----------------------------------------------------------------------------------------------------

def _rows(path):
    out = []
    try:
        with open(path, "rb") as fh:
            for ln in fh:
                try:
                    r = json.loads(ln.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(r, dict):
                    out.append(r)
    except OSError:
        pass
    return out


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x else None


def history(data):
    """{key: (symbol, [(ts, liq, px, dead, source)])} of every Solana coin in the desk's tracked history (read-only):
    discoveries (first snapshot), moonshot and migration decisions, shadow entries and exits, and practice closes."""
    m = Path(data) / "accounts" / "meme"
    obs, sym = collections.defaultdict(list), {}

    def add(key, ts, liq, px, dead, src, symbol=None):
        if not isinstance(key, str) or not key.startswith("solana:") or _num(ts) is None:
            return
        obs[key].append((float(ts), _num(liq), _num(px), bool(dead), src))
        if symbol:
            sym.setdefault(key, str(symbol))
    for r in _rows(m / "discoveries.jsonl"):
        add(r.get("key"), r.get("ts"), r.get("liq"), r.get("px"), False, "discoveries.jsonl", r.get("symbol"))
    for r in _rows(m / "moonshots.jsonl"):
        if r.get("event") == "decide":
            add(r.get("key"), r.get("ts"), r.get("liq"), r.get("px"), False, "moonshots.jsonl", r.get("symbol"))
    for r in _rows(m / "migrations.jsonl"):
        if r.get("event") == "decide":
            add(r.get("key"), r.get("ts"), r.get("liq"), r.get("px"), False, "migrations.jsonl", r.get("symbol"))
    for r in _rows(m / "shadows.jsonl"):
        add(r.get("key"), r.get("ts"), (r.get("f") or {}).get("liq"), r.get("px"), False, "shadows.jsonl", r.get("symbol"))
        add(r.get("key"), r.get("exit_ts"), None, r.get("exit_px") if r.get("why") != "rug" else None, r.get("why") == "rug",
            "shadows.jsonl", r.get("symbol"))
    model = read_json(m / "model.json", {}) or {}
    for b in [model.get("account") or {}] + list((model.get("books") or {}).values()):
        for c in b.get("closed") or []:
            add(c.get("key"), c.get("ts"), c.get("liq"), c.get("px"), False, "model.json", c.get("symbol"))
            add(c.get("key"), c.get("exit_ts"), c.get("exit_liq"), c.get("exit_px") if c.get("why") != "rug" else None,
                c.get("why") == "rug", "model.json", c.get("symbol"))
    return {k: (sym.get(k), sorted(v, key=lambda o: o[0])) for k, v in obs.items()}


def rugs_in(series):
    """The first rug in one coin's (ts, liq, px, dead, source) series: {signal, ts, peak_liq, final_liq, source} or None.
    A shadow or practice exit marked "rug" is the scan's own dead-pool test (liquidity under $1,000)."""
    w = {}
    for ts, liq, px, dead, src in series:
        sig = signal(w, liq, px, ts)
        if dead and (w.get("peak_liq") or 0) >= PEAK_LIQ:
            sig = "pulled"
        if sig:
            return {"signal": sig, "ts": ts, "peak_liq": w.get("peak_liq"),
                    "final_liq": liq if liq is not None else None, "source": "backfill:" + src}
    return None


def backfill(data, ledger, lookup, log_=print):
    """One pass over the history: a ledger row for every rugged coin whose creator is found. Returns the report."""
    CR = _CR()
    h = history(data)
    rep = {"coins": len(h), "rugged": 0, "by_signal": collections.Counter(), "creator_known": 0, "creator_unknown": 0,
           "rows_written": 0}
    for i, (k, (symbol, series)) in enumerate(sorted(h.items())):
        r = rugs_in(series)
        if not r:
            continue
        rep["rugged"] += 1
        rep["by_signal"][r["signal"]] += 1
        mint = k.split(":", 1)[1]
        c = lookup(mint)
        if not c:
            rep["creator_unknown"] += 1
            continue
        rep["creator_known"] += 1
        if CR.append_ledger(ledger, {"creator": c, "mint": mint, "symbol": symbol,
                                     "when": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(r["ts"])), "ts": r["ts"],
                                     "signal": r["signal"], "peak_liq": r["peak_liq"], "final_liq": r["final_liq"],
                                     "source": r["source"]}):
            rep["rows_written"] += 1
        if rep["rugged"] % 50 == 0:
            log_("rugged %d, creators %d" % (rep["rugged"], rep["creator_known"]))
    per = collections.Counter(len(v) for v in CR.by_creator(CR.read_ledger(ledger)).values())
    rep["ruggers"] = sum(per.values())
    rep["repeat_ruggers"] = sum(n for k, n in per.items() if k >= 2)
    rep["coins_per_rugger"] = dict(sorted(per.items()))
    rep["by_signal"] = dict(rep["by_signal"])
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m desk.memerug")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backfill")
    b.add_argument("--data", required=True, help="the desk's data folder (read only)")
    b.add_argument("--ledger", required=True, help="the ledger file to write")
    b.add_argument("--report", help="where to write the report (JSON)")
    a = ap.parse_args(argv)
    cr = make_lookup()
    if cr is None:
        raise SystemExit("no creator lookup (Helius key)")
    rep = backfill(a.data, a.ledger, cr.lookup)
    rep["helius_credits"] = cr.fx.h.credits
    text = json.dumps(rep, indent=2)
    if a.report:
        write_json(a.report, rep)                         # temp file + replace
    print(text)


if __name__ == "__main__":
    sys.exit(main())
