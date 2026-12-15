"""M1, a machine learning stock ranker. Rules: PREREG4.md. Paper only: no order path, no network.

    python -m research.alt.ml --cut   development run: every price and event after 2020-12-31 is removed before features
    python -m research.alt.ml         full run (judging years 2021 on): run once

Needs numpy, scipy, scikit-learn (requirements-ml.txt, venv at C:\\Trading\\ml\\venv)."""
import csv
import datetime as dt
import gzip
import json
import math
import os
import re
import sys
import time
import urllib.parse

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "6")

import numpy as np
from scipy.stats import rankdata
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

from research.alt import DATA, common, quant

COST, SPLIT, LAST, FROM = 0.0005, "2020-12-31", "2026-12-14", "2000-01-01"   # LAST: 12-15 is a live bar
FIRST_TRAIN, FIRST_TEST, GAP, WEEKS = 2005, 2012, 10, 52
PARAMS = dict(max_iter=300, learning_rate=0.03, max_leaf_nodes=15, min_samples_leaf=500, l2_regularization=10.0,
              early_stopping=False, random_state=20261215)
ALPHA, EV_WINDOWS, OTHER_TRIALS = 1000.0, (20, 60), 40 + 416
PLANT = 0.01      # planted control: weekly return plus 1% times the stock's rank (-0.5..0.5) in range20
PRICE = ["ret_1", "ret_5", "ret_20", "ret_60", "ret_120", "ret_250", "mom_250_skip_20", "vol_20", "vol_60", "beta_250",
         "dist_high_250", "dist_mean_50", "dist_mean_200", "volume_vs_60", "log_dollar_vol_20", "amihud_20", "range_20",
         "overnight_20", "intraday_20", "sector_rel_20"]


# ---- data ------------------------------------------------------------------------------------------------------------
def parse(raw):
    """Yahoo chart JSON to rows with a full positive bar. o, h, l, c are dividend adjusted; pc is the close not adjusted for
    dividends (still split adjusted, as is v), so pc * v is the same before and after any split."""
    r = json.loads(raw)["chart"]["result"][0]
    q, off = r["indicators"]["quote"][0], r["meta"].get("gmtoffset", 0)
    col = lambda x: np.array([np.nan if v is None else v for v in x], float)
    o, h, l, c, v = (col(q[k]) for k in ("open", "high", "low", "close", "volume"))
    adj = col(r["indicators"]["adjclose"][0]["adjclose"])
    day = (np.array(r["timestamp"], np.int64) + off) // 86400
    ok = (o > 0) & (h > 0) & (l > 0) & (c > 0) & (adj > 0)
    ok[:-1] &= day[:-1] != day[1:]                               # a repeated day keeps its last row
    f = (adj / c)[ok]
    return {"day": day[ok], "o": o[ok] * f, "h": h[ok] * f, "l": l[ok] * f, "c": adj[ok], "pc": c[ok],
            "v": np.nan_to_num(v[ok])}


def parse_added(text):
    """ticker and cik -> ISO "Date added" from the raw wiki table (as in zoo_test.py)."""
    out = {}
    for row in text.split("\n|-")[1:]:
        keys = re.findall(r"Symbol\|([A-Za-z.\-]+)", row) + re.findall(r"\b\d{10}\b", row)
        day = re.search(r"\b\d{4}-\d{2}-\d{2}\b", row)
        for k in ([k.replace(".", "-") for k in keys] if day else []):
            out[k] = min(out.get(k, "9999"), day.group())
    return out


def load_events(cut):
    out = []
    for f in ("physical", "records", "round2"):
        with open(DATA / "events" / f"{f}_events.csv", encoding="utf-8", newline="") as fh:
            out += [(r["test"], r["ticker"], r["date"]) for r in csv.DictReader(fh) if not cut or r["date"] <= cut]
    return out


def load_panel(cut=None):
    """Panel dict (arrays [days x tickers]), events, notes. One ticker per cik, the first in universe.json."""
    uni, seen, rows = json.load(open(DATA / "events" / "universe.json")), set(), []
    for u in uni:
        if u["cik"] not in seen:
            seen.add(u["cik"])
            rows.append(u)
    rows.sort(key=lambda u: u["ticker"])
    last = min(LAST, cut) if cut else LAST

    def read(t):
        try:
            with open(DATA / "yahoo" / (urllib.parse.quote(t, safe="") + ".json"), "rb") as fh:
                return parse(fh.read())
        except (OSError, KeyError, TypeError, IndexError, json.JSONDecodeError):
            return None
    parsed, spy = [read(u["ticker"]) for u in rows], read("SPY")
    di = lambda s: int(np.datetime64(s, "D").astype("int64"))
    allday, cnt = np.unique(np.concatenate([p["day"] for p in parsed if p]), return_counts=True)
    days = allday[(cnt >= 100) & (allday >= di(FROM)) & (allday <= di(last))]        # drop stray one-stock dates

    def wide(ps, key):
        out = np.full((len(days), len(ps)), np.nan)
        for j, p in enumerate(ps):
            if p is not None:
                i = np.minimum(np.searchsorted(days, p["day"]), len(days) - 1)
                m = days[i] == p["day"]
                out[i[m], j] = p[key][m]
        return out
    P = {k: wide(parsed, k) for k in ("o", "h", "l", "c", "pc", "v")}
    P["spy"] = wide([spy], "c")[:, 0]
    P["days"] = np.datetime_as_string(days.astype("datetime64[D]"))
    P["names"] = [u["ticker"] for u in rows]
    P["sector"] = [u["sector"] or "UNKNOWN" for u in rows]
    added = parse_added(open(DATA / "events" / "sp500.wiki", encoding="utf-8").read())
    P["since"] = np.array([added.get(u["ticker"].replace(".", "-")) or added.get(u["cik"]) or "1900-01-01" for u in rows])
    notes = {"tickers": len(rows), "no_price_file": [u["ticker"] for u, p in zip(rows, parsed) if p is None],
             "no_date_added_counted_as_always_member": int((P["since"] == "1900-01-01").sum()),
             "first_day": P["days"][0], "last_day": P["days"][-1]}
    return P, load_events(cut), notes


# ---- weeks, features, target -----------------------------------------------------------------------------------------
def make_weeks(days):
    """Indices of the last session of each ISO week that ends before the data does, from FIRST_TRAIN on."""
    wk = [dt.date.fromisoformat(d).isocalendar()[:2] for d in days]
    return np.array([i for i in range(len(days) - 1) if wk[i] != wk[i + 1] and int(days[i][:4]) >= FIRST_TRAIN])


def pct(a):
    """Rank among the non-missing, -0.5 to 0.5, ties averaged, per column; missing stays NaN."""
    a = np.asarray(a, float)
    r, n = rankdata(a, axis=0, nan_policy="omit"), (~np.isnan(a)).sum(0)
    return np.where(n > 1, (r - 1) / np.maximum(n - 1, 1) - 0.5, np.where(np.isnan(a), np.nan, 0.0))


def features(P, events, dec):
    """X [weeks x tickers x features] float32 (ranks among that day's members, missing 0), ok [weeks x tickers] (the row exists:
    a member with a close that day), names. Only data up to and including the decision day is read; events only if dated
    before it (a public date can mean after the close)."""
    c, o, h, l, v, days = P["c"], P["o"], P["h"], P["l"], P["v"], P["days"]
    T, N = c.shape
    r, m, dv = np.full((T, N), np.nan), np.full(T, np.nan), P["pc"] * v
    r[1:], m[1:] = c[1:] / c[:-1] - 1, P["spy"][1:] / P["spy"][:-1] - 1
    sectors = sorted(set(P["sector"]))
    sec = np.array([sectors.index(s) for s in P["sector"]])
    at, types = {t: j for j, t in enumerate(P["names"])}, sorted({e[0] for e in events})
    ev = {t: [] for t in types}
    for t, name, d in events:
        if name in at and np.searchsorted(days, d) < T:          # first session on or after the date
            ev[t].append((int(np.searchsorted(days, d)), at[name]))
    ev = {t: np.array(sorted(x), int).reshape(-1, 2) for t, x in ev.items()}
    names = PRICE + [f"sector_{s}" for s in sectors] + [f"ev_{t}_{k}" for t in types for k in EV_WINDOWS]
    X, ok = np.zeros((len(dec), N, len(names)), np.float32), np.zeros((len(dec), N), bool)
    with np.errstate(all="ignore"):
        for w, i in enumerate(dec):
            ok[w] = (days[i] >= P["since"]) & ~np.isnan(c[i])
            if i < 250 or not ok[w].any():
                continue
            C, H, L, O, R, M = c[i - 250:i + 1], h[i - 250:i + 1], l[i - 250:i + 1], o[i - 250:i + 1], r[i - 249:i + 1], m[i - 249:i + 1]
            f = [C[-1] / C[-1 - n] - 1 for n in (1, 5, 20, 60, 120, 250)] + [C[-21] / C[0] - 1, R[-20:].std(0), R[-60:].std(0)]
            good = ~np.isnan(R) & ~np.isnan(M)[:, None]
            k, Rz, Mz = good.sum(0), np.where(good, R, 0), np.where(good, M[:, None], 0)
            sm, sr = Mz.sum(0), Rz.sum(0)
            f.append(np.where(k >= 200, ((Rz * Mz).sum(0) - sr * sm / k) / ((Mz * Mz).sum(0) - sm * sm / k), np.nan))
            f += [C[-1] / np.fmax.reduce(H[-250:], 0) - 1, C[-1] / C[-50:].mean(0) - 1, C[-1] / C[-200:].mean(0) - 1]
            vm, d20 = v[i - 59:i + 1].mean(0), dv[i - 19:i + 1].mean(0)
            f += [np.where(vm > 0, v[i] / vm, np.nan), np.log(d20), np.abs(R[-20:]).mean(0) / d20,
                  ((H - L) / C)[-20:].mean(0), np.log(O[-20:] / C[-21:-1]).sum(0), np.log(C[-20:] / O[-20:]).sum(0)]
            x = f[2]
            use = ok[w] & ~np.isnan(x)
            ssum, scnt = np.bincount(sec[use], x[use], len(sectors)), np.bincount(sec[use], minlength=len(sectors))
            f.append(x - (ssum / np.maximum(scnt, 1))[sec])
            row = np.zeros((N, len(names)))
            row[ok[w], :len(PRICE)] = np.nan_to_num(pct(np.array(f).T[ok[w]]))
            row[np.arange(N), len(PRICE) + sec] = 1
            for q, t in enumerate(types):
                e = ev[t]
                for n, kk in enumerate(EV_WINDOWS):
                    cnt = np.bincount(e[(e[:, 0] >= i - kk) & (e[:, 0] < i), 1], minlength=N).astype(float)
                    row[ok[w], len(PRICE) + len(sectors) + 2 * q + n] = pct(cnt[ok[w]])
            X[w] = row
    return X, ok, names


def week_returns(P, dec):
    """Open-to-open return [weeks x tickers]: buy at the open after the decision day, sell at the open after the next decision
    day (the last close it had, if it has no bar then). NaN where there is no open to buy at or the sale is not yet known."""
    O, C = P["o"], P["c"]
    T, N = O.shape
    seen = np.maximum.accumulate(np.where(np.isnan(C), -1, np.arange(T)[:, None]), axis=0)
    last = np.where(seen >= 0, C[np.maximum(seen, 0), np.arange(N)], np.nan)
    R = np.full((len(dec), N), np.nan)
    for w in range(len(dec) - 1):
        b, s = dec[w] + 1, dec[w + 1] + 1
        if s < T:
            R[w] = np.where(np.isnan(O[s]), last[s - 1], O[s]) / O[b] - 1
    return R


def target(R, ok):
    """Rank (-0.5 to 0.5) of each week's return among that week's rows."""
    Y = np.full(R.shape, np.nan)
    for w in range(len(R)):
        v = ok[w] & ~np.isnan(R[w])
        if v.any():
            Y[w, v] = pct(R[w, v])
    return Y


# ---- walk forward ----------------------------------------------------------------------------------------------------
def trainable(sale, start):
    """Weeks whose sale is known and at least GAP sessions before session index `start` (the year's first session)."""
    return (sale >= 0) & (sale <= start - GAP)


def walk_forward(X, ok, R, year, sale, start, years, params=None, shuffle=None):
    """For each year: ridge and trees on every trainable earlier week, scores for that year's weeks. Returns ({ridge, trees, m1}
    each [weeks x tickers], NaN where no row or not in `years`), {year: (ridge, trees)}. shuffle: rng that permutes the
    training targets within each week."""
    Y = target(R, ok)
    if shuffle is not None:
        for w in range(len(Y)):
            v = ~np.isnan(Y[w])
            Y[w, v] = shuffle.permutation(Y[w, v])
    out = {k: np.full(R.shape, np.nan) for k in ("ridge", "trees", "m1")}
    models = {}
    for y in years:
        tw = np.flatnonzero(trainable(sale, start[y]))
        m = ~np.isnan(Y[tw])
        Xt, yt = X[tw][m], Y[tw][m]
        ridge, trees = Ridge(alpha=ALPHA).fit(Xt, yt), HistGradientBoostingRegressor(**{**PARAMS, **(params or {})}).fit(Xt, yt)
        models[y] = (ridge, trees)
        for w in np.flatnonzero(year == y):
            if ok[w].any():
                a, b = ridge.predict(X[w][ok[w]]), trees.predict(X[w][ok[w]])
                out["ridge"][w, ok[w]], out["trees"][w, ok[w]] = a, b
                out["m1"][w, ok[w]] = (pct(a) + pct(b)) / 2
        print(f"  {y}: trained on {len(yt)} rows from {len(tw)} weeks", flush=True)
    return out, models


# ---- portfolio and statistics ----------------------------------------------------------------------------------------
def book(score, ok, R, low=False):
    """Weights [weeks x tickers]: top (or bottom) fifth of the rows with a score and a return, equal weights."""
    W = np.zeros(R.shape)
    for w in range(len(R)):
        idx = np.flatnonzero(ok[w] & ~np.isnan(R[w]) & ~np.isnan(score[w]))
        k = len(idx) // 5
        if k:
            W[w, idx[np.argsort(score[w, idx] * (1 if low else -1), kind="stable")[:k]]] = 1 / k
    return W


def run_book(W, R):
    """Weekly gross return and turnover (traded value over portfolio value, buys plus sells; weights drift with the week)."""
    gross, turn, prev = np.zeros(len(W)), np.zeros(len(W)), np.zeros(W.shape[1])
    for w in range(len(W)):
        ret = np.nan_to_num(R[w])
        gross[w], turn[w] = (W[w] * ret).sum(), np.abs(W[w] - prev).sum()
        prev = W[w] * (1 + ret) / (1 + gross[w]) if W[w].any() else prev * 0
    return gross, turn


def arm(score, ok, R, long_short=False):
    """gross, turnover and what is subtracted (equal-weight members' return, or 0 for long-short)."""
    g, t = run_book(book(score, ok, R), R)
    if long_short:
        gb, tb = run_book(book(score, ok, R, low=True), R)
        return {"gross": g - gb, "turn": t + tb, "rel": np.zeros(len(g))}
    return {"gross": g, "turn": t, "rel": np.array([np.nanmean(R[w, ok[w]]) if (ok[w] & ~np.isnan(R[w])).any() else 0 for w in range(len(R))])}


def net(a, mult):
    return a["gross"] - mult * COST * a["turn"] - a["rel"]


def stats(x, days):
    x = np.asarray(x, float)
    s = common.summary(x, [common.quarter(d) for d in days])
    if len(x) > 2 and x.std(ddof=1) > 0:
        sd, z = x.std(ddof=1), (x - x.mean()) / x.std()
        s.update(annual=float(x.mean() * WEEKS), sharpe=float(x.mean() / sd * math.sqrt(WEEKS)), daily=float(x.mean() / sd),
                 days=len(x), skew=float((z ** 3).mean()), kurt=float((z ** 4).mean()))
    return s


def by_period(a, mask, dates):
    return {p: {f"cost{c}x": stats(net(a, c)[m], dates[m]) for c in (0, 1, 2)} for p, m in mask.items()}


def holm(ps):
    order, out, worst = sorted(range(len(ps)), key=lambda k: ps[k]), [0] * len(ps), 0
    for rank, k in enumerate(order):
        worst = max(worst, min(1, ps[k] * (len(ps) - rank)))
        out[k] = worst
    return out


def beta_after(a, mask, bench):
    y, x = (a["gross"] - COST * a["turn"])[mask], bench[mask]
    if len(x) < 3:
        return None
    b = float(np.cov(y, x)[0, 1] / x.var(ddof=1))
    return {"beta": b, "mean_before": float(y.mean()), "mean_after_beta": float((y - b * x).mean()),
            "annual_after_beta": float((y - b * x).mean() * WEEKS)}


def rank_corr(score, R, ok, year):
    c = np.full(len(R), np.nan)
    for w in range(len(R)):
        v = ok[w] & ~np.isnan(R[w]) & ~np.isnan(score[w])
        if v.sum() > 10:
            c[w] = np.corrcoef(pct(score[w, v]), pct(R[w, v]))[0, 1]
    return {int(y): float(np.nanmean(c[year == y])) for y in np.unique(year) if (~np.isnan(c[year == y])).any()}


def importance(models, X, ok, Y, year, names, n=10000):
    rng, k, tr, rd = np.random.default_rng(common.SEED), X.shape[2], np.zeros(X.shape[2]), np.zeros(X.shape[2])
    for y, (ridge, trees) in models.items():
        rows = np.argwhere(ok & ~np.isnan(Y) & (year == y)[:, None])
        rows = rows[rng.choice(len(rows), min(n, len(rows)), replace=False)]
        Xs, ys = X[rows[:, 0], rows[:, 1]], Y[rows[:, 0], rows[:, 1]]
        base = np.corrcoef(trees.predict(Xs), ys)[0, 1]
        for j in range(k):
            Xp = Xs.copy()
            Xp[:, j] = rng.permutation(Xp[:, j])
            tr[j] += base - np.corrcoef(trees.predict(Xp), ys)[0, 1]
        rd += np.abs(ridge.coef_)
    top = lambda a: [{"feature": names[j], "value": float(a[j] / len(models))} for j in np.argsort(-a)[:10]]
    return {"trees_permutation_drop_in_correlation": top(tr), "ridge_abs_coefficient": top(rd)}


# ---- main ------------------------------------------------------------------------------------------------------------
def main(cut):
    t0, tag = time.time(), "_dev" if cut else ""
    print("loading", flush=True)
    P, events, notes = load_panel(SPLIT if cut else None)
    dec = make_weeks(P["days"])
    X, ok, names = features(P, events, dec)
    R = week_returns(P, dec)
    dates, year = P["days"][dec], np.array([int(d[:4]) for d in P["days"][dec]])
    sale = np.append(dec[1:] + 1, -1)
    start = {int(y): int(np.flatnonzero(np.array([int(d[:4]) for d in P["days"]]) == y)[0]) for y in np.unique(year)}
    years = [y for y in sorted(start) if y >= FIRST_TEST]
    print(f"features {X.shape} in {time.time() - t0:.0f}s", flush=True)
    noev = [j for j, n in enumerate(names) if not n.startswith("ev_")]
    jr = names.index("range_20")
    Rp = R + PLANT * X[:, :, jr]
    runs = {}
    for label, cols, ret, shuf in (("main", slice(None), R, None), ("noev", noev, R, None),
                                   ("shuffled", slice(None), R, np.random.default_rng(common.SEED)), ("planted", slice(None), Rp, None)):
        print(label, flush=True)
        runs[label] = walk_forward(X[:, :, cols], ok, ret, year, sale, start, years, shuffle=shuf)
    S, models = runs["main"][0], runs["main"][1]
    evalw = np.array([(year[w] >= FIRST_TEST) and bool((ok[w] & ~np.isnan(R[w])).any()) for w in range(len(dec))])
    mask = {"dev": evalw & (dates <= SPLIT), "judge": evalw & (dates > SPLIT)}
    col = lambda n: X[:, :, names.index(n)]
    arms = {"m1": arm(S["m1"], ok, R), "ridge": arm(S["ridge"], ok, R), "trees": arm(S["trees"], ok, R),
            "long_short": arm(S["m1"], ok, R, True), "m1_no_events": arm(runs["noev"][0]["m1"], ok, R),
            "momentum_250_skip_20": arm(col("mom_250_skip_20"), ok, R), "reversal_5": arm(-col("ret_5"), ok, R),
            "shuffled": arm(runs["shuffled"][0]["m1"], ok, R), "planted": arm(runs["planted"][0]["m1"], ok, Rp)}
    res = {n: by_period(a, mask, dates) for n, a in arms.items()}
    bench = arms["m1"]["rel"]
    tests = ["m1", "ridge", "trees", "long_short", "m1_no_events", "momentum_250_skip_20", "reversal_5"]
    secondary = ["ridge", "trees", "long_short", "m1_no_events"]
    if mask["judge"].any():
        h = holm([res[n]["judge"]["cost1x"]["p"] for n in secondary])
        for n, p in zip(secondary, h):
            res[n]["judge"]["holm_p"] = p
        sh = [res[n]["judge"]["cost1x"].get("daily") for n in tests]
        sh = [x for x in sh if x is not None]
        res["m1"]["judge"]["deflated_sharpe"] = {"trials": len(tests) + OTHER_TRIALS, "spread": float(np.std(sh, ddof=1)),
            "value": quant.deflated(res["m1"]["judge"]["cost1x"], len(tests) + OTHER_TRIALS, float(np.std(sh, ddof=1)))}
    for n in ("momentum_250_skip_20", "reversal_5"):
        res[n]["m1_minus_this_1x"] = {p: stats((net(arms["m1"], 1) - net(arms[n], 1))[m], dates[m]) for p, m in mask.items()}
    per_year = {int(y): {"weeks": int(((year == y) & evalw).sum()), "mean_weekly_excess_1x": float(net(arms["m1"], 1)[(year == y) & evalw].mean())}
                for y in years if ((year == y) & evalw).any()}
    ev_cover = {}
    for t, n, d in events:
        e = ev_cover.setdefault(t, {"events": 0, "matched_to_universe": 0, "first": d, "last": d})
        e["events"] += 1
        e["matched_to_universe"] += n in set(P["names"])
        e["first"], e["last"] = min(e["first"], d), max(e["last"], d)
    report = {"cut": cut, "notes": notes, "rows": int((ok & ~np.isnan(R)).sum()), "weeks": int(len(dec)), "features": len(names),
              "feature_names": names, "walk_years": years, "results": res,
              "turnover_mean_weekly_two_sided": {p: float(arms["m1"]["turn"][m].mean()) for p, m in mask.items() if m.any()},
              "rank_correlation_by_year": rank_corr(S["m1"], R, ok, year), "result_by_year_m1_excess_1x": per_year,
              "beta": {p: beta_after(arms["m1"], m, bench) for p, m in mask.items()}, "event_coverage": ev_cover,
              "importance": importance(models, X, ok, target(R, ok), year, names), "seconds": round(time.time() - t0)}
    out = DATA / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"ml_report{tag}.json").write_text(json.dumps(report, indent=1))
    with open(out / f"ml_weekly{tag}.csv", "w", newline="") as fh:
        wr = csv.writer(fh)
        wr.writerow(["week", "period", "equal_weight_members"] + [f"{n}_{k}" for n in arms for k in ("gross", "turnover", "excess_1x")])
        for w in np.flatnonzero(evalw):
            wr.writerow([dates[w], "dev" if mask["dev"][w] else "judge", bench[w]] +
                        [v for a in arms.values() for v in (a["gross"][w], a["turn"][w], net(a, 1)[w])])
    Y = target(R, ok)
    with gzip.open(out / f"ml_scores{tag}.csv.gz", "wt", newline="") as fh:
        wr = csv.writer(fh)
        wr.writerow(["decision_date", "ticker", "score", "target", "return"])
        for w, j in np.argwhere(ok & ~np.isnan(S["m1"])):
            wr.writerow([dates[w], P["names"][j], f"{S['m1'][w, j]:.6f}", Y[w, j], R[w, j]])
    print(json.dumps({n: res[n].get("judge" if not cut else "dev", {}).get("cost1x") for n in ("m1",)}, indent=1))
    print(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main("--cut" in sys.argv)
