"""Daily raw snapshots for sources with no free point-in-time history (PREREG.md section C). Claims no signal.
Not collected on purpose: Google Trends, retailer price pages, store locators (no official free API, scraping breaks their terms).
Run once a day: python -m research.alt.collect   (add --summary to print a table from saved files)."""
import datetime as dt
import hashlib
import json
import sys
import time
import urllib.request
from pathlib import Path

from research.alt import DATA  # not common: the scheduled task has no numpy

urlopen = urllib.request.urlopen  # tests patch this
GAP = 0.3
AGENT = "alt-signals-research/1.0"

GREENHOUSE = {"ABNB": "airbnb", "COIN": "coinbase", "HOOD": "robinhood", "DDOG": "datadog", "NET": "cloudflare",
              "TWLO": "twilio", "PINS": "pinterest", "LYFT": "lyft", "DBX": "dropbox", "OKTA": "okta",
              "MDB": "mongodb", "DUOL": "duolingo", "RDDT": "reddit", "RBLX": "roblox"}
LEVER = {"PLTR": "palantir"}
APPS = "https://rss.marketingtools.apple.com/api/v2/us/apps/{}/50/apps.json"
POINTS = {"us": {"IA": (42.0, -93.5), "IL": (40.5, -89.0), "MN": (45.0, -94.5), "IN": (40.3, -86.1),
                 "NE": (41.2, -98.0), "OH": (40.4, -82.8), "SD": (44.3, -99.4), "MO": (38.6, -92.5)},
          "br": {"MT": (-13.0, -56.0), "PR": (-24.5, -51.5), "RS": (-29.0, -53.0), "GO": (-16.0, -49.5),
                 "MS": (-20.5, -54.5)}}
FRED = ["DGS10", "DGS2", "ICSA", "UMCSENT", "RSAFS"]
JET_BOXES = {"TEB": (40.85, -74.06), "HPN": (41.07, -73.71), "VNY": (34.21, -118.49)}  # only a count per box is ever derived
BOX = 0.12


def pulls():
    for t, b in GREENHOUSE.items():
        yield "jobs", t, f"https://boards-api.greenhouse.io/v1/boards/{b}/jobs"
    for t, b in LEVER.items():
        yield "jobs", t, f"https://api.lever.co/v0/postings/{b}?mode=json"
    for k in ("top-free", "top-paid"):
        yield "apps", k, APPS.format(k)
    for country, pts in POINTS.items():
        for st, (la, lo) in pts.items():
            yield "weather", f"{country}_{st}", (f"https://api.open-meteo.com/v1/forecast?latitude={la}&longitude={lo}"
                    "&daily=temperature_2m_max,precipitation_sum&forecast_days=16&timezone=UTC")
    for s in FRED:
        yield "fred", s, f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={s}"
    for n, (la, lo) in JET_BOXES.items():
        yield "opensky", n, (f"https://opensky-network.org/api/states/all?lamin={la-BOX}&lomin={lo-BOX}"
                             f"&lamax={la+BOX}&lomax={lo+BOX}")


def run(now=None):
    """Pull everything not yet saved today. Returns number of failures."""
    start = now or dt.datetime.now(dt.timezone.utc)
    day = start.date().isoformat()
    root = DATA / "snapshots"
    root.mkdir(parents=True, exist_ok=True)
    failed = 0
    for source, name, url in pulls():
        path = root / day / source / (name + ".json")
        if path.exists():
            continue
        status, raw = None, b""
        try:
            time.sleep(GAP)
            # FRED stalls on a custom agent name; Python's standard one works
            with urlopen(urllib.request.Request(url, headers={} if source == "fred" else {"User-Agent": AGENT}), timeout=60) as r:
                status, raw = r.status, r.read()
            if status != 200:
                raise OSError(f"status {status}")
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "xb") as f:  # x: never overwrite
                f.write(raw)
        except Exception as e:
            failed += 1
            status = getattr(e, "code", None) or f"error: {type(e).__name__}: {e}"
        line = {"utc": (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds"), "source": source, "name": name, "url": url,
                "status": status, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        with open(root / "log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    return failed


def latest(source):
    """(date, dir) of the newest snapshot folder holding this source, or None."""
    days = sorted(d for d in (DATA / "snapshots").glob("*/" + source) if d.is_dir())
    return (days[-1].parent.name, days[-1]) if days else None


def load(d, name):
    return (d / (name + ".json")).read_text(encoding="utf-8")


def summary():
    out = []
    if x := latest("jobs"):
        day, d = x
        out.append(f"JOBS open postings ({day})")
        for f in sorted(d.glob("*.json")):
            j = json.loads(f.read_text(encoding="utf-8"))
            out.append(f"  {f.stem:6} {len(j['jobs'] if isinstance(j, dict) else j)}")
    if x := latest("apps"):
        day, d = x
        for k in ("top-free", "top-paid"):
            if (d / (k + ".json")).exists():
                names = [a["name"] for a in json.loads(load(d, k))["feed"]["results"][:10]]
                out.append(f"APPS {k} top 10 ({day}): " + "; ".join(names))
    if x := latest("weather"):
        day, d = x
        for c, label in (("us", "US"), ("br", "Brazil")):
            rain, tmax = [], []
            for f in d.glob(c + "_*.json"):
                v = json.loads(f.read_text(encoding="utf-8"))["daily"]
                rain.append(sum(p or 0 for p in v["precipitation_sum"]))
                tmax.append(sum(v["temperature_2m_max"]) / len(v["temperature_2m_max"]))
            if rain:
                out.append(f"WEATHER {label} next 16d ({day}, {len(rain)} points): rain total mean {sum(rain)/len(rain):.1f} mm, "
                           f"mean max temp {sum(tmax)/len(tmax):.1f} C")
    if x := latest("fred"):
        day, d = x
        out.append(f"FRED latest ({day} snapshot)")
        for f in sorted(d.glob("*.json")):
            rows = [r.split(",") for r in f.read_text(encoding="utf-8").strip().splitlines()[1:]]
            rows = [r for r in rows if len(r) == 2 and r[1] not in ("", ".")]
            out.append(f"  {f.stem:8} {rows[-1][1]} on {rows[-1][0]}" if rows else f"  {f.stem:8} no value")
    if x := latest("opensky"):
        day, d = x
        out.append(f"AIRCRAFT in box ({day})")
        for f in sorted(d.glob("*.json")):
            out.append(f"  {f.stem:4} {len(json.loads(f.read_text(encoding='utf-8')).get('states') or [])}")
    print("\n".join(out) or "no snapshots")


if __name__ == "__main__":
    if "--summary" in sys.argv:
        summary()
    else:
        n = run()
        print(f"failed pulls: {n}; log: {DATA / 'snapshots' / 'log.jsonl'}")
        sys.exit(1 if n else 0)
