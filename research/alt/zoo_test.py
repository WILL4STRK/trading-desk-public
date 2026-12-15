"""Vibe-Trading alpha library on our prices. Rules: PREREG3.md. Runs inside the Docker image (no network, read-only mounts).

portfolio() and the stats helpers need only numpy, so test_zoo.py runs them on the host. pandas and src.* load in main().
Does not import research.alt.common: the repo is not a package inside the container."""
import csv
import json
import math
import os
import re
import sys
import time
import urllib.parse
from concurrent.futures import ProcessPoolExecutor, as_completed
from statistics import NormalDist

import numpy as np

COST, SEED, DRAWS, DAYS = 0.0005, 20261215, 10000, 252
START, SPLIT, FROM, LAST = "2012-01-01", "2020-12-31", "2010-06-01", "2026-12-14"   # LAST: 12-15 is a live bar
MIN_N, HOLD, SCALE_MAX = 50, 5, 0.02
ZOOS = ("alpha101", "gtja191", "qlib158", "academic", "fundamental")
PRICE = {"open", "high", "low", "close", "volume", "vwap"}
DATA, OUT = os.environ.get("ZOO_DATA", "/data"), os.environ.get("ZOO_OUT", "/out")
N = NormalDist()
G = {}      # panels, set in main() before the pool forks


# ---- portfolio: numpy only -------------------------------------------------------------------------------------------
def weights(signal):
    """Daily portfolios from signals known at each close: top fifth +1/k, bottom fifth -1/k. Under MIN_N signals: empty.
    Columns must be in ticker order: ties then break by ticker."""
    ok = ~np.isnan(signal)
    cnt = ok.sum(1)
    k = np.where(cnt >= MIN_N, cnt // 5, 0)[:, None]
    rank = np.argsort(np.argsort(np.where(ok, signal, np.inf), axis=1, kind="stable"), axis=1, kind="stable")
    up, dn = ok & (rank >= cnt[:, None] - k) & (k > 0), ok & (rank < k)
    k = np.maximum(k, 1)
    return up / k, -(dn / k)


def held(w):
    """Mean of the last HOLD daily portfolios."""
    out = w.copy()
    for s in range(1, HOLD):
        out[s:] += w[:-s]
    return out / HOLD


def portfolio(signal, opens):
    """Signal at close of row i, traded at open i+1, earns open i+1 to open i+2: booked on row j = i+2. Gross returns
    and turnover per row, whole book and each leg. A held stock with no open earns 0 and is counted in nopx."""
    L, S = (np.vstack([np.zeros((2, signal.shape[1])), held(w)[:-2]]) for w in weights(signal))
    raw = np.full(opens.shape, np.nan)
    raw[1:] = opens[1:] / opens[:-1] - 1
    r = np.nan_to_num(raw, nan=0.0)
    turn = lambda w: np.abs(np.diff(w, axis=0, prepend=0.0)).sum(1)
    pos = (L != 0) | (S != 0)
    return {"long_gross": (L * r).sum(1), "short_gross": (S * r).sum(1), "gross": ((L + S) * r).sum(1),
            "long_turn": turn(L), "short_turn": turn(S), "turn": turn(L + S),
            "nopx": (pos & np.isnan(raw)).sum(1), "idle": ~pos.any(1)}


def benchmark(opens, member=None):
    """Equal-weight universe: every stock with an open at entry (and, if `member` is given, in the index). Turnover
    counts only stocks entering or leaving."""
    raw = np.full(opens.shape, np.nan)
    raw[1:] = opens[1:] / opens[:-1] - 1
    w = np.zeros(opens.shape)
    w[1:] = ~np.isnan(opens[:-1]) if member is None else ~np.isnan(opens[:-1]) & member[:-1]
    w /= np.maximum(w.sum(1), 1)[:, None]
    return {"gross": (w * np.nan_to_num(raw)).sum(1), "turn": np.abs(np.diff(w, axis=0, prepend=0.0)).sum(1)}


def run_signals(sig_full, sig_tr, open_full, open_tr):
    """Rows up to the choosing end come from data as known then (sig_tr, open_tr), later rows from the full panel."""
    a, b = portfolio(sig_full, open_full), portfolio(sig_tr, open_tr)
    return {k: np.concatenate([b[k], a[k][len(open_tr):]]) for k in a}


def scale_diff(a, b, start):
    """Deviation 1, scale check. Two signals for the same alpha, one on rescaled prices: mean over days of the absolute
    change in held weights divided by gross weight. Rows from `start`; days with no position are left out."""
    wa, wb = (sum(held(w) for w in weights(x)) for x in (a, b))
    num, den = np.abs(wa - wb).sum(1)[start:], np.abs(wa).sum(1)[start:]
    return float(np.mean(num[den > 0] / den[den > 0])) if (den > 0).any() else float("nan")


def parse_added(text):
    """ticker and cik -> ISO "Date added" from the raw wiki table. A date that is missing or unreadable is not stored (the caller
    counts it as 1900-01-01)."""
    out = {}
    for row in text.split("\n|-")[1:]:
        keys = re.findall(r"Symbol\|([A-Za-z.\-]+)", row) + re.findall(r"\b\d{10}\b", row)
        day = re.search(r"\b\d{4}-\d{2}-\d{2}\b", row)
        for k in ([k.replace(".", "-") for k in keys] if day else []):
            out[k] = min(out.get(k, "9999"), day.group())       # keyed by ticker and by cik
    return out


def date_added(added, names, ciks):
    """Per ticker: its date, else its cik's, else 1900-01-01 (always a member; the caller counts these)."""
    return [added.get(n.replace(".", "-")) or added.get(c) or "1900-01-01" for n, c in zip(names, ciks)]


def member_mask(dates, since):
    """[days x tickers] True from each ticker's date added."""
    return dates[:, None] >= np.array(since)[None, :]


def net(gross, turn, mult):
    return gross - mult * COST * turn


# ---- statistics ------------------------------------------------------------------------------------------------------
def sharpe(x):
    sd = x.std(ddof=1) if len(x) > 1 else 0
    return float(x.mean() / sd * math.sqrt(DAYS)) if sd > 0 else float("nan")


def quarter(d):
    return f"{d[:4]}Q{(int(d[5:7]) + 2) // 3}"


def summary(values, blocks):
    """Same as common.summary: mean, 95% interval, two-sided p centred on zero, resampling whole quarters."""
    x = np.asarray(values, float)
    names, idx = np.unique(np.asarray(blocks), return_inverse=True)
    out = {"n": len(x), "blocks": len(names), "mean": float(x.mean()), "median": float(np.median(x)),
           "win": float((x > 0).mean()), "ci95": None, "p": None}
    if len(names) < 5:
        return out
    sums, counts = np.bincount(idx, x), np.bincount(idx)
    pick = np.random.default_rng(SEED).integers(0, len(names), (DRAWS, len(names)))
    draws = sums[pick].sum(1) / counts[pick].sum(1)
    out["ci95"] = [float(v) for v in np.percentile(draws, [2.5, 97.5])]
    out["p"] = float((1 + (np.abs(draws - x.mean()) >= abs(x.mean())).sum()) / (DRAWS + 1))
    return out


def newey_west(x, lags=10):
    """Two-sided normal p of the mean from a Newey-West t, Bartlett weights."""
    e = np.asarray(x, float) - np.mean(x)
    n = len(e)
    v = (e @ e) / n + 2 * sum((1 - l / (lags + 1)) * (e[l:] @ e[:-l]) / n for l in range(1, lags + 1))
    return float(2 * (1 - N.cdf(abs(np.mean(x)) / math.sqrt(v / n)))) if v > 0 else None


def moments(x):
    z = (x - x.mean()) / x.std()
    return {"daily": float(x.mean() / x.std(ddof=1)), "days": len(x), "skew": float((z ** 3).mean()),
            "kurt": float((z ** 4).mean())}


def deflated(s, trials, spread):
    """Same formula as quant.deflated."""
    g = 0.5772156649
    luck = spread * ((1 - g) * N.inv_cdf(1 - 1 / trials) + g * N.inv_cdf(1 - 1 / (trials * math.e)))
    var = 1 - s["skew"] * s["daily"] + (s["kurt"] - 1) / 4 * s["daily"] ** 2
    return N.cdf((s["daily"] - luck) * math.sqrt(s["days"] - 1) / math.sqrt(max(var, 1e-12)))


def adjust_p(ps):
    """Holm and Benjamini-Hochberg adjusted p, same as quant.report. ps: list of p or None."""
    m = len(ps)
    order = sorted((p, k) for k, p in enumerate(ps) if p is not None)
    holm, bh, worst, best = {}, {}, 0, 1
    for rank, (p, k) in enumerate(order):
        worst = max(worst, min(1, p * (m - rank)))
        holm[k] = worst
    for rank in range(len(order), 0, -1):
        p, k = order[rank - 1]
        best = min(best, p * m / rank)
        bh[k] = best
    return holm, bh


# ---- panel -----------------------------------------------------------------------------------------------------------
def day_int(s):
    return int(np.datetime64(s, "D").astype("int64"))


def parse(raw):
    """One Yahoo chart JSON to the rows with a full, positive bar and an adjclose. day = session date as an int."""
    r = json.loads(raw)["chart"]["result"][0]
    q, off = r["indicators"]["quote"][0], r["meta"].get("gmtoffset", 0)
    col = lambda x: np.array([np.nan if v is None else v for v in x], float)
    o, h, l, c, v = (col(q[k]) for k in ("open", "high", "low", "close", "volume"))
    adj = col(r["indicators"]["adjclose"][0]["adjclose"])
    day = (np.array(r["timestamp"], np.int64) + off) // 86400
    ok = (o > 0) & (h > 0) & (l > 0) & (c > 0) & (adj > 0)
    ok[:-1] &= day[:-1] != day[1:]                              # a repeated day keeps its last row
    splits = [((s["date"] + off) // 86400, s["numerator"] / s["denominator"])
              for s in (r.get("events", {}).get("splits") or {}).values()]
    return {"day": day[ok], "o": o[ok], "h": h[ok], "l": l[ok], "c": c[ok], "f": (adj / c)[ok],
            "v": np.nan_to_num(v[ok]), "splits": splits}      # a missing volume is 0, as in their yfinance loader


def as_known(p, cut):
    """The ticker as it looked on day `cut`: dividends and splits after it are undone, as in a price file saved then."""
    k = p["day"] <= cut
    if not k.any():
        return None
    s = float(np.prod([x for d, x in p["splits"] if d > cut]))
    m = p["f"][k] / p["f"][k][-1] * s                           # yahoo prices are split-adjusted: put later splits back
    q = {c: p[c][k] * m for c in "ohlc"}
    return {"day": p["day"][k], **q, "v": p["v"][k] / s}


def full_known(p):
    return {"day": p["day"], **{c: p[c] * p["f"] for c in "ohlc"}, "v": p["v"]}   # volume stays unadjusted for dividends


def wide(rows, days):
    """rows: one dict per ticker (None for no data) to arrays [days x tickers], NaN where there is no bar."""
    out = {k: np.full((len(days), len(rows)), np.nan) for k in "ohlcv"}
    for j, p in enumerate(rows):
        if p is None:
            continue
        i = np.minimum(np.searchsorted(days, p["day"]), len(days) - 1)
        m = days[i] == p["day"]
        for k in out:
            out[k][i[m], j] = p[k][m]
    out["vwap"] = (out["o"] + out["h"] + out["l"] + out["c"]) / 4.0      # as their sp500 loader does
    return out


def load_panel(universe, folder):
    """Panel arrays full and as known at SPLIT, ticker list, sectors. One ticker per cik: the first in universe.json."""
    seen, names, sector, cik = set(), [], [], []
    for u in universe:
        if u["cik"] not in seen:
            seen.add(u["cik"])
            names.append(u["ticker"])
            cik.append(u["cik"])
            sector.append(u["sector"] or "UNKNOWN")
    order = sorted(range(len(names)), key=lambda i: names[i])
    names, sector, cik, parsed, missing = [names[i] for i in order], [sector[i] for i in order], [cik[i] for i in order], [], []
    for t in names:
        try:
            with open(os.path.join(folder, urllib.parse.quote(t, safe="") + ".json"), "rb") as f:
                parsed.append(parse(f.read()))
        except (OSError, KeyError, TypeError, IndexError, json.JSONDecodeError):
            parsed.append(None)
            missing.append(t)
    allday, cnt = np.unique(np.concatenate([p["day"] for p in parsed if p]), return_counts=True)
    days = allday[(cnt >= 100) & (allday >= day_int(FROM)) & (allday <= day_int(LAST))]   # drop stray one-stock dates
    cut = day_int(SPLIT)
    full = wide([p and full_known(p) for p in parsed], days)
    tr = wide([p and as_known(p, cut) for p in parsed], days[days <= cut])
    dates = np.datetime_as_string(days.astype("datetime64[D]"))
    return full, tr, dates, names, sector, missing, cik


# ---- one alpha -------------------------------------------------------------------------------------------------------
class Cached:
    """Lets the image's evaluate_alpha score a factor already computed: same IC and label, no second compute."""
    def __init__(self, reg, fac):
        self.reg, self.fac = reg, fac

    def compute(self, aid, panel):
        return self.fac

    def get(self, aid):
        return self.reg.get(aid)


def label(reg, aid, fac, ret, categorise):
    try:
        from src.factors.factor_analysis_core import evaluate_alpha
        row = evaluate_alpha(Cached(reg, fac), aid, None, ret)
        return {"label": categorise(row), "ic": row["ic_mean"], "ir": row["ir"], "pos": row["ic_positive_ratio"]}
    except RuntimeError as e:
        return {"label": None, "error": str(e)}


def categorise(row):
    """Their rule, copied from src/factors/bench_runner.py, used only if importing bench_runner fails."""
    sd, n = row["ic_std"], row["ic_count"]
    t = row["ic_mean"] / (sd / math.sqrt(n)) if n > 0 and sd > 0 and math.isfinite(sd) else 0.0
    if row["ic_mean"] > 0.02 and row["ic_positive_ratio"] >= 0.55 and abs(t) > 2:
        return "alive"
    return "reversed" if row["ic_mean"] < -0.02 and abs(t) > 2 else "dead"


def work(aid):
    from src.factors.registry import get_default_registry
    reg, nc = get_default_registry(), len(G["otr"])
    try:
        ft, ff = reg.compute(aid, G["ptr"]), reg.compute(aid, G["pfull"])
        cat = G["categorise"]
        out = {"id": aid, "zoo": aid.split("_")[0], "causal": True}
        if G["judge"]:         # same data, only later rows removed: the signal must not move
            out["causal"] = bool(np.allclose(reg.compute(aid, G["pcut"]).to_numpy(float), ff.to_numpy(float)[:nc],
                                             rtol=1e-6, atol=1e-9, equal_nan=True))
        out["choose"] = label(reg, aid, ft.loc[START:SPLIT], G["ret_tr"], cat)
        out["judge"] = label(reg, aid, ff.loc["2021-01-01":], G["ret_full"], cat) if G["judge"] else None
        sf, st = ff.to_numpy(float), ft.to_numpy(float)
        out["arrays"] = run_signals(sf, st, G["ofull"], G["otr"])
        if G["judge"]:
            m = G["mask"]      # membership is applied after the alpha is computed
            out["arrays_c"] = run_signals(np.where(m, sf, np.nan), np.where(m[:nc], st, np.nan), G["ofull"], G["otr"])
            out["scale"] = scale_diff(sf, reg.compute(aid, G["pscale"]).to_numpy(float), G["start_i"])
        return out
    except Exception as e:  # noqa: BLE001 a failed alpha is counted as skipped with its reason
        return {"id": aid, "skip": f"{type(e).__name__}: {str(e)[:200]}"}


# ---- report ----------------------------------------------------------------------------------------------------------
def evaluate(results, dates, judge):
    """Per alpha: side from choosing mean gross, then every number in both periods."""
    ch = (dates >= START) & (dates <= SPLIT)
    ju = dates > SPLIT
    rows = []
    for r in results:
        a = r["arrays"]
        side = 1 if a["gross"][ch].mean() >= 0 else -1
        row = {"id": r["id"], "zoo": r["zoo"], "side": side, "causal": r.get("causal", True)}
        for name, m in (("choose", ch), ("judge", ju)):
            if not m.any():
                continue
            g = side * a["gross"][m]
            row[f"n_{name}"] = int(m.sum())
            row[f"mean_gross_{name}"] = float(g.mean())
            row[f"turnover_{name}"] = float(a["turn"][m].mean())
            row[f"idle_{name}"] = int(a["idle"][m].sum())
            row[f"nopx_{name}"] = int(a["nopx"][m].sum())
            for mult in (0, 1, 2):
                row[f"sharpe_{mult}x_{name}"] = sharpe(net(g, a["turn"][m], mult))
            row[f"label_{name}"] = (r.get(name) or {}).get("label")
        if judge:
            x = net(side * a["gross"][ju], a["turn"][ju], 1)
            row["p"] = newey_west(x)
        rows.append(row)
    return rows


def mix(results, rows, ids, dates, mask, mult, leg=False):
    """Equal-weight daily mix of the chosen alphas, each on its side; leg=True: only the long leg of that side."""
    out = []
    for r, row in zip(results, rows):
        if row["id"] not in ids:
            continue
        a, s = r["arrays"], row["side"]
        g, t = ((a["long_gross"], a["long_turn"]) if s > 0 else (-a["short_gross"], a["short_turn"])) if leg \
            else (s * a["gross"], a["turn"])
        out.append(net(g, t, mult)[mask])
    return np.mean(out, 0)


def noise(n, otr, ofull, seed, member=None):
    rng = np.random.default_rng(seed)
    res = []
    for k in range(n):
        z = rng.standard_normal(ofull.shape)
        z[np.isnan(ofull)] = np.nan
        z = z if member is None else np.where(member, z, np.nan)
        res.append({"id": f"noise_{k}", "zoo": "noise",
                    "arrays": run_signals(z, z[:len(otr)], ofull, otr)})
    return res


def top_mix(results, dates, size=20):
    """Choose-then-judge for one set of results: returns rows, chosen ids and the judged mix summary at 0x 1x 2x."""
    ch, ju = (dates >= START) & (dates <= SPLIT), dates > SPLIT
    rows = evaluate(results, dates, True)
    ranked = sorted(rows, key=lambda r: -np.nan_to_num(r["sharpe_1x_choose"], nan=-9))[:size]
    ids = {r["id"] for r in ranked}
    blocks = [quarter(d) for d in dates[ju]]
    res = {}
    for mult in (0, 1, 2):
        x = mix(results, rows, ids, dates, ju, mult)
        res[f"{mult}x"] = {**summary(x, blocks), "annual_return": float(x.mean() * DAYS), "sharpe": sharpe(x)}
    return rows, ranked, res


def analyse(results, dates, bench):
    """One run: choose the 20 on choosing Sharpe, judge them, count single alphas, long-only against `bench`."""
    ju = dates > SPLIT
    blocks = [quarter(d) for d in dates[ju]]
    rows, ranked, primary = top_mix(results, dates)
    ids = {r["id"] for r in ranked}
    holm, bh = adjust_p([r["p"] for r in rows])
    nets = [net(r["side"] * x["arrays"]["gross"][ju], x["arrays"]["turn"][ju], 1) for r, x in zip(rows, results)]
    for k, (r, x) in enumerate(zip(rows, nets)):
        r["holm"], r["bh"], r["mean_net_1x_judge"] = holm.get(k), bh.get(k), float(x.mean())
    best = int(np.nanargmax([r["sharpe_1x_judge"] for r in rows]))
    spread = float(np.std([moments(x)["daily"] for x in nets], ddof=1))
    bnet = net(bench["gross"], bench["turn"], 1)[ju]
    lo = mix(results, rows, ids, dates, ju, 1, leg=True)
    alive = [r for r in rows if r.get("label_choose") == "alive"]
    count = lambda f: sum(1 for r in rows if f(r))
    return rows, ids, {
        "alphas": len(rows), "primary": primary,
        "primary_pass": bool(primary["1x"]["mean"] > 0 and primary["1x"]["ci95"][0] > 0 and primary["1x"]["p"] < 0.05),
        "chosen": [{k: r.get(k) for k in ("id", "side", "sharpe_1x_choose", "sharpe_1x_judge", "mean_gross_judge")} for r in ranked],
        "single": {"holm_lt_05_positive": count(lambda r: (r["holm"] or 1) < .05 and r["mean_net_1x_judge"] > 0),
                   "bh_lt_05_positive": count(lambda r: (r["bh"] or 1) < .05 and r["mean_net_1x_judge"] > 0),
                   "holm_lt_05_any_sign": count(lambda r: (r["holm"] or 1) < .05),
                   "positive_mean_net_judge": count(lambda r: r["mean_net_1x_judge"] > 0),
                   "best_judging": {"id": rows[best]["id"], "sharpe_1x": rows[best]["sharpe_1x_judge"], "p": rows[best]["p"],
                                    "holm": rows[best]["holm"], "side": rows[best]["side"],
                                    "deflated_sharpe": deflated(moments(nets[best]), len(rows), spread), "spread_daily": spread}},
        "long_only": {"mix_long_leg_1x": {**summary(lo, blocks), "annual_return": float(lo.mean() * DAYS), "sharpe": sharpe(lo)},
                      "equal_weight_universe_1x": {"mean": float(bnet.mean()), "annual_return": float(bnet.mean() * DAYS),
                                                   "sharpe": sharpe(bnet)},
                      "excess_vs_universe": summary(lo - bnet, blocks)},
        "their_labels": {"alive_in_choosing": len(alive), "alive_in_judging_of_those": sum(r.get("label_judge") == "alive" for r in alive)}}


def extras(results, rows, ids, dates, bench):
    """Descriptive: judging mix by calendar year, its correlation with the equal-weight universe, mean without that beta."""
    ju = dates > SPLIT
    x, b = mix(results, rows, ids, dates, ju, 1), bench["gross"][ju]
    yr, beta = np.array([d[:4] for d in dates[ju]]), np.cov(x, b)[0, 1] / b.var(ddof=1)
    resid = x - beta * b
    return {"by_year_1x": {y: {"days": int((yr == y).sum()), "mean": float(x[yr == y].mean()), "sharpe": sharpe(x[yr == y]),
                               "mean_0x": float(mix(results, rows, ids, dates, ju, 0)[yr == y].mean())} for y in sorted(set(yr))},
            "corr_with_universe": float(np.corrcoef(x, b)[0, 1]), "beta": float(beta),
            "mean_after_beta": summary(resid, [quarter(d) for d in dates[ju]])}


def main():
    sys.path.insert(0, os.getcwd())
    import pandas as pd
    from src.factors.registry import get_default_registry
    judge = os.environ.get("JUDGE") == "1"       # without it: choosing only, no price after SPLIT enters
    tag, workers = ("judge" if judge else "smoke"), int(os.environ.get("WORKERS", "6"))
    t0, part = time.time(), os.path.join(OUT, "part_" + ("judge2" if judge else "smoke"))
    os.makedirs(part, exist_ok=True)
    universe = json.load(open(os.path.join(DATA, "events", "universe.json")))
    full, tr, dates, names, sector, missing, ciks = load_panel(universe, os.path.join(DATA, "yahoo"))
    print(f"panel {len(dates)} days {len(names)} tickers, no file for {len(missing)}: {missing}", flush=True)
    if not judge:
        full, dates = tr, dates[:len(tr["o"])]
    nc = int((dates <= SPLIT).sum())
    added = parse_added(open(os.path.join(DATA, "events", "sp500.wiki"), encoding="utf-8").read())
    since = date_added(added, names, ciks)
    unread = [n for n, d in zip(names, since) if d == "1900-01-01"]
    member = member_mask(dates, since)
    membership = {"defaulted_to_1900": len(unread), "defaulted_tickers": unread,
                  "added_after_2012_01_01": sum(d > "2012-01-01" for d in since), "added_after_2021_01_01": sum(d > "2021-01-01" for d in since),
                  "added_after_2012_tickers": [n for n, d in zip(names, since) if d > "2012-01-01"][:400]}
    print({k: v for k, v in membership.items() if "tickers" not in k}, flush=True)
    frame = lambda arr, rows: pd.DataFrame(arr, index=pd.DatetimeIndex(dates[:rows]), columns=names)
    mk = lambda src, rows: {**{n: frame(src[k][:rows], rows) for n, k in
                               (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"), ("volume", "v"), ("vwap", "vwap"))},
                            "sector": pd.DataFrame(np.tile(np.array(sector, object)[None, :], (rows, 1)),
                                                   index=pd.DatetimeIndex(dates[:rows]), columns=names)}
    try:
        from src.factors.bench_runner import categorise as theirs
        how = "bench_runner.categorise"
    except Exception as e:  # noqa: BLE001
        theirs, how = categorise, f"local copy ({type(e).__name__})"
    G.update(ptr=mk(tr, nc), pfull=mk(full, len(dates)), otr=tr["o"], ofull=full["o"], judge=judge, categorise=theirs,
             mask=member, start_i=int((dates >= START).argmax()))
    G["pcut"] = mk(full, nc)
    if judge:       # Deviation 1: each ticker's prices times a constant, volume divided by it
        c = np.exp(np.random.default_rng(SEED).normal(0, 1, len(names)))
        G["pscale"] = mk({k: v * c if k in ("o", "h", "l", "c", "vwap") else v / c for k, v in full.items()}, len(dates))
    G["ret_tr"] = G["ptr"]["close"].pct_change(fill_method=None).shift(-1)
    G["ret_full"] = G["pfull"]["close"].pct_change(fill_method=None).shift(-1)

    reg, skipped, todo, zoo_total = get_default_registry(), [], [], {}
    for z in ZOOS:
        for aid in reg.list(zoo=z):
            m = reg.get(aid).meta
            need = set(m["columns_required"]) | set(m.get("extras_required") or [])
            zoo_total[z] = zoo_total.get(z, 0) + 1
            if need - PRICE:
                skipped.append({"id": aid, "reason": "needs other data: " + ",".join(sorted(need - PRICE))})
            else:
                todo.append(aid)
    todo = todo[:int(os.environ["LIMIT"])] if os.environ.get("LIMIT") else todo
    print(f"{len(todo)} alphas to run, {len(skipped)} skipped for other data; load errors {reg.health()['failed']}", flush=True)

    results, left = [], []
    for aid in todo:
        f = os.path.join(part, aid + ".npz")
        if os.path.exists(f):
            z = np.load(f, allow_pickle=False)
            meta = json.loads(str(z["meta"]))
            results.append({**meta, "arrays": {k: z[k] for k in z.files if k != "meta" and not k.startswith("c_")},
                            "arrays_c": {k[2:]: z[k] for k in z.files if k.startswith("c_")}})
        else:
            left.append(aid)
    print(f"{len(results)} resumed from partial files, {len(left)} to compute", flush=True)
    with ProcessPoolExecutor(workers, mp_context=__import__("multiprocessing").get_context("fork")) as pool:
        for k, fut in enumerate(as_completed([pool.submit(work, a) for a in left]), 1):
            try:
                r = fut.result()
            except Exception as e:  # noqa: BLE001 worker died
                skipped.append({"id": "?", "reason": f"worker died: {e}"})
                continue
            if "skip" in r:
                skipped.append({"id": r["id"], "reason": r["skip"]})
            else:
                np.savez_compressed(os.path.join(part, r["id"] + ".npz"),
                                    meta=json.dumps({x: r[x] for x in r if not x.startswith("arrays")}), **r["arrays"],
                                    **{"c_" + a: v for a, v in r.get("arrays_c", {}).items()})
                results.append(r)
            if k % 20 == 0:
                print(f"{k}/{len(left)} done, {time.time() - t0:.0f}s", flush=True)
    results.sort(key=lambda r: r["id"])
    for s in skipped:
        print("skipped", s, flush=True)

    ch, ju = (dates >= START) & (dates <= SPLIT), dates > SPLIT
    report = {"rules": "PREREG3.md with Deviation 1", "tag": tag, "days": len(dates), "tickers": len(names), "missing_files": missing,
              "label_rule": how, "zoo_total": zoo_total, "ran": len(results), "skipped": skipped,
              "ran_by_zoo": {z: sum(r["zoo"] == z for r in results) for z in ZOOS}, "membership": membership}
    if not judge:
        rows = evaluate(results, dates, False)
        report["choosing_top20"] = sorted(rows, key=lambda r: -np.nan_to_num(r["sharpe_1x_choose"], nan=-9))[:20]
        json.dump(report, open(os.path.join(OUT, "zoo_smoke.json"), "w"), indent=1, default=str)
        print("smoke done", time.time() - t0)
        return

    kept = [r for r in results if r["scale"] <= SCALE_MAX]          # NaN (no position at all) is dropped too
    dropped = sorted(r["id"] for r in results if not r["scale"] <= SCALE_MAX)
    sets = {"A": (results, benchmark(full["o"])),
            "B": (kept, benchmark(full["o"])),
            "C": ([{**r, "arrays": r["arrays_c"]} for r in kept], benchmark(full["o"], member))}
    runs, tables = {}, {}
    for name, (res, bench) in sets.items():
        tables[name], ids, runs[name] = analyse(res, dates, bench)
        runs[name]["ids"] = sorted(ids)
        if name == "C":
            runs[name]["extras"] = extras(res, tables[name], ids, dates, bench)
            cres = sets["C"][0]
            n20 = noise(20, tr["o"], full["o"], SEED + 1, member)
            npool = noise(len(cres), tr["o"], full["o"], SEED + 2, member)
            runs[name]["noise"] = {"twenty_signals": top_mix(n20, dates, 20)[2],
                                   "pool_same_size_as_zoo_top20": top_mix(npool, dates, 20)[2], "pool_size": len(npool)}
        runs[name]["mix_daily"] = {m: mix(res, tables[name], ids, dates, slice(None), m) for m in (0, 1, 2)}
        runs[name]["mix_daily"]["long"] = mix(res, tables[name], ids, dates, slice(None), 1, leg=True)
        runs[name]["mix_daily"]["universe"] = net(bench["gross"], bench["turn"], 1)
    a_ids = set(runs["A"]["ids"])
    report["scale_check"] = {"threshold": SCALE_MAX, "dropped_count": len(dropped), "kept": len(kept), "dropped": dropped,
                             "run_A_chosen_dropped": sorted(a_ids & set(dropped)),
                             "measured": {r["id"]: r["scale"] for r in results}}
    report["not_causal"] = [r["id"] for r in results if not r["causal"]]
    csv_daily = {n: runs[n].pop("mix_daily") for n in runs}
    report["runs"] = runs
    report["wall_seconds"] = time.time() - t0
    json.dump(report, open(os.path.join(OUT, "zoo_report.json"), "w"), indent=1, default=str)
    merged = {r["id"]: {**r, "scale_diff": next(x["scale"] for x in results if x["id"] == r["id"]),
                        "dropped": r["id"] in dropped} for r in tables["A"]}
    for name in ("B", "C"):
        for r in tables[name]:
            merged[r["id"]].update({f"{k}_{name}": r.get(k) for k in ("side", "sharpe_1x_choose", "sharpe_1x_judge", "p", "holm", "bh")})
    cols = sorted({k for r in merged.values() for k in r})
    with open(os.path.join(OUT, "zoo_alphas.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, ["id", "zoo", "side"] + [c for c in cols if c not in ("id", "zoo", "side")])
        w.writeheader()
        w.writerows(merged.values())
    with open(os.path.join(OUT, "zoo_mix_daily.csv"), "w", newline="") as f:
        w = csv.writer(f)
        keys = [(n, k) for n in "ABC" for k in (0, 1, 2, "long", "universe")]
        w.writerow(["date", "period"] + [f"{n}_{k}" for n, k in keys])
        for i in np.flatnonzero(ch | ju):
            w.writerow([dates[i], "choose" if ch[i] else "judge"] + [csv_daily[n][k][i] for n, k in keys])
    print(json.dumps({"scale_check": {k: v for k, v in report["scale_check"].items() if k not in ("measured", "dropped")},
                      "runs": runs}, indent=1, default=str))


if __name__ == "__main__":
    main()
