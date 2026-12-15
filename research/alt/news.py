"""NEWS-STRIKE, NEWS-PLANT, NEWS-CYBER: GDELT DOC 2.0 daily article counts per company. Rules: PREREG2.md.
Run: python -m research.alt.news fetch   (one request per 6 s, resumable, ~450 requests)
     python -m research.alt.news run     (spikes, event study, quant.save(results, "news"))

Limit: the 150 largest companies by median dollar volume of the last 250 sessions, today's S&P 500."""
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np

from research.alt import DATA, common, quant
from research.alt.records import ORDINARY, companies, key

EV, RAW = DATA / "events", DATA / "news"
TOP, GAP, START, END = 150, 6.0, "20170101000000", "20261214235959"
TESTS = {"NEWS-STRIKE": "(strike OR walkout)",
         "NEWS-PLANT": "(fire OR explosion OR shutdown) (plant OR factory OR refinery)",
         "NEWS-CYBER": '(cyberattack OR "data breach" OR hacked OR outage)'}
TAIL = re.compile(r"\s*\([^)]*\)|[ ,]+(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|holdings)\.?$", re.I)


def query_name(name):
    """Display name for the search phrase: 'Adobe Inc.' -> 'Adobe', 'Coca-Cola Company (The)' -> 'Coca-Cola'."""
    old = None
    while old != name:
        old, name = name, TAIL.sub("", name).strip()
    return name


def spikes(days, counts, window=60, factor=5, floor=10):
    """Days with at least `floor` articles and `factor` times the median of the `window` days before (not the day itself)."""
    v = np.asarray(counts, float)
    return [days[i] for i in range(window, len(v)) if v[i] >= floor and v[i] >= factor * np.median(v[i - window:i])]


def parse(raw):
    """(days as ISO text, counts) from a timelinevolraw answer; empty for no articles at all."""
    d = json.loads(raw)
    data = (d.get("timeline") or [{"data": []}])[0]["data"]
    return [f"{x['date'][:4]}-{x['date'][4:6]}-{x['date'][6:8]}" for x in data], [x["value"] for x in data]


def top_companies(universe):
    """([(ticker, name) of the TOP largest], [names skipped because they are ordinary words or too short])."""
    dollars = []
    names = {u["ticker"]: u["name"] for u in universe}
    for tick in dict(companies(universe)):
        b = common.bars(tick)
        if b is not None and len(b["dollars"]) >= 250:
            dollars.append((float(np.median(b["dollars"][-250:])), tick))
    keep, skipped = [], []
    for _, tick in sorted(dollars, reverse=True)[:TOP]:
        n = query_name(names[tick])
        k = key(names[tick])
        if len(n) < 4 or (len(k) == 1 and k[0] in ORDINARY):
            skipped.append(names[tick])
        else:
            keep.append((tick, n))
    return keep, skipped


pace = [GAP]        # seconds before each request; doubles after a 429 and eases back after successes


def get(url, path):
    """Raw JSON bytes, cached. Never caches an error page. Waits long on 429 and gives up after 4 rounds."""
    if path.exists():
        return path.read_bytes()
    for wait in (0, 60, 180, 600, 900):
        time.sleep(wait + pace[0])
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "alt-signals-research/1.0"}),
                                        timeout=120) as r:
                raw = r.read() or b"{}"
            try:
                json.loads(raw)
            except ValueError:
                if b"limit" in raw.lower():
                    raise
                raw = json.dumps({"error": raw[:200].decode("utf-8", "replace")}).encode()      # bad query, not a block
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            pace[0] = max(GAP, pace[0] - 0.5)
            return raw
        except (urllib.error.HTTPError, OSError, ValueError) as e:
            pace[0] = min(2 * pace[0], 60)
            print("retry after", wait, "pace", pace[0], type(e).__name__, getattr(e, "code", ""), flush=True)
    raise RuntimeError("GDELT blocked or failing: stopped")


def fetch():
    universe = json.loads((EV / "universe.json").read_text(encoding="utf-8"))
    keep, skipped = top_companies(universe)
    (EV / "news_top150.json").write_text(json.dumps({"kept": keep, "skipped": skipped}, indent=1), encoding="utf-8")
    print("skipped as ordinary words or too short:", skipped, flush=True)
    for test, words in TESTS.items():
        for tick, name in keep:
            q = urllib.parse.urlencode({"query": f'"{name}" {words}', "mode": "timelinevolraw", "format": "json",
                                        "startdatetime": START, "enddatetime": END})
            get("https://api.gdeltproject.org/api/v2/doc/doc?" + q, RAW / f"{test}_{tick}.json")
        print(test, "done", flush=True)


def run():
    keep = json.loads((EV / "news_top150.json").read_text(encoding="utf-8"))["kept"]
    results, rows, covered = [], [], {}
    for test in TESTS:
        events = []
        for tick, name in keep:
            p = RAW / f"{test}_{tick}.json"
            if p.exists():
                days, counts = parse(p.read_bytes())
                covered[test] = covered.get(test, 0) + 1
                events += [(tick, d) for d in spikes(days, counts)]
                rows += [[test, tick, d, f"{test}_{tick}", name] for d in spikes(days, counts)]
        print(test, "companies read", covered.get(test, 0), "spikes", len(events))
        results += quant.study(test, -1, events)
    quant.save(results, "news")
    with open(EV / "news_events.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["test", "ticker", "date", "source_id", "matched_name"])
        w.writerows(sorted(rows))
    for r in results:
        print(r["test"], r["hold"], "events", r["events"], "dropped", r["dropped"])
        for p in ("dev", "holdout"):
            for k in ("cost1x", "reaction"):
                s = r[p][k]
                print("  ", p, k, {x: s[x] for x in ("n", "blocks", "mean", "ci95", "p")})


if __name__ == "__main__":
    {"fetch": fetch, "run": run}[sys.argv[1]]()
