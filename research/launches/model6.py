"""Model 6 fills and exits (docs/MEME.md section 13.1). Paper; no wallet, no order.

Reads the locked split from C:\\Trading\\launches\\holdout-split.lock (read-only, never rewritten). The default run is
DEV: it refuses to price any launch created at or after the lock's split_epoch. `--holdout` prices only launches created
in [split_epoch, window_end_epoch), with fill reading B, and runs once: it first creates `model6-holdout.started`
exclusively and refuses to start if that marker or `model6-holdout.json` exists (13.1: the holdout is looked at once).

Rules (13.1, verbatim intent):
  L1 (minute 5): buyers5 >= 30, creator_sold false, top1_share <= 0.15, net_inflow >= 5 SOL, rugcheck2 ok and no
     `danger` risk. C0: every eligible coin at minute 5.
  L2 (minute 10): L1 held at minute 5, curve_progress >= 0.5 at minute 10, creator_sold still false. C0-10: every
     eligible coin at minute 10.
Fills: exact constant-product curve math on the coin's own state (vS, vT read per trade, so mayhem parameters are the
  coin's own), 1.25 % fee per side, $5 per trade (SOL/USD hourly open). Fill state (13.2): reading B, the official one,
  is the curve state at decision + 3 s (last recorded state at or before then; the launch record's state if no trade yet).
  Reading A, for the record only (--fill A): the first trade stamped at least 3 s after the decision.
  After migration: first PumpSwap trade price (open of the pool's first 1-minute candle, GeckoTerminal) at 1.25 %.
Exits (primary): first of -30 % stop on curve spot vs entry spot; migration (curve complete; sell at the first PumpSwap
  trade); minute 60 after creation. No trade in the last 10 minutes: last trade price minus 10 %. No trade after
  entry: -100 %. Secondary (reported only): 25 % trail from the peak; hold (no stop).
Exclusions (rule and control alike): window overlaps a gap > 5 min; non-SOL quote; unreadable curve parameters.

Usage: py -3.13 -X utf8 research/launches/model6.py [--offline] [--fill A|B] [--holdout]
  --offline: no GeckoTerminal calls; PumpSwap prices come from the cache only (missing = reported unpriced).
"""
import bisect
import glob
import json
import os
import statistics
import sys
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

D = Path(os.environ.get("LAUNCH_DIR", r"C:\Trading\launches"))
OUT = Path(os.environ.get("M6_OUT", r"C:\Trading\research\launches-m6"))
LOCK = D / "holdout-split.lock"
PILOT_START = 1795242095.579
SOL = "11111111111111111111111111111111"

WINDOW_S = 3600
FEE = 0.0125
USD = 5.0
FILL_DELAY_S = 3
STOP = -0.30
TRAIL = 0.25
STALE_S = 600
STALE_HAIRCUT = 0.10
INITIAL_RT = 793_100_000_000_000  # real token reserves at creation (vT - rT = 279.9e12 on every coin, verified)

# rule thresholds (13.1)
BUYERS5 = 30
TOP1 = 0.15
INFLOW_SOL = 5.0
PROGRESS = 0.5

UA = {"User-Agent": "research-client/1.0", "Accept": "application/json"}
GT_GAP_S = 30.0  # at most 2 GeckoTerminal calls per minute (the desk shares the IP and the GT budget)


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def parse_iso(s):
    s = s.rstrip("Z")
    fmt = "%Y-%m-%d %H:%M:%S.%f" if "." in s else "%Y-%m-%d %H:%M:%S"
    return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc).timestamp()


def rows(pattern):
    for f in sorted(glob.glob(str(D / pattern))):
        with open(f, "rb") as fh:
            for line in fh:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue


# ---------- curve math ----------

def spot(vs, vt):
    return vs / vt  # lamports per raw token


def buy(vs, vt, sol_gross):
    x = sol_gross / (1 + FEE)
    return vt * x / (vs + x)


def sell(vs, vt, tokens):
    return vs * tokens / (vt + tokens) * (1 - FEE)


# ---------- features ----------

def features(trades, creator, t_dec):
    """trades: list of dicts sorted by t. Uses only rows with t <= t_dec."""
    buyers = set()
    buy_vol = defaultdict(float)
    inflow = 0.0
    creator_sold = False
    last = None
    for r in trades:
        if r["t"] > t_dec:
            break
        last = r
        sol = r["sol"] / 1e9
        if r["is_buy"]:
            inflow += sol
            buy_vol[r["trader"]] += sol
            if r["trader"] != creator:
                buyers.add(r["trader"])
        else:
            inflow -= sol
            if r["trader"] == creator:
                creator_sold = True
    total = sum(buy_vol.values())
    return {
        "buyers": len(buyers),
        "creator_sold": creator_sold,
        "top1_share": (max(buy_vol.values()) / total) if total > 0 else None,
        "net_inflow": inflow,
        "curve_progress": (1 - last["rT"] / INITIAL_RT) if last else None,
    }


def rug_ok(rc, t_dec):
    """minute-2 RugCheck stamped at or before the decision, status ok, no `danger` risk."""
    if not rc or rc["t"] > t_dec or rc.get("status") != "ok" or not rc.get("summary"):
        return False
    return not any((k.get("level") or "").lower() == "danger" for k in rc["summary"].get("risks") or [])


def l1(f, rc, t_dec):
    return (f["buyers"] >= BUYERS5 and not f["creator_sold"] and f["top1_share"] is not None
            and f["top1_share"] <= TOP1 and f["net_inflow"] >= INFLOW_SOL and rug_ok(rc, t_dec))


# ---------- one position ----------

def simulate(trades, t0, t_dec, sol_gross, complete_t, swap_price, mode="primary", fill="B", launch_state=None):
    """Return (net_return, exit_kind) or (None, reason) when there is no fill / no price.

    trades sorted by t. complete_t: time the curve completed (None if not inside the window). swap_price: SOL per raw
    token of the first PumpSwap trade (None if unknown). mode: primary | trail | hold. fill: B (13.2, official) or A.
    launch_state: (vS, vT, rT) from the launch record, used by reading B when no trade is recorded by decision + 3 s.
    """
    t_end = t0 + WINDOW_S
    ts = [r["t"] for r in trades]
    t_fill = t_dec + FILL_DELAY_S
    if complete_t is not None and complete_t <= t_dec + FILL_DELAY_S:
        # curve already complete: the first state after the decision is a PumpSwap one
        return None, "entry_after_migration"  # no curve state; counted, not priced (see PR notes)
    if fill == "A":
        i = bisect.bisect_left(ts, t_fill)
        if i >= len(trades) or trades[i]["t"] >= t_end:
            return None, "no_state_after_decision"
        e = trades[i]
        rest = trades[i + 1:]
    else:
        j = bisect.bisect_right(ts, t_fill)  # trades[:j] are stamped at or before decision + 3 s
        if j > 0:
            e = trades[j - 1]
        elif launch_state is not None:
            e = {"vS": launch_state[0], "vT": launch_state[1], "rT": launch_state[2]}
        else:
            return None, "no_state_at_decision"
        rest = trades[j:]
    if e["rT"] <= 0:
        return None, "entry_after_migration"
    tokens = buy(e["vS"], e["vT"], sol_gross)
    p_in = spot(e["vS"], e["vT"])
    peak = p_in
    last = None
    for r in rest:
        if r["t"] >= t_end:
            break
        if complete_t is not None and r["t"] > complete_t:
            break
        last = r
        p = spot(r["vS"], r["vT"])
        peak = max(peak, p)
        if mode == "primary" and p <= p_in * (1 + STOP):
            return sell(r["vS"], r["vT"], tokens) / sol_gross - 1, "stop"
        if mode == "trail" and p <= peak * (1 - TRAIL):
            return sell(r["vS"], r["vT"], tokens) / sol_gross - 1, "trail"
        if r["rT"] <= 0:
            break  # this trade completed the curve
    if complete_t is not None and complete_t < t_end:
        if swap_price is None:
            return None, "migration_unpriced"
        return tokens * swap_price * (1 - FEE) / sol_gross - 1, "migration"
    if last is None:
        return -1.0, "no_trade_after_entry"
    if last["t"] < t_end - STALE_S:
        return tokens * spot(last["vS"], last["vT"]) * (1 - STALE_HAIRCUT) * (1 - FEE) / sol_gross - 1, "stale"
    return sell(last["vS"], last["vT"], tokens) / sol_gross - 1, "minute60"


# ---------- external prices (dev only, cached) ----------

def write_atomic(path, text):
    """Temp file + os.replace: a crash never leaves a torn output file."""
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def _get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


class Prices:
    def __init__(self, offline):
        self.offline = offline
        OUT.mkdir(parents=True, exist_ok=True)
        self.path = OUT / "price-cache.json"
        self.c = json.loads(self.path.read_text()) if self.path.exists() else {"solusd": {}, "swap": {}}
        self._gt_last = 0.0

    def save(self):
        write_atomic(self.path, json.dumps(self.c, indent=0))  # a crash never leaves a torn cache

    def solusd(self, t):
        h = str(int(t // 3600 * 3600))
        if h not in self.c["solusd"]:
            a = int(t // 3600 * 3600) - 3600 * 100
            b = int(t // 3600 * 3600) + 3600 * 200
            for row in _get("https://api.exchange.coinbase.com/products/SOL-USD/candles?granularity=3600&start=%s&end=%s"
                            % (iso(a).replace(" ", "T"), iso(b).replace(" ", "T"))):
                self.c["solusd"][str(int(row[0]))] = row[3]  # [time, low, high, open, close, volume]
            self.save()
        return self.c["solusd"].get(h)

    def _gt(self, url):
        wait = GT_GAP_S - (time.time() - self._gt_last)
        if wait > 0:
            time.sleep(wait)
        self._gt_last = time.time()
        return _get(url)

    def swap(self, mint, t_complete):
        """SOL per raw token of the first PumpSwap trade after the curve completed (first 1-min candle's open)."""
        if mint in self.c["swap"]:
            v = self.c["swap"][mint]
            return v.get("price") if isinstance(v, dict) else None
        if self.offline:
            return None
        rec = {"t_complete": t_complete}
        try:
            pools = self._gt("https://api.geckoterminal.com/api/v2/networks/solana/tokens/%s/pools" % mint)["data"]
            pool = None
            for p in pools:
                if p["attributes"].get("pool_created_at"):
                    ct = parse_iso(p["attributes"]["pool_created_at"].replace("T", " "))
                    if abs(ct - t_complete) < 900 and p["relationships"]["dex"]["data"]["id"] == "pumpswap":
                        pool = p["attributes"]["address"]
                        break
            rec["pool"] = pool
            if pool:
                u = ("https://api.geckoterminal.com/api/v2/networks/solana/pools/%s/ohlcv/minute?aggregate=1"
                     "&before_timestamp=%d&limit=30&currency=token" % (pool, int(t_complete) + 1800))
                lst = sorted(self._gt(u)["data"]["attributes"]["ohlcv_list"])
                lst = [c for c in lst if c[0] + 60 > t_complete]
                if lst:
                    rec["candle_t"] = lst[0][0]
                    rec["open_sol_per_token"] = lst[0][1]
                    rec["price"] = lst[0][1] * 1e9 / 1e6  # SOL/UI token -> lamports per raw token
        except Exception as ex:  # recorded, never retried silently
            rec["error"] = repr(ex)[:200]
        self.c["swap"][mint] = rec
        self.save()
        return rec.get("price")


# ---------- stats ----------

def stats(xs_t, span=None):
    """xs_t: list of (creation_t, return). span=(a, b): folds are 4 equal time slices of [a, b) by creation time (the
    holdout run, 13.1 "equal time folds"); without it, 4 equal-count chunks (the dev report, unchanged)."""
    if not xs_t:
        return {"n": 0}
    xs_t = sorted(xs_t)
    xs = [r for _, r in xs_t]
    srt = sorted(xs, reverse=True)

    def m(v):
        return round(statistics.fmean(v), 5) if v else None

    k = len(xs_t)
    if span:
        a, b = span
        folds = [[] for _ in range(4)]
        for t, r in xs_t:
            folds[min(3, max(0, int((t - a) / (b - a) * 4)))].append(r)
    else:
        folds = [xs[j * k // 4:(j + 1) * k // 4] for j in range(4)]
    return {
        "n": k,
        "mean": m(xs),
        "median": round(statistics.median(xs), 5),
        "mean_ex_best3": m(srt[3:]),
        "mean_ex_best10": m(srt[10:]),
        "fold_means": [m(f) for f in folds],
        "fold_n": [len(f) for f in folds],
        "folds_positive": sum(1 for f in folds if f and statistics.fmean(f) > 0),
        "win_rate": round(sum(1 for x in xs if x > 0) / k, 4),
    }


def pass_bar(arm, control):
    """13.1 pass bar (with section 5's) on the holdout, whole universe only. One decision per coin, so trades = distinct
    tokens. Fewer than 100 trades is "inconclusive", not a fail."""
    a, c = arm["all"], control["all"]
    n = a.get("n", 0)
    checks = {
        "trades_ge_100": n >= 100,
        "distinct_tokens_ge_50": n >= 50,
        "mean_gt_0": bool(n) and a["mean"] > 0,
        "median_gt_0": bool(n) and a["median"] > 0,
        "mean_ex_best3_gt_0": a.get("mean_ex_best3") is not None and a["mean_ex_best3"] > 0,
        "mean_ex_best10_gt_0": a.get("mean_ex_best10") is not None and a["mean_ex_best10"] > 0,
        "folds_positive_ge_3": bool(n) and a["folds_positive"] >= 3,
        "ge_10_trades_each_slice": bool(n) and min(a["fold_n"]) >= 10,
        "beats_control_mean": bool(n) and bool(c.get("n")) and a["mean"] > c["mean"],
    }
    if n < 100:
        verdict = "inconclusive (fewer than 100 trades)"
    else:
        verdict = "pass" if all(checks.values()) else "fail"
    return {"checks": checks, "verdict": verdict}


# ---------- main ----------

HOLDOUT_OUT = "model6-holdout.json"
HOLDOUT_MARK = "model6-holdout.started"


def main(offline=False, fill="B", side="dev"):
    with open(LOCK, "rb") as fh:  # read-only
        lock = json.loads(fh.read())
    split = float(lock["split_epoch"])
    if side == "holdout":
        if fill != "B":
            sys.exit("the holdout is read with fill reading B only (13.2)")
        lo, hi = split, float(lock["window_end_epoch"])
        OUT.mkdir(parents=True, exist_ok=True)
        if (OUT / HOLDOUT_OUT).exists():
            sys.exit("holdout already read (%s exists); 13.1 allows one look" % HOLDOUT_OUT)
        try:  # exclusive: a second start refuses, even after a crash
            os.close(os.open(OUT / HOLDOUT_MARK, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            sys.exit("holdout run already started once (%s exists); not re-run without the owner" % HOLDOUT_MARK)
    else:
        lo, hi = PILOT_START, split
    big = [(parse_iso(g["from"]), parse_iso(g["to"])) for g in lock["gaps_over_5min"]]

    def interrupted(t):
        return any(a - WINDOW_S <= t <= b for a, b in big)

    funnel = defaultdict(int)
    coins = {}
    for r in rows("launches-*.jsonl"):
        if r.get("event") != "launch":
            continue
        t = r["t_recv"]
        if t < lo or t >= hi:
            continue
        if r.get("pool") != "pump" or not r.get("sampled"):
            continue
        funnel["sampled"] += 1
        if interrupted(t):
            funnel["x_window_interrupted"] += 1
            continue
        ls = None
        if r.get("v_sol") and r.get("v_tokens"):
            vs0, vt0 = int(round(r["v_sol"] * 1e9)), int(round(r["v_tokens"] * 1e6))
            ls = (vs0, vt0, vt0 - (1_073_000_000_000_000 - INITIAL_RT))
        coins[r["mint"]] = {"t0": t, "creator": r.get("creator"), "mayhem": bool(r.get("is_mayhem")), "trades": [],
                            "launch_state": ls}
    if side == "holdout":
        assert all(split <= c["t0"] < hi for c in coins.values()), "dev launch reached the holdout run"
    else:
        assert all(c["t0"] < split for c in coins.values()), "holdout launch reached the dev run"
    span = (lo, hi) if side == "holdout" else None

    for r in rows("trades-*.jsonl"):
        c = coins.get(r.get("mint"))
        if c is None or r["t"] >= c["t0"] + WINDOW_S + 60:
            continue
        c["trades"].append({k: r.get(k) for k in ("t", "is_buy", "sol", "trader", "vS", "vT", "rT", "quote_mint", "mayhem")})
    complete = {}
    for e in rows("events-*.jsonl"):
        if e.get("event") == "curve_complete" and e.get("mint") in coins:
            complete.setdefault(e["mint"], e["t"])
    rc2 = {}
    for r in rows("rugcheck-*.jsonl"):
        if r.get("minute") == 2 and r.get("mint") in coins:
            rc2.setdefault(r["mint"], r)

    eligible = {}
    for m, c in coins.items():
        tr = sorted(c["trades"], key=lambda r: r["t"])
        if not tr:
            funnel["x_parameters_unknown_no_trades"] += 1  # 13 item 5: nothing to fix the curve from
            continue
        if any(r["quote_mint"] not in (None, SOL) for r in tr):
            funnel["x_non_sol_quote"] += 1
            continue
        if any(not isinstance(r[k], int) or r[k] <= 0 for r in tr for k in ("vS", "vT")) or any(
                not isinstance(r["rT"], int) or r["rT"] < 0 for r in tr):
            funnel["x_parameters_unknown"] += 1
            continue
        c["trades"] = tr
        c["mayhem"] = c["mayhem"] or any(r["mayhem"] for r in tr)
        ct = complete.get(m)
        c["complete_t"] = ct if ct is not None and ct < c["t0"] + WINDOW_S else None
        eligible[m] = c
    funnel["eligible"] = len(eligible)

    px = Prices(offline)
    arms = {"L1": [], "C0": [], "L2": [], "C0-10": []}
    secondary = {mode: {a: [] for a in arms} for mode in ("trail", "hold")}
    reasons = {a: defaultdict(int) for a in arms}
    kinds = {a: defaultdict(int) for a in arms}
    for m, c in sorted(eligible.items(), key=lambda kv: kv[1]["t0"]):
        t0, tr = c["t0"], c["trades"]
        f5 = features(tr, c["creator"], t0 + 300)
        f10 = features(tr, c["creator"], t0 + 600)
        is_l1 = l1(f5, rc2.get(m), t0 + 300)
        is_l2 = (is_l1 and f10["curve_progress"] is not None and f10["curve_progress"] >= PROGRESS
                 and not f10["creator_sold"])
        for arm, take, t_dec in (("C0", True, t0 + 300), ("L1", is_l1, t0 + 300),
                                 ("C0-10", True, t0 + 600), ("L2", is_l2, t0 + 600)):
            if not take:
                continue
            usd = px.solusd(t_dec)
            if usd is None:
                reasons[arm]["no_solusd"] += 1
                continue
            g = USD / usd * 1e9  # lamports
            need_swap = c["complete_t"] is not None
            sp = px.swap(m, c["complete_t"]) if need_swap else None
            ret, why = simulate(tr, t0, t_dec, g, c["complete_t"], sp, fill=fill, launch_state=c["launch_state"])
            if ret is None:
                reasons[arm][why] += 1
                continue
            kinds[arm][why] += 1
            arms[arm].append((t0, ret, c["mayhem"], m))
            for mode in ("trail", "hold"):
                r2, _ = simulate(tr, t0, t_dec, g, c["complete_t"], sp, mode, fill, c["launch_state"])
                if r2 is not None:
                    secondary[mode][arm].append((t0, r2))

    def block(arm):
        xs = arms[arm]
        return {
            "all": stats([(t, r) for t, r, _, _ in xs], span),
            "mayhem": stats([(t, r) for t, r, my, _ in xs if my], span),
            "non_mayhem": stats([(t, r) for t, r, my, _ in xs if not my], span),
            "exit_kinds": dict(kinds[arm]),
            "not_traded": dict(reasons[arm]),
            "secondary_trail25": stats(secondary["trail"][arm], span),
            "secondary_hold": stats(secondary["hold"][arm], span),
        }

    blocks = {a: block(a) for a in arms}
    rep = {
        "side": ("HOLDOUT, read once (launches created in [split, window_end))" if side == "holdout" else
                 "DEV ONLY (launches created before the locked split; holdout not read)"),
        "fill_reading": fill + (" (13.2 official)" if fill == "B" else " (record only)"),
        "split": lock["split"],
        "funnel": dict(funnel),
        "arms": blocks,
        "vs_control_mean": {
            "L1-C0": _diff(blocks["L1"], blocks["C0"]),
            "L2-C0-10": _diff(blocks["L2"], blocks["C0-10"]),
        },
        "generated": iso(time.time()),
    }
    trades_doc = json.dumps({a: [[iso(t), round(r, 6), my, m] for t, r, my, m in v] for a, v in arms.items()}, indent=0)
    if side == "holdout":
        rep["window_end"] = lock["window_end"]
        rep["fold_span"] = [iso(lo), iso(hi)]
        rep["pass_bar"] = {"L1": pass_bar(blocks["L1"], blocks["C0"]), "L2": pass_bar(blocks["L2"], blocks["C0-10"])}
        write_atomic(OUT / "model6-holdout-trades.json", trades_doc)
        write_atomic(OUT / HOLDOUT_OUT, json.dumps(rep, indent=1))
    else:
        sfx = "" if fill == "B" else "-fillA"
        write_atomic(OUT / ("model6-dev%s.json" % sfx), json.dumps(rep, indent=1))
        write_atomic(OUT / ("model6-dev-trades%s.json" % sfx), trades_doc)
    print(json.dumps(rep, indent=1))
    return rep


def _diff(a, b):
    if a["all"].get("n") and b["all"].get("n"):
        return round(a["all"]["mean"] - b["all"]["mean"], 5)
    return None


if __name__ == "__main__":
    fill = sys.argv[sys.argv.index("--fill") + 1] if "--fill" in sys.argv else "B"
    if fill not in ("A", "B"):
        sys.exit("--fill A|B")
    main("--offline" in sys.argv, fill, "holdout" if "--holdout" in sys.argv else "dev")
