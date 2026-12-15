"""Event study against stock prices. Rules and formulas: PREREG2.md.

study(test, direction, events) takes events as (ticker, ISO date the event was public) and returns one result per horizon.
report(results) adds Holm, Benjamini-Hochberg and the deflated Sharpe over every primary test."""
import bisect
import json
import math
from functools import lru_cache
from statistics import NormalDist

import numpy as np

from research.alt import DATA, common

HOLDS, COST, SPLIT, START = (5, 20), 0.0005, "2020-12-31", "2012-01-01"
WINDOW, GAP, MIN_BETA = 250, 21, 120
N = NormalDist()


def ahead(a, k):
    """a shifted so that index i holds a[i + k]; NaN past the end."""
    out = np.full(len(a), np.nan)
    if k < len(a):
        out[:len(a) - k] = a[k:]
    return out


def tables(b, spy):
    """Per SPY session: beta known at entry, abnormal return by horizon, reaction, and daily abnormal returns."""
    n = len(spy["date"])
    at = {d: i for i, d in enumerate(spy["date"])}
    op, cl = np.full(n, np.nan), np.full(n, np.nan)
    for d, o, c in zip(b["date"], b["open"], b["close"]):
        if d in at:
            op[at[d]], cl[at[d]] = o, c
    so, sc = spy["open"], spy["close"]
    r, m = np.full(n, np.nan), np.full(n, np.nan)
    r[1:], m[1:] = cl[1:] / cl[:-1] - 1, sc[1:] / sc[:-1] - 1
    ok = ~np.isnan(r)
    sums = [np.concatenate([[0], np.cumsum(np.where(ok, v, 0))]) for v in (np.ones(n), r, m, r * m, m * m)]
    hi = np.clip(np.arange(n) - GAP + 1, 0, n)                  # the window ends GAP sessions before entry
    lo = np.clip(hi - WINDOW, 0, n)
    k, sr, sm, srm, smm = (s[hi] - s[lo] for s in sums)
    with np.errstate(all="ignore"):
        beta = np.where(k >= MIN_BETA, (srm - sr * sm / k) / (smm - sm * sm / k), np.nan)
    out = {h: ahead(cl, h - 1) / op - 1 - beta * (ahead(sc, h - 1) / so - 1) for h in HOLDS}
    prev, sprev = np.full(n, np.nan), np.full(n, np.nan)
    prev[1:], sprev[1:] = cl[:-1], sc[:-1]
    out["react"] = ahead(cl, 1) / prev - 1 - beta * (ahead(sc, 1) / sprev - 1)
    years = np.array([int(d[:4]) for d in spy["date"]])
    base = {}
    for key, v in list(out.items()):
        base[key] = np.full(n, np.nan)
        for y in np.unique(years):
            x = v[years == y]
            if (~np.isnan(x)).sum() >= 60:
                base[key][years == y] = np.nanmean(x)
    return {"abn": out, "base": base, "beta": beta, "first": cl / op - 1, "sfirst": sc / so - 1, "r": r, "m": m}


@lru_cache(None)
def load(ticker):
    b = common.bars(ticker)
    return tables(b, spy()) if b else None


@lru_cache(None)
def spy():
    return common.bars("SPY")


def sharpe(trades, tab, days):
    """Annualised Sharpe, daily count and shape of an equal-weight book of open trades, after 1x cost."""
    if len(trades) < 2:
        return None
    total, count = np.zeros(days), np.zeros(days)
    for t in trades:
        x, i, h = tab[t["ticker"]], t["i"], t["hold"]
        a = x["r"][i:i + h] - x["beta"][i] * x["m"][i:i + h]
        a[0] = x["first"][i] - x["beta"][i] * x["sfirst"][i]
        a = t["direction"] * (np.nan_to_num(a) - t["base"] / h)
        a[0] -= 2 * COST
        total[i:i + h] += a
        count[i:i + h] += 1
    lo, hi = min(t["i"] for t in trades), max(t["i"] + t["hold"] for t in trades)
    p = (total / np.maximum(count, 1))[lo:hi]
    sd = p.std(ddof=1)
    if not sd:
        return None
    z = (p - p.mean()) / p.std()
    return {"annual": float(p.mean() / sd * math.sqrt(252)), "daily": float(p.mean() / sd), "days": len(p),
            "skew": float((z ** 3).mean()), "kurt": float((z ** 4).mean())}


def study(test, direction, events, loader=load, market=spy):
    """One result dict per horizon, with the trades. Events before START are ignored."""
    s = market()
    days, out, events = s["date"], [], sorted({(d, t) for t, d in events if d >= START})
    tab = {t: loader(t) for _, t in events}
    for h in HOLDS:
        trades, drops, busy = [], {}, {}
        for d, t in events:
            i = bisect.bisect_right(days, d)
            x = tab[t]
            why = None
            if x is None:
                why = "no price"
            elif i + h > len(days):
                why = "not finished"
            elif math.isnan(x["abn"][h][i]) or math.isnan(x["base"][h][i]):
                why = "no price or beta at that date"
            elif i < busy.get(t, 0):
                why = "overlap"
            if why:
                drops[why] = drops.get(why, 0) + 1
                continue
            busy[t] = i + h
            j = bisect.bisect_left(days, d)
            trades.append({"ticker": t, "public": d, "i": i, "entry": days[i], "exit": days[i + h - 1], "hold": h,
                           "direction": direction, "beta": float(x["beta"][i]), "abn": float(x["abn"][h][i]),
                           "base": float(x["base"][h][i]),
                           "react": float(x["abn"]["react"][j] - x["base"]["react"][j])})
        res = {"test": test, "hold": h, "direction": direction, "events": len(events), "dropped": drops}
        for period, pick in (("dev", lambda t: t["entry"] <= SPLIT), ("holdout", lambda t: t["entry"] > SPLIT)):
            q = [t for t in trades if pick(t)]
            blocks = [common.quarter(t["entry"]) for t in q]
            net = [direction * (t["abn"] - t["base"]) for t in q]
            part = {f"cost{c}x": common.summary([v - 2 * COST * c for v in net], blocks) for c in (0, 1, 2)}
            part["no_baseline_1x"] = common.summary([direction * t["abn"] - 2 * COST for t in q], blocks)
            rs = [(t["react"], b) for t, b in zip(q, blocks) if not math.isnan(t["react"])]
            part["reaction"] = common.summary([v for v, _ in rs], [b for _, b in rs])      # raw stock move, not signed
            part["sharpe"] = sharpe(q, tab, len(days))
            res[period] = part
        res["trades"] = trades
        out.append(res)
    return out


def deflated(s, trials, spread):
    """Probability that the true Sharpe is above what the best of `trials` useless signals would show by luck."""
    if not s or trials < 2:
        return None
    g = 0.5772156649
    luck = spread * ((1 - g) * N.inv_cdf(1 - 1 / trials) + g * N.inv_cdf(1 - 1 / (trials * math.e)))
    var = 1 - s["skew"] * s["daily"] + (s["kurt"] - 1) / 4 * s["daily"] ** 2
    return N.cdf((s["daily"] - luck) * math.sqrt(s["days"] - 1) / math.sqrt(max(var, 1e-12)))


def report(results):
    """Adds holm, bh, deflated_sharpe and verdict to each result, in place. Tests with no p count as trials."""
    m = len(results)
    ps = sorted((r["holdout"]["cost1x"]["p"], k) for k, r in enumerate(results) if r["holdout"]["cost1x"]["p"] is not None)
    worst = 0
    for rank, (p, k) in enumerate(ps):
        worst = max(worst, min(1, p * (m - rank)))
        results[k]["holm"] = worst
    best = 1
    for rank in range(len(ps), 0, -1):
        p, k = ps[rank - 1]
        best = min(best, p * m / rank)
        results[k]["bh"] = best
    daily = [r["holdout"]["sharpe"]["daily"] for r in results if r["holdout"]["sharpe"]]
    spread = float(np.std(daily, ddof=1)) if len(daily) > 1 else 0.0
    for r in results:
        hold, dev = r["holdout"]["cost1x"], r["dev"]["cost1x"]
        r["deflated_sharpe"] = deflated(r["holdout"]["sharpe"], m, spread)
        if hold["n"] < 30 or hold["blocks"] < 5:
            r["verdict"] = "too few"
        elif hold["mean"] > 0 and r["holm"] < 0.05 and (dev["mean"] or 0) > 0:
            r["verdict"] = "pass"
        else:
            r["verdict"] = "fail"
    return results


def save(results, name):
    """DATA/out/ev_<name>.json: what study() returned, trades included."""
    path = DATA / "out" / f"ev_{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=1))
