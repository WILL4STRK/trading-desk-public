"""CF1: filtered consensus, a paper rule on C1's [COPY NOW] signals (docs/MEME.md section 24). Paper only: no wallet, no
signing key, no order path, and no Helius call.

    python research/copy/cf1.py run        the long-running process (one at a time: an OS lock on cf1.lock)
    python research/copy/cf1.py status     the readout (descriptive only)
    python research/copy/cf1.py look N     a formal look at N = 100, 200, 300 or 400 closed CF1 trades (once each)

Reads, never writes: the C1 follower's calls.jsonl (signals), its state.json (the can't-sell answers), the creator cache
and the desk's rug ledger. Writes only to C:\\Trading\\research\\cf1\\ (CF1_HOME): signals.jsonl (one line per signal:
each filter, the lines that keep it, the entry), closes.jsonl (one line per closed position), both append-only and
atomic (old bytes + one line, temp file, fsync, os.replace); state.json (start time, heartbeat) replaced atomically;
look-N.json once per look. Telegram "[CF1]" entry lines only while the file telegram.on exists in that folder (off by
default; display only, never scoring).
"""
import argparse
import json
import os
import random
import statistics
import sys
import threading
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research.copy import common as C
from research.copy import fastpath as F

HOME = Path(os.environ.get("CF1_HOME", r"C:\Trading\research\cf1"))
DEX = "https://api.dexscreener.com/tokens/v1/solana/%s"
RUGCHECK_SUM = "https://api.rugcheck.xyz/v1/tokens/%s/report/summary"

# section 24, frozen 2026-12-01 (59ca6b4)
CONSENSUS_N = 5                # 24.A: 5 distinct C1 wallets ...
CONSENSUS_WINDOW_S = 600.0     # ... first-buy within 10 minutes (chain time) ...
CONSENSUS_QUIET_S = 86400.0    # ... then quiet on that coin for 24 h (the [COPY NOW] rule, 19.9)
MISSED_AFTER_S = 120.0         # a signal first read later than this is missed in every line
DELAY_S = 3.0                  # the entry read is the first DexScreener read at least this long after the signal
ENTRY_WINDOW_S = 60.0          # no usable read within this long: no entry in any line (no_price)
RETRY_S = 5.0                  # a pending entry whose read had no price is asked again after this long
MIN_AGE_S = 1800.0             # filter 1: the pool is at least 30 minutes old
MIN_LIQ = 5000.0               # filter 5: liquidity at least $5k at the entry read
SIZE = 20.0                    # $20 paper
STOP, TARGET = -0.15, 0.30     # from the entry price, before costs
HOLD_S = 3600.0                # 60-minute time limit
LIQ_DROP = 0.5                 # liquidity under half the entry read's: exit
DEAD_LIQ = C.DEAD_LIQ          # a sample under $1,000: -100 % (section 2)
NO_PRICE_DEAD_S = 600.0        # no price for 10 minutes in a row: -100 %
LIMIT_GRACE_S = 120.0          # no price at the time limit and for 2 minutes after it: -100 %
SAMPLE_S = 20.0                # every open position is read every 20 s
DEX_PER_MIN = 10               # at most 10 DexScreener calls a minute, in all
LOOKS = (100, 200, 300, 400)   # 24.E: at most 4 formal looks
BOOT, SEED = 10000, 24
BOOT_Q = 0.025 / 4             # 24.1: the 0.625th percentile, alpha 0.025 split over the 4 looks (as C1, 19.D)
FILTERS = ("age", "no_seller", "no_rug", "can_sell", "liquidity")
LINES = ("cf1", "unfiltered", "age_only")
SIGNALS, CLOSES, STATE, TG_ON = "signals.jsonl", "closes.jsonl", "state.json", "telegram.on"
DISCLAIMER = "Paper. CF1 (docs/MEME.md section 24). Callers often sell into followers."


# ---- DexScreener ------------------------------------------------------------------------------------------------------------

def dex_read(mints, http=C.http_json, clock=time.time):
    """{mint: {px, liq, created (s), pool, dex, symbol, t}} for the pair with the most liquidity (19.B's choice). One
    call per 30 mints; a failed call leaves its mints out (a missing sample)."""
    out = {}
    ms = [m for m in dict.fromkeys(mints) if C.B58.match(m)]
    for i in range(0, len(ms), 30):
        chunk = ms[i:i + 30]
        try:
            pairs = http(DEX % ",".join(chunk))
        except RuntimeError:
            continue
        t = clock()
        best = {}
        for p in pairs if isinstance(pairs, list) else []:
            base = (p.get("baseToken") or {}).get("address")
            liq = (p.get("liquidity") or {}).get("usd")
            if base in chunk and (base not in best or (liq or 0) > ((best[base].get("liquidity") or {}).get("usd") or 0)):
                best[base] = p
        for m, p in best.items():
            try:
                px = float(p.get("priceUsd") or 0) or None
            except ValueError:
                px = None
            made = p.get("pairCreatedAt")
            out[m] = {"px": px, "liq": (p.get("liquidity") or {}).get("usd"), "created": made / 1000.0 if made else None,
                      "pool": p.get("pairAddress"), "dex": p.get("dexId"),
                      "symbol": (p.get("baseToken") or {}).get("symbol") or m[:6], "t": t}
    return out


def usable(q):
    """24.1: a read with a price but no liquidity figure is no price (no entry read; a missing sample)."""
    return bool(q and q.get("px") and q.get("liq"))


# ---- the rule -----------------------------------------------------------------------------------------------------------------

def net_pct(entry_px, entry_liq, px, liq):
    """Net % of one $20 round trip: buy at entry_px x (1 + 1.75 % + 20 / (liq / 2)), sell at px x (1 - 1.75 % - value /
    (liq / 2)) with value = $20 x px / entry_px, floored at 0 (24.D)."""
    buy = C.buy_fill(entry_px, entry_liq, SIZE)
    sell = C.sell_fill(px, liq, SIZE * px / entry_px)
    return round((sell / buy - 1) * 100, 4)


def exit_on(pos, q, now):
    """(why, px, liq) when this sample closes the position, else None. Updates pos["miss_since"]. Order (24.D): dead
    pool, liquidity drop, stop, target, time."""
    t_lim = pos["t_entry"] + HOLD_S
    if not usable(q):
        pos["miss_since"] = pos.get("miss_since") or now
        if now - pos["miss_since"] >= NO_PRICE_DEAD_S or now >= t_lim + LIMIT_GRACE_S:
            return ("dead", None, None)
        return None
    pos["miss_since"] = None
    px, liq = q["px"], q["liq"]
    r = px / pos["entry_px"] - 1
    if liq < DEAD_LIQ:
        return ("dead", px, liq)
    if liq < pos["entry_liq"] * LIQ_DROP:
        return ("liquidity", px, liq)
    if r <= STOP:
        return ("stop", px, liq)
    if r >= TARGET:
        return ("target", px, liq)
    if now >= t_lim:
        return ("time", px, liq)
    return None


def judge(sig, q, rugs, mint_check, http=C.http_json):
    """The five filters at the entry read (24.B): {name: {"pass", ...why}}. rugs(mint) -> the rug-ledger mark from local
    files (None: creator not cached); mint_check(mint) -> the follower's cached can't-sell reasons (None: none)."""
    from research.copy import creators as CR
    mint, out = sig["mint"], {}
    age = sig["t_signal"] - q["created"] if q.get("created") else None
    out["age"] = {"pass": age is not None and age >= MIN_AGE_S, "age_s": None if age is None else round(age, 1)}
    out["no_seller"] = {"pass": not sig["sellers"], "sellers": sig["sellers"]}
    mark = None
    try:
        mark = rugs(mint) if rugs else None
    except Exception:
        mark = None
    if mark is not None:
        out["no_rug"] = {"pass": not CR.any_rug(mark), "src": "ledger", "counts": CR.counts(mark)}
    else:
        known = [c for c in sig.get("member_rugs") or [] if isinstance(c, dict)]
        if known:
            out["no_rug"] = {"pass": not any(CR.any_rug(c) for c in known), "src": "calls", "counts": known}
        else:
            out["no_rug"] = {"pass": True, "src": "unknown", "counts": None}
    why, src = None, "unknown"
    try:
        why = mint_check(mint)
    except Exception:
        why = None
    if why is not None:
        src = "follower"
    else:
        try:
            why = C.rugcheck_blocks(http(RUGCHECK_SUM % mint))
        except RuntimeError:
            why = None
        if why is not None:
            src = "rugcheck"
    out["can_sell"] = {"pass": why == [], "src": src, "why": why}
    out["liquidity"] = {"pass": q["liq"] >= MIN_LIQ, "liq": q["liq"]}
    return out


def lines_of(filters):
    return {"cf1": all(filters[f]["pass"] for f in FILTERS), "unfiltered": True, "age_only": filters["age"]["pass"]}


def follower_checks(path):
    """mint_check(mint) from the follower's state.json (read only, re-read when it changes): its cached reasons or None."""
    memo = {"mtime": None, "checks": {}}

    def check(mint):
        try:
            m = Path(path).stat().st_mtime_ns
        except OSError:
            return None
        if m != memo["mtime"]:
            try:
                memo.update(mtime=m, checks=json.loads(C.read_shared(path).decode("utf-8") or "{}").get("mint_checks") or {})
            except (ValueError, UnicodeDecodeError, OSError, AttributeError):
                return None
        why = (memo["checks"].get(mint) or {}).get("why")
        return list(why) if isinstance(why, list) else None
    return check


class Engine:
    """Signals from calls.jsonl, entries, 20 s samples and exits. clock and http are injectable (tests)."""

    def __init__(self, home=HOME, calls=None, follow_state=None, http=C.http_json, clock=time.time, rugs=None,
                 mint_check=None, log=print, pace=None):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.calls = Path(calls or (C.HOME / "calls.jsonl"))
        self.http, self.clock, self.log = http, clock, log
        self.rugs = rugs
        self.mint_check = mint_check or follower_checks(follow_state or (C.HOME / "state.json"))
        self.pace = pace or C.Pacer(DEX_PER_MIN, 60.0)
        st = self._state()
        self.start = st.get("start") or self.clock()      # 24.A: fixed at the first start, kept across restarts
        self.consensus = F.Consensus(CONSENSUS_N, CONSENSUS_WINDOW_S, CONSENSUS_QUIET_S)
        self.sellers = {}                                  # mint -> C1 tags with a SELL call so far (file order)
        self.offset = 0
        self.pending = {}                                  # signal id -> signal waiting for its entry read
        sigs = F.read_rows(self.home / SIGNALS)
        self.sig_ids = {s["id"] for s in sigs}
        closed = {c["sig"] for c in F.read_rows(self.home / CLOSES)}
        self.open = {s["id"]: self._pos(s) for s in sigs if s.get("status") == "entered" and s["id"] not in closed}
        self.last_sample = 0.0
        self.tg = None
        self.save()

    def _state(self):
        try:
            return json.loads((self.home / STATE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self):
        C.atomic_write(self.home / STATE, json.dumps({"start": self.start, "heartbeat": self.clock(), "open": len(self.open),
                                                       "pending": len(self.pending), "pid": os.getpid()}))

    @staticmethod
    def _pos(sig):
        e = sig["entry"]
        return {"sig": sig["id"], "mint": sig["mint"], "symbol": sig.get("symbol"), "lines": sig["lines"],
                "t_entry": e["t"], "entry_px": e["px"], "entry_liq": e["liq"], "miss_since": None}

    # -- calls.jsonl, in file order
    def poll_calls(self, now=None):
        now = self.clock() if now is None else now
        try:
            raw = C.read_shared(self.calls)
        except OSError:
            return
        if len(raw) < self.offset:                         # never expected (append-only): start the memory again
            self.log("calls.jsonl shrank; rebuilding the consensus memory")
            self.consensus = F.Consensus(CONSENSUS_N, CONSENSUS_WINDOW_S, CONSENSUS_QUIET_S)
            self.sellers, self.offset = {}, 0
        end = raw.rfind(b"\n") + 1
        for ln in raw[self.offset:end].splitlines():
            try:
                row = json.loads(ln)
            except ValueError:
                continue
            if isinstance(row, dict):
                self.feed(row, now)
        self.offset = max(self.offset, end)

    def feed(self, row, now):
        mint, tag = row.get("mint"), row.get("tag")
        if row.get("arm") != "C1" or not mint or not tag:
            return
        if row.get("side") == "sell":
            self.sellers.setdefault(mint, set()).add(tag)
            return
        if row.get("side") != "buy" or not row.get("first_buy"):
            return
        t = row.get("t_chain") or row.get("t_push")
        if t is None:
            return
        members = self.consensus.add(mint, tag, t, row)
        if members:
            self.on_signal(members, row, now)

    def on_signal(self, members, row, now):
        sid = "cf1:%s:%d" % (row["mint"], int(members[-1][0]))
        t_sig = row.get("t_push")
        if sid in self.sig_ids or t_sig is None or t_sig < self.start:
            return                                         # done already, or history before the start (never traded)
        tags = [m[1] for m in members]
        sig = {"id": sid, "mint": row["mint"], "symbol": row.get("symbol"), "tags": tags,
               "calls": [(m[2] or {}).get("id") for m in members], "t_chain": members[-1][0], "t_signal": t_sig,
               "t_seen": now, "sellers": sorted(set(tags) & self.sellers.get(row["mint"], set())),
               "member_rugs": [(m[2] or {}).get("creator_rugs") for m in members]}
        if now - t_sig > MISSED_AFTER_S:
            self.write_signal(dict(sig, status="missed"))
            return
        sig["next_try"] = t_sig + DELAY_S
        self.pending[sid] = sig

    def write_signal(self, sig):
        sig = {k: v for k, v in sig.items() if k != "next_try"}
        F.append_atomic(self.home / SIGNALS, sig)
        self.sig_ids.add(sig["id"])
        return sig

    # -- one DexScreener round: samples for open positions, then entry reads
    def step(self, now=None):
        now = self.clock() if now is None else now
        due = [s for s in self.pending.values() if now >= s["next_try"]]
        sample = bool(self.open) and now - self.last_sample >= SAMPLE_S
        if not due and not sample:
            return False
        held = list(self.open)
        self.pace.wait()
        q = dex_read([s["mint"] for s in due] + [self.open[k]["mint"] for k in held], self.http, self.clock)
        t = self.clock()
        if held:
            self.last_sample = t
        for k in held:
            pos = self.open[k]
            hit = exit_on(pos, q.get(pos["mint"]), t)
            if hit:
                self.close(pos, hit, t)
        for s in due:
            self.try_entry(s, q.get(s["mint"]), t)
        return True

    def try_entry(self, sig, q, t):
        if not usable(q):
            if t - sig["t_signal"] >= ENTRY_WINDOW_S:
                self.pending.pop(sig["id"], None)
                self.write_signal(dict(sig, status="no_price"))
            else:
                sig["next_try"] = t + RETRY_S
            return
        self.pending.pop(sig["id"], None)
        filters = judge(sig, q, self.rugs, self.mint_check, self.http)
        lines = lines_of(filters)
        first_fail = next((f for f in FILTERS if not filters[f]["pass"]), None)
        sig = self.write_signal(dict(sig, status="entered", symbol=q.get("symbol") or sig.get("symbol"),
                                     filters=filters, lines=lines, first_fail=first_fail,
                                     entry={"px": q["px"], "liq": q["liq"], "created": q.get("created"),
                                            "pool": q.get("pool"), "dex": q.get("dex"), "t": q["t"],
                                            "fill": C.buy_fill(q["px"], q["liq"], SIZE)}))
        self.open[sig["id"]] = self._pos(sig)
        if lines["cf1"]:
            self.telegram(sig)

    def close(self, pos, hit, t):
        why, px, liq = hit
        net = -100.0 if why == "dead" else net_pct(pos["entry_px"], pos["entry_liq"], px, liq)
        F.append_atomic(self.home / CLOSES, {
            "id": "close:" + pos["sig"], "sig": pos["sig"], "mint": pos["mint"], "symbol": pos.get("symbol"),
            "lines": pos["lines"], "t_entry": pos["t_entry"], "t_exit": t, "held_s": round(t - pos["t_entry"], 1),
            "why": why, "px": px, "liq": liq, "entry_px": pos["entry_px"], "entry_liq": pos["entry_liq"], "net_pct": net})
        self.open.pop(pos["sig"], None)

    # -- Telegram: off unless telegram.on exists (display only)
    def telegram(self, sig):
        if not (self.home / TG_ON).exists():
            return
        if self.tg is None:
            self.tg = F.Telegram.load(self.log) or False
            if self.tg:
                threading.Thread(target=self.tg.worker, args=(threading.Event(),), daemon=True).start()
        if not self.tg:
            return
        e = sig["entry"]
        text = "[CF1] BUY %s · %s · %s · %d wallets · $%d paper\nhttps://dexscreener.com/solana/%s\n%s" % (
            sig.get("symbol") or sig["mint"][:6], F._usd(e["px"]), F._liq(e["liq"]), len(sig["tags"]), SIZE, sig["mint"],
            DISCLAIMER)
        self.tg("[CF1]", text)


# ---- readout and looks --------------------------------------------------------------------------------------------------------

def stats(trades):
    """{n, coins, mean, median, win_pct, mean_no_best3, slices: [mean or None] x 4, slices_pos} of [{t, mint, net}]."""
    xs = [x["net"] for x in trades]
    if not xs:
        return {"n": 0, "coins": 0, "mean": None, "median": None, "win_pct": None, "mean_no_best3": None,
                "slices": [None] * 4, "slices_pos": 0}
    rest = sorted(xs)[:-3]
    lo, hi = min(x["t"] for x in trades), max(x["t"] for x in trades)
    w = (hi - lo) / 4.0
    sl = [[] for _ in range(4)]
    for x in trades:
        sl[min(3, int((x["t"] - lo) / w)) if w > 0 else 0].append(x["net"])
    means = [round(statistics.mean(s), 4) if s else None for s in sl]
    return {"n": len(xs), "coins": len({x["mint"] for x in trades}), "mean": round(statistics.mean(xs), 4),
            "median": round(statistics.median(xs), 4), "win_pct": round(100.0 * sum(1 for x in xs if x > 0) / len(xs), 1),
            "mean_no_best3": round(statistics.mean(rest), 4) if rest else None,
            "slices": means, "slices_pos": sum(1 for m in means if m is not None and m > 0)}


def trades_of(closes, line):
    return sorted(({"t": c["t_entry"], "mint": c["mint"], "net": c["net_pct"]} for c in closes
                   if (c.get("lines") or {}).get(line)), key=lambda x: x["t"])


def summary(signals, closes):
    """The descriptive readout: signal counts, how many each filter removed and why, and each line's closed trades."""
    ent = [s for s in signals if s.get("status") == "entered"]
    out = {"signals": len(signals), "missed": sum(1 for s in signals if s.get("status") == "missed"),
           "no_price": sum(1 for s in signals if s.get("status") == "no_price"), "entered": len(ent),
           "removed": {f: sum(1 for s in ent if not s["filters"][f]["pass"]) for f in FILTERS},
           "first_fail": {f: sum(1 for s in ent if s.get("first_fail") == f) for f in FILTERS},
           "why": {"can_sell_blocked": sum(1 for s in ent if s["filters"]["can_sell"]["why"]),
                   "can_sell_unknown": sum(1 for s in ent if s["filters"]["can_sell"]["why"] is None),
                   "creator_unknown": sum(1 for s in ent if s["filters"]["no_rug"]["src"] == "unknown"),
                   "no_pool_age": sum(1 for s in ent if s["filters"]["age"]["age_s"] is None)},
           "kept": {ln: sum(1 for s in ent if s["lines"][ln]) for ln in LINES},
           "lines": {ln: stats(trades_of(closes, ln)) for ln in LINES}}
    out["open"] = out["entered"] - len({c["sig"] for c in closes})
    return out


def bootstrap_lo(cf1, base, n=BOOT, seed=SEED, q=BOOT_Q):
    """The q quantile of mean(cf1) - mean(base) over whole-coin resamples (24.E item 5, 24.1). A draw with no CF1 trade counts
    as -inf (never a pass)."""
    by = {}
    for x in base:
        by.setdefault(x["mint"], [[], []])[1].append(x["net"])
    for x in cf1:
        by.setdefault(x["mint"], [[], []])[0].append(x["net"])
    coins = sorted(by)
    rng, gains = random.Random(seed), []
    for _ in range(n):
        a, b = [], []
        for c in (coins[rng.randrange(len(coins))] for _ in coins):
            a += by[c][0]
            b += by[c][1]
        gains.append(statistics.mean(a) - statistics.mean(b) if a and b else float("-inf"))
    gains.sort()
    return gains[int(q * n)]


def look(home, n, closes=None, signals=None):
    """Formal look at the first n closed CF1 trades by entry time (24.E). Writes look-n.json once; refuses a repeat, an n
    outside LOOKS, too few trades, or an entered signal up to the n-th CF1 entry that is still open."""
    home = Path(home)
    if n not in LOOKS:
        raise SystemExit("looks are only at %s" % (LOOKS,))
    path = home / ("look-%d.json" % n)
    if path.exists():
        raise SystemExit("%s exists: each look runs once" % path.name)
    closes = F.read_rows(home / CLOSES) if closes is None else closes
    signals = F.read_rows(home / SIGNALS) if signals is None else signals
    cf = trades_of(closes, "cf1")
    if len(cf) < n:
        raise SystemExit("only %d closed CF1 trades; the look is at %d" % (len(cf), n))
    cf = cf[:n]
    t_last = cf[-1]["t"]
    closed = {c["sig"] for c in closes}
    if any(s.get("status") == "entered" and s["entry"]["t"] <= t_last and s["id"] not in closed for s in signals):
        raise SystemExit("a signal entered by the %d-th CF1 entry is still open; look again when it closes" % n)
    base = [x for x in trades_of(closes, "unfiltered") if x["t"] <= t_last]
    age = [x for x in trades_of(closes, "age_only") if x["t"] <= t_last]
    s, a = stats(cf), stats(base)
    lo = bootstrap_lo(cf, base)
    checks = {"n_100_coins_50": s["n"] >= 100 and s["coins"] >= 50,
              "mean_and_median_above_0": s["mean"] > 0 and s["median"] > 0,
              "mean_without_best3_above_0": s["mean_no_best3"] is not None and s["mean_no_best3"] > 0,
              "slices_3_of_4": s["slices_pos"] >= 3,
              "beats_unfiltered_lo_above_0": lo > 0}
    rec = {"look": n, "t": time.time(), "t_last_entry": t_last, "cf1": s, "unfiltered": a, "age_only": stats(age),
           "gain_lo_q": BOOT_Q, "gain_lo": None if lo == float("-inf") else round(lo, 4), "checks": checks, "pass": all(checks.values()),
           "final": n == LOOKS[-1]}
    with open(path, "x", encoding="utf-8") as f:          # "x": a second run cannot overwrite the first
        json.dump(rec, f, indent=1)
    return rec


# ---- the process ------------------------------------------------------------------------------------------------------------

def take_lock(home):
    import msvcrt
    p = Path(home) / "cf1.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a+")
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        raise SystemExit("another cf1.py holds %s" % p)
    C.atomic_write(Path(home) / "cf1.pid", str(os.getpid()))
    return f


def refuse_live_folder():
    live = (Path.home() / "trading-desk").resolve()
    if C.HERE == live or live in C.HERE.parents:
        raise SystemExit("cf1.py never runs from the live desk folder")


def run(home=HOME):
    from research.copy import creators as CR
    refuse_live_folder()
    lock = take_lock(home)
    log = lambda m: print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), C.mask(m)), flush=True)
    marks = CR.call_marks(CR.Creators(None), CR.LEDGER)     # local files only: the creator cache and the rug ledger
    eng = Engine(home, rugs=lambda m: marks(m, True), log=log)
    log("cf1: start %s, %d open; reading %s" % (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(eng.start)), len(eng.open),
                                                eng.calls))
    beat = 0.0
    try:
        while True:
            try:
                eng.poll_calls()
                eng.step()
            except Exception as e:                         # one bad round never stops the process
                log("cf1 round: %s" % C.mask(e))
            if time.time() - beat >= 10:
                eng.save()
                beat = time.time()
            time.sleep(1.0)
    finally:
        lock.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("status")
    lk = sub.add_parser("look")
    lk.add_argument("n", type=int)
    a = ap.parse_args(argv)
    if a.cmd == "run":
        return run()
    if a.cmd == "status":
        print(json.dumps(summary(F.read_rows(HOME / SIGNALS), F.read_rows(HOME / CLOSES)), indent=1))
    else:
        print(json.dumps(look(HOME, a.n), indent=1))


if __name__ == "__main__":
    main()
