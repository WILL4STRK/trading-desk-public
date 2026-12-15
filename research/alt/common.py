"""Shared pieces for research/alt: cached downloads, Yahoo daily bars, block bootstrap. Rules: PREREG.md."""
import bisect
import datetime as dt
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

DATA = Path(os.environ.get("ALT_DATA", r"C:\Trading\research\alt"))
SEED, DRAWS = 20261215, 10000
_lock, _last = threading.Lock(), {}


def fetch(url, path, agent="alt-signals-research/1.0", gap=0.2, missing_ok=False):
    """Bytes of url, kept raw at DATA/path. One request per `gap` seconds per host. 404 is cached as an empty file."""
    path = DATA / path
    if path.exists():
        raw = path.read_bytes()
        if raw or missing_ok:
            return raw
    host = urllib.parse.urlsplit(url).netloc
    for attempt in range(5):
        with _lock:
            at = max(time.monotonic(), _last.get(host, 0) + gap)
            _last[host] = at
        time.sleep(max(0, at - time.monotonic()))
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": agent}), timeout=60) as r:
                raw = r.read()
            break
        except urllib.error.HTTPError as e:
            if e.code == 404 and missing_ok:
                raw = b""
                break
            if e.code not in (429, 500, 502, 503, 504) or attempt == 4:
                raise
        except OSError:
            if attempt == 4:
                raise
        time.sleep(5 * 2 ** attempt)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{threading.get_ident()}.tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)
    return raw


def parse_bars(raw):
    """Yahoo chart JSON to date, open, close (split and dividend adjusted), raw_close (as traded), dollars; or None."""
    result = (json.loads(raw)["chart"].get("result") or [None])[0] if raw else None
    if not result or not result.get("timestamp"):
        return None
    q = result["indicators"]["quote"][0]
    adj = result["indicators"]["adjclose"][0]["adjclose"]
    offset = result["meta"].get("gmtoffset", 0)
    rows = {}
    for t, o, c, v, a in zip(result["timestamp"], q["open"], q["close"], q["volume"], adj):
        if o and c and a and o > 0 and c > 0:
            day = dt.datetime.fromtimestamp(t + offset, dt.timezone.utc).date().isoformat()
            rows[day] = (o * a / c, a, c, c * (v or 0))
    if not rows:
        return None
    days = sorted(rows)
    op, cl, split_close, dollars = (np.array(x, float) for x in zip(*(rows[d] for d in days)))
    factor = np.ones(len(days))
    for s in (result.get("events", {}).get("splits") or {}).values():
        day = dt.datetime.fromtimestamp(s["date"] + offset, dt.timezone.utc).date().isoformat()
        factor[:bisect.bisect_left(days, day)] *= s["numerator"] / s["denominator"]
    return {"date": days, "open": op, "close": cl, "raw_close": split_close * factor, "dollars": dollars}


def bars(symbol):
    end = int(dt.datetime(2026, 12, 15, tzinfo=dt.timezone.utc).timestamp())
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
           f"?period1=946684800&period2={end}&interval=1d&events=split%2Cdiv")
    safe = urllib.parse.quote(symbol, safe="")
    return parse_bars(fetch(url, f"yahoo/{safe}.json", agent="Mozilla/5.0", gap=0.35, missing_ok=True))


def event_return(b, bench, after, hold):
    """First open strictly after ISO date `after`, close of session `hold`. Dict with gross returns, or a drop reason."""
    i = bisect.bisect_right(b["date"], after)
    if i < 20 or i >= len(b["date"]):
        return "no price"
    if (dt.date.fromisoformat(b["date"][i]) - dt.date.fromisoformat(after)).days > 7:
        return "no price"
    if b["raw_close"][i - 1] < 5 or np.median(b["dollars"][i - 20:i]) < 1e6:
        return "filter"
    k = bisect.bisect_left(bench["date"], b["date"][i])
    if k + hold > len(bench["date"]):
        return "not finished"
    end = bench["date"][k + hold - 1]
    j = bisect.bisect_right(b["date"], end) - 1        # delisted early: last close it had
    return {"entry": b["date"][i], "exit": b["date"][j], "early_end": b["date"][j] != end,
            "ret": float(b["close"][j] / b["open"][i] - 1),
            "bench": float(bench["close"][k + hold - 1] / bench["open"][k] - 1)}


def summary(values, blocks):
    """Mean, 95% interval and two-sided p, resampling whole blocks (quarters or seasons)."""
    x = np.asarray(values, float)
    if not len(x):
        return {"n": 0, "blocks": 0, "mean": None, "median": None, "win": None, "ci95": None, "p": None}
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


def quarter(day):
    return f"{day[:4]}Q{(int(day[5:7]) + 2) // 3}"
