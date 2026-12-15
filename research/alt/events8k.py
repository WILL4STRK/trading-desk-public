"""Section K: 8-K events (K-bad short, K-earn by reaction). Rules: PREREG.md. Run: python -m research.alt.events8k"""
import bisect
import csv
import datetime as dt
import json
import random
import sys
from collections import Counter
from zoneinfo import ZoneInfo

from research.alt import common

ET = ZoneInfo("America/New_York")
COST, HOLDS, N = 0.0025, (20, 60), 1500            # per side, on the stock
BAD = {"3.01", "4.02", "2.06"}
SPLIT = "2021-12-31"                                # development entries up to here
BASE = "https://data.sec.gov/submissions/"
FRAME = "https://data.sec.gov/api/xbrl/frames/us-gaap/Assets/USD/CY2015Q4I.json"


def universe():
    ciks = sorted({d["cik"] for d in json.loads(common.fetch(FRAME, "sec/frames/Assets_CY2015Q4I.json"))["data"]})
    return random.Random(common.SEED).sample(ciks, N)


def filings(cik):
    """(ticker or None, [(acceptance UTC text, items set)]) of original 8-Ks accepted from 2016-01-01."""
    name = f"CIK{cik:010d}.json"
    main = json.loads(common.fetch(BASE + name, "sec/submissions/" + name))
    pages = [main["filings"]["recent"]] + [
        json.loads(common.fetch(BASE + f["name"], "sec/submissions/" + f["name"]))
        for f in main["filings"].get("files", []) if f["filingTo"] >= "2016-01-01"]
    out = []
    for p in pages:
        for form, acc, items in zip(p["form"], p["acceptanceDateTime"], p["items"]):
            if form == "8-K" and acc and et(acc).date().isoformat() >= "2016-01-01":
                out.append((acc, set(items.split(","))))
    return (main.get("tickers") or [None])[0], sorted(out)


def et(text):
    return dt.datetime.fromisoformat(text).astimezone(ET)


def _cut(t, at):
    """ISO date of the last day whose `at` moment is already past at t."""
    return (t.date() if t.time() >= at else t.date() - dt.timedelta(1)).isoformat()


def entry_after(t):
    """`after` for event_return: the first regular open strictly after t (09:30 ET or later counts as that day's open gone)."""
    return _cut(t, dt.time(9, 30))


def reaction(b, spy, t):
    """(reaction close date, stock return minus SPY from last close before t to first 16:00 close after t) or None."""
    cut = _cut(t, dt.time(16, 0))                    # bars dated <= cut have already closed
    i = bisect.bisect_right(b["date"], cut)
    if i == 0 or i >= len(b["date"]):
        return None
    base, react = b["date"][i - 1], b["date"][i]
    day = dt.date.fromisoformat
    if (day(react) - day(cut)).days > 7 or (day(cut) - day(base)).days > 7:
        return None
    k, m = bisect.bisect_left(spy["date"], base), bisect.bisect_left(spy["date"], react)
    if k >= len(spy["date"]) or m >= len(spy["date"]) or spy["date"][k] != base or spy["date"][m] != react:
        return None
    return react, float(b["close"][i] / b["close"][i - 1] - spy["close"][m] / spy["close"][k])


def excess(direction, ret, bench, mult):
    return direction * (ret - bench) - mult * 2 * COST


class Book:
    def __init__(self):
        self.trades, self.total, self.drops, self.busy, self.near = [], Counter(), {}, {}, Counter()

    def drop(self, key, why):
        self.drops.setdefault(key, Counter())[why] += 1

    def add(self, test, company, ticker, public, b, after, direction, spy, iwm):
        """Open an event at both horizons. b None = no price. Direction None = no trade (small reaction)."""
        for hold in HOLDS:
            key = (test, hold)
            self.total[key] += 1
            if direction is None:
                self.drop(key, "small reaction")
                continue
            r = "no price" if b is None else common.event_return(b, spy, after, hold)
            if isinstance(r, str):
                self.drop(key, r)
                if r == "no price" and ticker is None:
                    self.drop(key, "of which no ticker")
                if r == "no price" and b is not None:        # recycled or short-lived ticker
                    j = bisect.bisect_right(b["date"], after)
                    if j >= len(b["date"]) or (dt.date.fromisoformat(b["date"][j]) - dt.date.fromisoformat(after)).days > 7:
                        self.near[key] += 1
                continue
            if r["entry"] <= self.busy.get((key, company), ""):
                self.drop(key, "overlap")
                continue
            self.busy[(key, company)] = r["exit"]
            r2 = common.event_return(b, iwm, after, hold)
            self.trades.append({"test": test, "hold": hold, "ticker": ticker, "public": public, "entry": r["entry"],
                                "exit": r["exit"], "direction": direction, "ret": r["ret"], "bench": r["bench"],
                                "bench_iwm": r2["bench"] if isinstance(r2, dict) else None, "early_end": r["early_end"]})

    def report(self, split):
        out = {}
        for key in sorted(self.total):
            rows = [t for t in self.trades if (t["test"], t["hold"]) == key]
            drops = dict(self.drops.get(key, {}))
            share = drops.get("no price", 0) / self.total[key]
            res = {"events": self.total[key], "trades": len(rows), "dropped": drops, "no_price_share": share,
                   "void": share > 0.2, "early_end": sum(t["early_end"] for t in rows),
                   "bars_but_none_near_event": self.near[key]}
            for period, pick in (("dev", lambda t: t["entry"] <= split), ("holdout", lambda t: t["entry"] > split)):
                rs = [t for t in rows if pick(t)]
                blocks = [common.quarter(t["entry"]) for t in rs]
                res[period] = {f"spy_{m}x": common.summary(
                    [excess(t["direction"], t["ret"], t["bench"], m) for t in rs], blocks) for m in (0, 1, 2)}
                ok = [(excess(t["direction"], t["ret"], t["bench_iwm"], 1), q) for t, q in zip(rs, blocks)
                      if t["bench_iwm"] is not None]
                res[period]["iwm_1x"] = common.summary([v for v, _ in ok], [q for _, q in ok])
            out[f"{key[0]}-{key[1]}"] = res
        return out

    def write(self, name, split):
        out = common.DATA / "out"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{name}.json").write_text(json.dumps(self.report(split), indent=1))
        with open(out / f"{name}_trades.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["test", "hold", "ticker", "public", "entry", "exit", "direction", "ret", "bench", "excess"])
            for t in self.trades:
                w.writerow([t["test"], t["hold"], t["ticker"], t["public"], t["entry"], t["exit"], t["direction"],
                            t["ret"], t["bench"], excess(t["direction"], t["ret"], t["bench"], 1)])


def main():
    spy, iwm = common.bars("SPY"), common.bars("IWM")
    book, ciks = Book(), universe()
    for n, cik in enumerate(ciks):
        ticker, events = filings(cik)
        b = common.bars(ticker) if ticker else None
        for acc, items in events:
            t = et(acc)
            if items & BAD:
                book.add("K-bad", cik, ticker, acc, b, entry_after(t), -1, spy, iwm)
            if "2.02" in items:
                r = reaction(b, spy, t) if b is not None else None
                if r is None:
                    book.add("K-earn", cik, ticker, acc, None, None, 1, spy, iwm)    # no price
                else:
                    d = 1 if r[1] >= 0.05 else -1 if r[1] <= -0.05 else None
                    book.add("K-earn", cik, ticker, acc, b, r[0], d, spy, iwm)
        if n % 100 == 99:
            print(n + 1, "companies", len(book.trades), "trades", file=sys.stderr, flush=True)
    book.write("k", SPLIT)


if __name__ == "__main__":
    main()
