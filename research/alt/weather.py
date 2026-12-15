"""W: NASA POWER weather stress vs SOYB / ZS=F, weekly decisions. Rules: PREREG.md section W."""
import datetime as dt
import json
import sys

import numpy as np

from research.alt import common

DAY0, DAY1 = dt.date(1981, 1, 1), dt.date(2026, 12, 31)
POINTS = {  # (country, lat, lon): middle of the state's soybean area
    "IA": ("US", 42.0, -93.5), "IL": ("US", 40.5, -89.0), "MN": ("US", 44.0, -94.5), "IN": ("US", 40.5, -86.5),
    "NE": ("US", 41.0, -97.5), "OH": ("US", 40.5, -83.5), "SD": ("US", 44.0, -98.0), "MO": ("US", 39.0, -92.5),
    "MT": ("BR", -12.5, -56.0), "PR": ("BR", -24.5, -51.5), "RS": ("BR", -28.5, -53.5), "GO": ("BR", -17.5, -51.0),
    "MS": ("BR", -21.5, -54.5)}
VARS = ("PRECTOTCORR", "T2M_MAX", "GWETROOT")
SPLIT, COST, MIN_YEARS = "2019-06-30", 0.001, 15


def parse_point(raw):
    """POWER JSON to {var: float array by day since DAY0}; -999 and absent days are NaN."""
    par = json.loads(raw)["properties"]["parameter"]
    out = {}
    for v in VARS:
        a = np.full((DAY1 - DAY0).days + 1, np.nan)
        for k, x in par[v].items():
            if x != -999:
                a[(dt.date(int(k[:4]), int(k[4:6]), int(k[6:])) - DAY0).days] = x
        out[v] = a
    return out


def load_points():
    pts = {}
    for name, (_, lat, lon) in POINTS.items():
        url = ("https://power.larc.nasa.gov/api/temporal/daily/point?parameters=PRECTOTCORR,T2M_MAX,GWETROOT"
               f"&community=AG&longitude={lon}&latitude={lat}&start=19810101&end=20261207&format=JSON")
        pts[name] = parse_point(common.fetch(url, f"power/{name}.json"))
    return pts


def shift_year(d, years):
    try:
        return d.replace(year=d.year - years)
    except ValueError:                                   # 29 Feb
        return d.replace(year=d.year - years, day=28)


def window(a, v, end):
    """Statistic of the 30 days ending `end`: precipitation sum, others mean. NaN if any day is missing."""
    i = (end - DAY0).days
    if i < 29 or i >= len(a):
        return np.nan
    x = a[i - 29:i + 1]
    return x.sum() if v == "PRECTOTCORR" else x.mean()


def stress(pts, day, country):
    """Mean over the country's points of (z_temp - z_rain - z_soil)/3, z against earlier years' same window. None if not computable."""
    end = day - dt.timedelta(7)
    sub = []
    for n, p in pts.items():
        if POINTS[n][0] != country:
            continue
        z = {}
        for v in VARS:
            now = window(p[v], v, end)
            base = np.array([window(p[v], v, shift_year(end, k)) for k in range(1, end.year - 1981 + 2)])
            base = base[~np.isnan(base)]
            if np.isnan(now) or len(base) < MIN_YEARS or base.std(ddof=1) == 0:
                return None
            z[v] = (now - base.mean()) / base.std(ddof=1)
        sub.append((z["T2M_MAX"] - z["PRECTOTCORR"] - z["GWETROOT"]) / 3)
    return float(np.mean(sub))


def decisions(dates):
    """Last session of each ISO week (Thursday when Friday is a holiday)."""
    last = {}
    for i, d in enumerate(dates):
        last[dt.date.fromisoformat(d).isocalendar()[:2]] = i
    return sorted(last.values())


def country_season(day):
    """('US'|'BR', season label) for a decision date, or None outside the windows."""
    if day.month in (7, 8):
        return "US", str(day.year)
    if day.month in (12, 1, 2):
        return "BR", str(day.year + (day.month == 12))
    return None


def trade(b, i, direction):
    """Entry next open, exit close of 5th session. None if not in the data."""
    if i + 5 >= len(b["date"]):
        return None
    ent, ext = i + 1, i + 5
    return b["date"][ent], b["date"][ext], float(direction * (b["close"][ext] / b["open"][ent] - 1))


def run_instrument(b, pts, cache):
    rows, skipped = [], 0
    for i in decisions(b["date"]):
        day = dt.date.fromisoformat(b["date"][i])
        cs = country_season(day)
        if not cs:
            continue
        if day not in cache:
            cache[day] = stress(pts, day, cs[0])
        s = cache[day]
        if s is None:
            skipped += 1
            continue
        d = 1 if s > 0.5 else -1 if s < -0.5 else 0
        t = trade(b, i, d) if d else (None, None, None)
        if d and t is None:
            continue
        h = trade(b, i, 1)
        rows.append({"date": day.isoformat(), "country": cs[0], "season": cs[1], "stress": s, "direction": d,
                     "entry": t[0], "exit": t[1], "ret": t[2], "hold": h and h[2]})
    return rows, skipped


def summarise(rows):
    out = {"counts": {n: sum(r["direction"] == d for r in rows) for n, d in (("long", 1), ("short", -1), ("flat", 0))}}
    tr = [r for r in rows if r["direction"]]
    for k in (0, 1, 2):
        out[f"cost{k}x"] = common.summary([r["ret"] - 2 * COST * k for r in tr], [r["country"] + r["season"] for r in tr])
    hold = [r for r in rows if r["hold"] is not None]
    out["always_long_same_weeks"] = common.summary([r["hold"] for r in hold], [r["country"] + r["season"] for r in hold])
    out["by_country_1x"] = {c: common.summary([r["ret"] - 2 * COST for r in tr if r["country"] == c],
                                              [r["season"] for r in tr if r["country"] == c]) for c in ("US", "BR")}
    return out


def main():
    pts, result, allrows = load_points(), {}, []
    cache = {}
    for sym in ("SOYB", "ZS=F"):
        rows, skipped = run_instrument(common.bars(sym), pts, cache)
        result[sym] = {"stress_not_computable": skipped,
                       "dev": summarise([r for r in rows if r["date"] <= SPLIT]),
                       "holdout": summarise([r for r in rows if r["date"] > SPLIT])}
        allrows += [dict(r, instrument=sym) for r in rows]
    out = common.DATA / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "w.json").write_text(json.dumps(result, indent=1))
    with open(out / "w_trades.csv", "w") as f:
        f.write("instrument,date,country,season,stress,direction,entry,exit,ret,net\n")
        for r in allrows:
            net = "" if r["ret"] is None else f"{r['ret'] - 2 * COST:.6f}"
            ret = "" if r["ret"] is None else f"{r['ret']:.6f}"
            f.write(f"{r['instrument']},{r['date']},{r['country']},{r['season']},{r['stress']:.4f},{r['direction']},"
                    f"{r['entry'] or ''},{r['exit'] or ''},{ret},{net}\n")
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    sys.exit(main())
