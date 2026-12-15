"""Round 2 primary tests (PREREG2.md): 8K-*, KEV, RAIL, FIRE-SITE, UNION. Run: NV_RPM=12 python -m research.alt.round2"""
import csv
import datetime as dt
import io
import json
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request
import uuid
from collections import Counter

os.environ.setdefault("NV_RPM", "12")
import numpy as np

from research.alt import DATA, common, quant
from research.alt.events8k import entry_after, et
from research.alt.physical import distance_km, load_sites, quiet, KM
from research.alt.records import ASK_FIRM, EXTRA, companies, match_source

EV = DATA / "events"
SUB = "https://data.sec.gov/submissions/"
ITEMS = {"8K-EXEC": "5.02", "8K-LAYOFF": "2.05", "8K-IMPAIR": "2.06", "8K-CYBER": "1.05"}
RAIL = {"CSX": "CSX", "NS": "NSC", "UP": "UNP"}
SOC = "https://data.transportation.gov/resource/85tf-25kj.json"
FIRE = "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations/FeatureServer/0/query"
KEV = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
UA = {"User-Agent": "alt-signals-research/1.0"}


def write(path, raw):
    path = DATA / path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)


# ---------- 8-K ----------

def eightk(filings):
    """filings: (form, acceptance text, items text). [(test, public date, acceptance)] for original 8-Ks only.
    Public date: Eastern date of acceptance, one day back when accepted before 09:30 (events8k.entry_after)."""
    out = []
    for form, acc, items in filings:
        if form != "8-K" or not acc:
            continue
        got, t = set(items.split(",")), et(acc)
        for test, item in ITEMS.items():
            if item in got and not (test == "8K-EXEC" and "2.02" in got):
                out.append((test, entry_after(t), acc))
    return out


def sec_filings(cik):
    """All 8-K rows (form, acceptance, items) accepted from 2012-01-01, from the main file and its older pages."""
    main = json.loads(common.fetch(f"{SUB}CIK{cik}.json", f"events/sec_sub/{cik}.json", missing_ok=True) or b"{}")
    if not main:
        return []
    pages = [main["filings"]["recent"]]
    for f in main["filings"].get("files", []):
        if f["filingTo"] >= "2012-01-01":
            pages.append(json.loads(common.fetch(SUB + f["name"], "events/sec_sub/" + f["name"])))
    return [row for p in pages for row in zip(p["form"], p["acceptanceDateTime"], p["items"]) if row[0] in ("8-K", "8-K/A")]


def run_8k(universe, cover):
    tick = {}
    for u in universe:
        tick.setdefault(u["cik"], u["ticker"])
    ev, empty, total, amend = {t: [] for t in ITEMS}, Counter(), Counter(), 0
    for cik, ticker in tick.items():
        rows = sec_filings(cik)
        amend += sum(r[0] == "8-K/A" for r in rows)
        for form, acc, items in rows:
            if form == "8-K" and acc and acc[:4] >= "2012":
                y = et(acc).year
                total[y] += 1
                empty[y] += items == ""
        for test, d, acc in eightk(rows):
            if d >= "2012-01-01":
                ev[test].append((ticker, d, acc, ""))
    cover["8K"] = {"companies": len(tick), "8-K/A_skipped": amend, "8-K by year": dict(total),
                   "8-K with empty items by year": dict(empty)}
    return ev


# ---------- KEV, UNION (names) ----------

def name_ctx(universe):
    comps = companies(universe)
    names = {u["ticker"]: f'{u["name"]} ({u["ticker"]})' for u in universe}
    names.update({t: f'{names[t]} also known as {" ".join(k)}' for t, k in EXTRA})
    return comps, {"names": names}


def kev_rows():
    d = json.loads(common.fetch(KEV, "events/kev.json", agent="alt-signals-research/1.0"))
    return [{"name": v["vendorProject"], "date": v["dateAdded"], "id": v["cveID"]} for v in d["vulnerabilities"]
            if v["dateAdded"] >= "2021-11-01"]


def nlrb_csv():
    """The site's own Download CSV button: start a job, poll it, fetch the file. Cached whole."""
    path = DATA / "events/nlrb_elections.csv"
    if path.exists():
        return path.read_bytes()
    page = "https://www.nlrb.gov/reports/graphs-data/recent-election-results"
    html = urllib.request.urlopen(urllib.request.Request(page, headers=UA), timeout=60).read().decode()
    cache, tok = re.search(r'data-cacheid="([^"]+)"', html).group(1), str(uuid.uuid4())

    def get(p):
        return urllib.request.urlopen(urllib.request.Request("https://www.nlrb.gov" + p, headers=dict(UA, Cookie="nlrb-dl-sessid=" + tok)), timeout=120)
    d = json.loads(get(f"/nlrb-downloads/start-download/recent_election_results/{cache}/{tok}").read())["data"]
    while not d["finished"]:
        time.sleep(1)
        d = json.loads(get("/nlrb-downloads/progress/" + str(d["id"])).read())["data"]
    for attempt in range(5):
        try:
            raw = get(d["filename"]).read()
            break
        except OSError:
            if attempt == 4:
                raise
            time.sleep(3)
    write("events/nlrb_elections.csv", raw)
    return raw


def union_rows(raw):
    """Rows of the NLRB export: employer name, tally date, case number. Tally dates are m/d/Y."""
    out = []
    for r in csv.DictReader(io.StringIO(raw.decode("utf-8", "replace"))):
        try:
            d = dt.datetime.strptime(r["Tally Date"], "%m/%d/%Y").date().isoformat()
        except ValueError:
            continue
        out.append({"name": r["Case Name"], "date": d, "id": r["Case Number"] + "/" + r["Tally Type"]})
    return out


# ---------- RAIL ----------

def rail_events(rows):
    """[(ticker, accident date, key)]: reporting railroad CSX, NS or UP, total damage >= $1 million; rows sharing
    a railroad and incident key are one accident."""
    seen, out = set(), []
    for r in rows:
        t = RAIL.get(r.get("reportingrailroadcode"))
        if not t or float(r.get("totaldamagecost") or 0) < 1e6:
            continue
        k = (t, r.get("incidentkey") or r.get("reportkey") or r["accidentnumber"])
        if k not in seen:
            seen.add(k)
            out.append((t, r["date"][:10], k[1]))
    return out


def rail_rows():
    out, off = [], 0
    while True:
        q = {"$where": "date >= '2012-01-01' AND reportingrailroadcode in('CSX','NS','UP')", "$order": "date,accidentnumber",
             "$limit": 5000, "$offset": off,
             "$select": "reportingrailroadcode,incidentkey,reportkey,accidentnumber,date,totaldamagecost,stateabbr,countyname"}
        page = json.loads(common.fetch(f"{SOC}?{urllib.parse.urlencode(q)}", f"events/rail/{off}.json"))
        out += page
        if len(page) < 5000:
            return out
        off += 5000


# ---------- FIRE-SITE ----------

def fire_rows():
    out, off = [], 0
    while True:
        q = {"where": "IncidentTypeCategory='WF' AND IncidentSize>=10000 AND FireDiscoveryDateTime>=DATE '2012-01-01'",
             "outFields": "UniqueFireIdentifier,IncidentName,IncidentSize,FireDiscoveryDateTime,InitialLatitude,InitialLongitude",
             "returnGeometry": "false", "orderByFields": "OBJECTID", "resultOffset": off, "resultRecordCount": 2000, "f": "json"}
        page = json.loads(common.fetch(f"{FIRE}?{urllib.parse.urlencode(q)}", f"events/fire/{off}.json"))["features"]
        out += [p["attributes"] for p in page]
        if len(page) < 2000:
            return out
        off += 2000


def fire_events(fires, sites, shift=3):
    """{ticker: [(date, site, acres)]}: a fire within KM of a site is public `shift` days after discovery; 30-day quiet period per stock."""
    flat = [(t, s) for t, ss in sites.items() for s in ss]
    la, lo = (np.array([s[k] for _, s in flat]) for k in ("lat", "lon"))
    out = {}
    for f in fires:
        if f.get("InitialLatitude") is None or f.get("InitialLongitude") is None or not f.get("FireDiscoveryDateTime"):
            continue
        day = dt.datetime.fromtimestamp(f["FireDiscoveryDateTime"] / 1000, dt.timezone.utc).date() + dt.timedelta(shift)
        for k in np.nonzero(distance_km(f["InitialLatitude"], f["InitialLongitude"], la, lo) <= KM)[0]:
            t, s = flat[k]
            out.setdefault(t, []).append((day.isoformat(), f"{s['city']},{s['state']}:{f['UniqueFireIdentifier']}", f["IncidentSize"]))
    return {t: quiet(e) for t, e in out.items()}


# ---------- run ----------

def main():
    universe = json.loads((EV / "universe.json").read_text(encoding="utf-8"))
    cover, ev = {}, {}
    ev.update(run_8k(universe, cover))
    comps, cache = name_ctx(universe)
    tables = []
    kev = kev_rows()
    kept, t = match_source("KEV", kev, comps, ASK_FIRM, True, (), cache)
    ev["KEV"], tables = [(a, b, c, d) for a, b, c, d in kept], tables + t
    raw = nlrb_csv()
    rows = union_rows(raw)
    cover["UNION"] = {"rows": len(rows), "first": min(r["date"] for r in rows), "last": max(r["date"] for r in rows),
                      "rows 2012+": sum(r["date"] >= "2012-01-01" for r in rows)}
    kept, t = match_source("UNION", [r for r in rows if r["date"] >= "2012-01-01"], comps, ASK_FIRM, True, (), cache)
    ev["UNION"], tables = list(kept), tables + t
    (EV / "round2_matches.json").write_text(json.dumps(tables, indent=0), encoding="utf-8")
    rail = rail_rows()
    ev["RAIL"] = [(t, d, k, "") for t, d, k in rail_events(rail)]
    cover["RAIL"] = {"rows": len(rail), "events": len(ev["RAIL"])}
    fires = fire_rows()
    fe = fire_events(fires, load_sites())
    ev["FIRE-SITE"] = [(t, d, s, f"{a:.0f} acres") for t, es in fe.items() for d, s, a in es]
    yrs = Counter(dt.datetime.fromtimestamp(f["FireDiscoveryDateTime"] / 1000, dt.timezone.utc).year for f in fires if f.get("FireDiscoveryDateTime"))
    cover["FIRE-SITE"] = {"fires": len(fires), "by year": dict(sorted(yrs.items())), "no coordinates": sum(f.get("InitialLatitude") is None for f in fires)}
    with open(EV / "round2_events.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["test", "ticker", "date", "source_id", "detail"])
        for test, rows in ev.items():
            w.writerows([test, t, d, i, x] for t, d, i, x in sorted(rows))
    results = [r for test in ("8K-EXEC", "8K-LAYOFF", "8K-IMPAIR", "8K-CYBER", "KEV", "RAIL", "FIRE-SITE", "UNION")
               for r in quant.study(test, -1, [(t, d) for t, d, *_ in ev[test]])]
    quant.save(results, "round2")
    cover["events"] = {k: len(v) for k, v in ev.items()}
    (EV / "round2_coverage.json").write_text(json.dumps(cover, indent=1), encoding="utf-8")
    json.dump(cover, sys.stdout, indent=1)
    print()
    for r in results:
        print(r["test"], r["hold"], "events", r["events"], "dropped", r["dropped"])
        for p in ("dev", "holdout"):
            for k in ("cost1x", "reaction"):
                s = r[p][k]
                print("  ", p, k, {x: s[x] for x in ("n", "blocks", "mean", "ci95", "p")})
    r = random.Random(3)
    yes = [x for x in tables if x["votes"] >= 2]
    print("--- 20 matches (source | record name | ticker | votes)")
    for x in r.sample(yes, min(20, len(yes))):
        print(x["source"], "|", x["name"][:80], "|", x["ticker"], "|", x["votes"])


if __name__ == "__main__":
    main()
