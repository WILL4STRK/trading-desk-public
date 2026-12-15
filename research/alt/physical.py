"""Physical events at company sites (snow, cold, heat, storms, quakes, FEMA) against stock prices. Rules: PREREG2.md.

Each test turns sites into (ticker, date) events; quant.study does the rest. Run: python -m research.alt.physical"""
import csv
import datetime as dt
import gzip
import io
import json
import re
import sys
import zipfile
import zoneinfo

import numpy as np

from research.alt import DATA, common, quant

EV = DATA / "events"
KM, QUIET, FIRST, LAST = 50.0, 30, "2012-01-01", "2026-12-14"
NOAA = "https://www.ncei.noaa.gov"
SNOW_MM, COLD_C, HEAT_C, STORM_USD, QUAKE_KM = 152.0, -20.0, 38.0, 10e6, 150.0
EASTERN = zoneinfo.ZoneInfo("America/New_York")
ELEMENT = {"SNOW-HQ": "SNOW", "SNOW-SITE": "SNOW", "COLD-SITE": "TMIN", "HEAT-SITE": "TMAX"}


def distance_km(lat, lon, lats, lons):
    """Great-circle distance in km from one point to arrays of points."""
    lat, lon, lats, lons = (np.radians(np.asarray(x, float)) for x in (lat, lon, lats, lons))
    a = np.sin((lats - lat) / 2) ** 2 + np.cos(lat) * np.cos(lats) * np.sin((lons - lon) / 2) ** 2
    return 12742.0 * np.arcsin(np.sqrt(a))


def damage_usd(text):
    """'10.00K', '1.5M', '2B', '0' or '' to dollars. Anything else is 0."""
    m = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*([KMB]?)\s*", text or "", re.I)
    return float(m[1]) * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m[2].upper()] if m else 0.0


def quiet(events, days=QUIET):
    """events (date, site, value) sorted by date. After a kept event the next `days` days are ignored (day days+1 is free)."""
    out, last = [], None
    for e in sorted(events, key=lambda e: e[0]):
        d = dt.date.fromisoformat(e[0])
        if last is None or (d - last).days > days:
            out.append(e)
            last = d
    return out


def eastern_date(stamp):
    """USGS UTC time like 2020-03-18T13:09:31.000Z to the calendar date in US Eastern time."""
    t = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return t.astimezone(EASTERN).date().isoformat()


# ---------- weather ----------

def parse_inventory(text, element_years=(2012, 2026)):
    """ghcnd-inventory.txt to {element: (ids, lats, lons)} for stations covering the element from 2012 to 2026."""
    rows = {e: ([], [], []) for e in ("SNOW", "TMIN", "TMAX")}
    for line in text.splitlines():
        e = line[31:35].strip()
        if e in rows and int(line[36:40]) <= element_years[0] and int(line[41:45]) >= element_years[1]:
            for col, v in zip(rows[e], (line[:11], float(line[12:20]), float(line[21:30]))):
                col.append(v)
    return {e: (c[0], np.array(c[1]), np.array(c[2])) for e, c in rows.items()}


def nearest(inv, element, lat, lon):
    """(station id, km) of the closest station within KM that covers the element, or None."""
    ids, lats, lons = inv[element]
    if not ids:
        return None
    d = distance_km(lat, lon, lats, lons)
    k = int(np.argmin(d))
    return (ids[k], float(d[k])) if d[k] <= KM else None


def parse_daily(raw):
    """NCEI daily-summaries JSON (raw units) to {date: {SNOW mm, TMIN C, TMAX C}}. A missing value is absent, never 0."""
    out = {}
    for r in json.loads(raw) if raw else []:
        v = {}
        for k in ("SNOW", "TMIN", "TMAX"):
            s = (r.get(k) or "").strip()
            if s:
                v[k] = float(s) / (1 if k == "SNOW" else 10)       # snow is mm; temperatures come in tenths of a degree C
        out[r["DATE"]] = v
    return out


def station_days(sid, elements):
    url = (f"{NOAA}/access/services/data/v1?dataset=daily-summaries&stations={sid}&startDate=2011-12-01"
           f"&endDate=2026-12-14&dataTypes={','.join(sorted(elements))}&format=json")
    return parse_daily(common.fetch(url, f"ghcn/{sid}_{'_'.join(sorted(elements))}.json", missing_ok=True))


def weather_days(test, days):
    """Dates (>= FIRST) on which one station's {date: {element: value}} meets the test, with the value."""
    el = ELEMENT[test]
    out = []
    for d, v in days.items():
        if d < FIRST or el not in v:
            continue
        x = v[el]
        if test.startswith("SNOW") and x >= SNOW_MM or test == "COLD-SITE" and x <= COLD_C:
            out.append((d, x))
        elif test == "HEAT-SITE" and x >= HEAT_C:
            prev = [(dt.date.fromisoformat(d) - dt.timedelta(n)).isoformat() for n in (1, 2)]
            if all(days.get(p, {}).get(el, -99) >= HEAT_C for p in prev):      # missing day breaks the run
                out.append((d, x))
    return out


def weather_events(test, sites, inv, cover):
    """{ticker: [(date, site label, value)]} after the quiet period. cover counts sites with and without a station."""
    el, found = ELEMENT[test], {}
    for t, ss in sites.items():
        for s in ss:
            if test == "SNOW-HQ" and s["kind"] != "hq":
                continue
            n = nearest(inv, el, s["lat"], s["lon"])
            cover[test]["sites" if n else "no_station"] += 1
            if n:
                found.setdefault(t, []).append((s, n[0]))
    stations = {sid for v in found.values() for _, sid in v}
    cover[test]["stations"] = len(stations)
    cache = {}
    out = {}
    for t, v in found.items():
        ev = []
        for s, sid in v:
            if sid not in cache:
                cache[sid] = station_days(sid, STATION_ELEMENTS[sid])
            ev += [(d, f"{s['city']},{s['state']}:{sid}", x) for d, x in weather_days(test, cache[sid])]
        if ev:
            out[t] = quiet(ev)
    return out


STATION_ELEMENTS = {}


def plan_stations(sites, inv):
    """Which elements each needed station must be asked for, so one cached file serves every test."""
    for test, el in ELEMENT.items():
        for ss in sites.values():
            for s in ss:
                n = nearest(inv, el, s["lat"], s["lon"]) if test != "SNOW-HQ" or s["kind"] == "hq" else None
                if n:
                    STATION_ELEMENTS.setdefault(n[0], set()).add(el)


# ---------- storms ----------

def storm_files():
    """Newest StormEvents details file per year 2012 and later."""
    page = common.fetch(f"{NOAA}/pub/data/swdi/stormevents/csvfiles/", "storms/index.html").decode("latin-1")
    best = {}
    for name, y, c in re.findall(r"(StormEvents_details-ftp_v1\.0_d(\d{4})_c(\d+)\.csv\.gz)", page):
        if int(y) >= 2012 and c > best.get(y, ("", ""))[1]:
            best[y] = (name, c)
    return [n for n, _ in (best[y] for y in sorted(best))]


def parse_storms(raw, floor=STORM_USD):
    """Storm Events details CSV (gz) to (events with damage >= floor, with coordinates) and the count without any."""
    rows, nocoord = [], 0
    for r in csv.DictReader(io.TextIOWrapper(io.BytesIO(gzip.decompress(raw)), encoding="latin-1")):
        usd = damage_usd(r["DAMAGE_PROPERTY"])
        if usd < floor:
            continue
        pts = [(float(r[a]), float(r[b])) for a, b in (("BEGIN_LAT", "BEGIN_LON"), ("END_LAT", "END_LON")) if r[a] and r[b]]
        if not pts:
            nocoord += 1
            continue
        ym, day = r["END_YEARMONTH"], int(r["END_DAY"])
        rows.append({"date": f"{ym[:4]}-{ym[4:]}-{day:02d}", "pts": pts, "usd": usd, "type": r["EVENT_TYPE"], "id": r["EVENT_ID"]})
    return rows, nocoord


def storm_events(sites, cover):
    rows, nocoord = [], 0
    for name in storm_files():
        r, n = parse_storms(common.fetch(f"{NOAA}/pub/data/swdi/stormevents/csvfiles/{name}", f"storms/{name}"))
        rows += r
        nocoord += n
    cover["STORM-SITE"].update(placeable=len(rows), no_coordinates=nocoord,
                               no_coordinates_share=nocoord / max(1, nocoord + len(rows)))
    pts = [(la, lo, k) for k, r in enumerate(rows) for la, lo in r["pts"]]
    la, lo, ix = (np.array(c) for c in zip(*pts))
    out = {}
    for t, ss in sites.items():
        ev = []
        for s in ss:
            hit = {int(k) for k in ix[distance_km(s["lat"], s["lon"], la, lo) <= KM]}
            ev += [(rows[k]["date"], f"{s['city']},{s['state']}:{rows[k]['type']}{rows[k]['id']}", rows[k]["usd"]) for k in hit]
        if ev:
            out[t] = quiet(ev)
    return out


# ---------- quakes ----------

def quake_events(sites):
    url = ("https://earthquake.usgs.gov/fdsnws/event/1/query?format=csv&starttime=2012-01-01&endtime=2026-12-15"
           "&minmagnitude=5.5&minlatitude=15&maxlatitude=72&minlongitude=-180&maxlongitude=-60&orderby=time-asc&limit=20000")
    q = list(csv.DictReader(io.StringIO(common.fetch(url, "quakes/usgs_m55.csv").decode())))
    la, lo = np.array([float(r["latitude"]) for r in q]), np.array([float(r["longitude"]) for r in q])
    out = {}
    for t, ss in sites.items():
        ev = []
        for s in ss:
            for k in np.nonzero(distance_km(s["lat"], s["lon"], la, lo) <= QUAKE_KM)[0]:
                ev.append((eastern_date(q[k]["time"]), f"{s['city']},{s['state']}:{q[k]['id']}", float(q[k]["mag"])))
        if ev:
            out[t] = quiet(ev)
    return out, len(q)


# ---------- FEMA ----------

def county_table():
    """2023 Census county gazetteer: [(geoid, state abbreviation, lat, lon)] of county internal points."""
    raw = common.fetch("https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2023_Gazetteer/2023_Gaz_counties_national.zip",
                       "census/2023_Gaz_counties_national.zip")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(z.namelist()[0]).decode("latin-1")
    rd = csv.DictReader(io.StringIO(text), delimiter="\t")
    return [(r["GEOID"], r["USPS"], float(r["INTPTLAT"]), float(r[next(k for k in r if k.strip() == "INTPTLONG")]))
            for r in rd]


def site_county(site, counties):
    """GEOID of the county whose centre is nearest the site, among counties of the site's own state. None without a state."""
    c = [x for x in counties if x[1] == site["state"]]
    if not c:
        return None
    d = distance_km(site["lat"], site["lon"], [x[2] for x in c], [x[3] for x in c])
    return c[int(np.argmin(d))][0]


def fema_rows():
    """Every DR declaration row since 2012 as (date, state fips, county fips, incident type, disaster number)."""
    rows, skip = [], 0
    while True:
        url = ("https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries?$filter=declarationType%20eq%20'DR'"
               "%20and%20declarationDate%20ge%20'2012-01-01T00:00:00.000z'&$select=disasterNumber,fipsStateCode,fipsCountyCode,"
               f"declarationDate,incidentType&$orderby=declarationDate,disasterNumber,fipsStateCode,fipsCountyCode&$top=1000&$skip={skip}")
        page = json.loads(common.fetch(url, f"fema/dr_{skip}.json"))["DisasterDeclarationsSummaries"]
        rows += [(r["declarationDate"][:10], r["fipsStateCode"], r["fipsCountyCode"], r["incidentType"], r["disasterNumber"])
                 for r in page]
        if len(page) < 1000:
            return rows
        skip += 1000


def fema_hits(site_geoid, rows):
    """Declarations that cover a county: its own rows, plus statewide rows (county code 000) of its state.
    Connecticut sites get statewide rows only: the two files use different county codes."""
    st, co = site_geoid[:2], site_geoid[2:]
    if st == "09":                      # the 2023 gazetteer has Connecticut planning regions, FEMA still has old counties
        co = "000"
    return [r for r in rows if r[1] == st and r[2] in (co, "000")]


def fema_events(sites, cover, skip_biological=False):
    rows = fema_rows()
    if skip_biological:
        rows = [r for r in rows if r[3] != "Biological"]
    counties, out = county_table(), {}
    for t, ss in sites.items():
        ev = []
        for s in ss:
            g = site_county(s, counties)
            if g is None:
                cover["FEMA-SITE"]["no_county"] += 1
                continue
            ev += [(r[0], f"{s['city']},{s['state']}:{g}:DR{r[4]}:{r[3]}", r[4]) for r in fema_hits(g, rows)]
        if ev:
            out[t] = quiet(ev)
    cover["FEMA-SITE"]["rows"] = len(rows)
    return out


# ---------- run ----------

def load_sites():
    """Headquarters from universe.json, plants from sites.json that the models agreed on (votes >= 2), duplicates dropped."""
    uni = json.loads((EV / "universe.json").read_text())
    extra = json.loads((EV / "sites.json").read_text()) if (EV / "sites.json").exists() else {}
    sites = {}
    for u in uni:
        ss = []
        if u.get("lat") is not None and u.get("lon") is not None:
            ss.append({"city": u["hq_city"], "state": u["hq_state"], "lat": u["lat"], "lon": u["lon"], "kind": "hq"})
        for s in extra.get(u["ticker"], []):
            if s["kind"] == "plant" and (s.get("votes") or 0) < 2:
                continue
            if s.get("lat") is None or s.get("lon") is None:
                continue
            ss.append({"city": s["city"], "state": s["state"], "lat": s["lat"], "lon": s["lon"], "kind": s["kind"]})
        seen, keep = set(), []
        for s in ss:
            k = (round(s["lat"], 2), round(s["lon"], 2))
            if k not in seen:
                seen.add(k)
                keep.append(s)
        if keep:
            sites[u["ticker"]] = keep
    return sites


def flat(by_ticker):
    return sorted((t, d) for t, ev in by_ticker.items() for d, _, _ in ev)


def run():
    sites = load_sites()
    hq = {t: [s for s in ss if s["kind"] == "hq"] for t, ss in sites.items()}
    hq = {t: v for t, v in hq.items() if v}
    cover = {k: {"sites": 0, "no_station": 0, "stations": 0, "no_county": 0}
             for k in ("SNOW-HQ", "SNOW-SITE", "COLD-SITE", "HEAT-SITE", "STORM-SITE", "QUAKE-SITE", "FEMA-SITE")}
    cover["universe"] = {"tickers": len(sites), "sites": sum(map(len, sites.values())), "hq_only": len(hq),
                         "universe_rows_without_any_site": len(json.loads((EV / "universe.json").read_text())) - len(sites)}
    inv = parse_inventory(common.fetch(f"{NOAA}/pub/data/ghcn/daily/ghcnd-inventory.txt", "ghcn/ghcnd-inventory.txt").decode())
    plan_stations(sites, inv)
    ev = {}
    for test in ("SNOW-HQ", "SNOW-SITE", "COLD-SITE", "HEAT-SITE"):
        ev[test] = weather_events(test, hq if test == "SNOW-HQ" else sites, inv, cover)
    ev["STORM-SITE"] = storm_events(sites, cover)
    ev["QUAKE-SITE"], cover["QUAKE-SITE"]["quakes"] = quake_events(sites)
    ev["FEMA-SITE"] = fema_events(sites, cover)
    nobio = fema_events(sites, cover, skip_biological=True)
    cover["FEMA-SITE"]["biological_only_events_removed"] = len(flat(ev["FEMA-SITE"])) - len(flat(nobio))
    with open(EV / "physical_events.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["test", "ticker", "date", "site", "value"])
        for test, by in ev.items():
            for t, es in sorted(by.items()):
                for d, site, v in es:
                    w.writerow([test, t, d, site, v])
    results = [r for test, by in ev.items() for r in quant.study(test, -1, flat(by))]
    quant.save(results, "physical")
    quant.save(quant.study("FEMA-SITE-no-biological", -1, flat(nobio)), "physical_fema_nobio")
    cover["events"] = {test: len(flat(by)) for test, by in ev.items()} | {"FEMA-SITE-no-biological": len(flat(nobio))}
    (EV / "physical_coverage.json").write_text(json.dumps(cover, indent=1))
    json.dump(cover, sys.stdout, indent=1)


if __name__ == "__main__":
    run()
