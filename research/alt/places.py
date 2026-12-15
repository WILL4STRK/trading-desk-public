"""Where S&P 500 companies are: headquarters (SEC), production sites (3 models, 2 of 3 agree), lat/lon (Census)."""
import csv
import io
import json
import re
import sys
import threading
import zipfile
from collections import Counter

from research.alt import DATA, nv
from research.alt.common import fetch

WIKI = "https://en.wikipedia.org/w/index.php?title=List_of_S%26P_500_companies&action=raw"
GAZ = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2023_Gazetteer/2023_Gaz_%s_national.zip"
STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND "
             "OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
MODELS = ["nvidia/nemotron-3-ultra-550b-a55b", "moonshotai/kimi-k3.1-pro", "qwen/qwen4-35b-a3b"]
SYSTEM = ("You list the main US sites of public companies: production plants, refineries, distribution centres and "
          "data centres. Up to 6 per company, each a city and a two-letter US state. Use an empty list when unsure. "
          "Never invent a site.")
SCHEMA = {"type": "object", "required": ["companies"], "properties": {"companies": {"type": "array", "items": {
    "type": "object", "required": ["ticker", "sites"], "properties": {"ticker": {"type": "string"}, "sites": {
        "type": "array", "items": {"type": "object", "required": ["city", "state"], "properties": {
            "city": {"type": "string"}, "state": {"type": "string"}}}}}}}}}


def parse_wiki(text):
    """Rows of the constituents table: ticker, name, sector, cik."""
    out = []
    for row in text.split("\n|-")[1:]:
        cells = [c[2:].strip() if c.startswith("||") else c[1:].strip() for c in row.strip().split("\n") if c[:1] == "|"]
        m = re.search(r"Symbol\|([^}|]+)", cells[0]) if cells else None
        if m and len(cells) >= 7:
            name = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", cells[1])
            out.append({"ticker": m.group(1).strip().replace(".", "-"), "name": name, "sector": cells[2],
                        "cik": cells[6].strip().zfill(10)})
    return out


def norm(city):
    c = re.sub(r"[.']", "", city.lower())
    c = re.sub(r"\b(st|ft|mt)\b", lambda m: {"st": "saint", "ft": "fort", "mt": "mount"}[m.group(1)], c)
    return re.sub(r"\s+", " ", c).strip()


def gazetteer(kind):
    """kind 'zcta' -> {zip: (lat, lon)}; 'place' -> {(state, name): (lat, lon)} (largest land area wins)."""
    raw = fetch(GAZ % kind, f"events/gaz_{kind}.zip")
    z = zipfile.ZipFile(io.BytesIO(raw))
    rows = list(csv.DictReader(io.StringIO(z.read(z.namelist()[0]).decode("utf-8")), delimiter="\t"))
    rows = [{k.strip(): v.strip() for k, v in r.items()} for r in rows]
    if kind == "zcta":
        return {r["GEOID"]: (float(r["INTPTLAT"]), float(r["INTPTLONG"])) for r in rows}
    out, area = {}, {}
    for r in rows:
        name = re.sub(r"\s+(city and borough|city|town|village|CDP|borough|municipality|township|"
                      r"urban county|consolidated government|\(balance\)|metropolitan government|comunidad|zona urbana)"
                      r"(\s+\(balance\))?$", "", r["NAME"], flags=re.I)
        k, a = (r["USPS"], norm(name)), float(r["ALAND_SQMI"])
        if a >= area.get(k, -1):
            out[k], area[k] = (float(r["INTPTLAT"]), float(r["INTPTLONG"])), a
    return out


def hq(cik):
    raw = fetch(f"https://data.sec.gov/submissions/CIK{cik}.json", f"events/sec_sub/{cik}.json", gap=0.2, missing_ok=True)
    a = (json.loads(raw).get("addresses") or {}).get("business") or {} if raw else {}
    return {"hq_city": (a.get("city") or "").title() or None, "hq_state": a.get("stateOrCountry"),
            "zip": (a.get("zipCode") or "")[:5] or None}


def write(path, obj):
    path = DATA / path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1), encoding="utf-8")
    tmp.replace(path)


def build_universe():
    zips, places, rows = gazetteer("zcta"), gazetteer("place"), parse_wiki(fetch(WIKI, "events/sp500.wiki").decode("utf-8"))
    out, nopos = [], Counter()
    for r in rows:
        r.update(hq(r["cik"]))
        us = r["hq_state"] in STATES
        pos = zips.get(r["zip"]) if us and r["zip"] else None
        if pos is None and us:         # PO-box and unique zips are not ZCTAs: city centroid instead
            pos = places.get((r["hq_state"], norm(r["hq_city"] or "")))
            nopos["zip missing: city centroid" if pos else "US, no zip or city match"] += 1
        elif pos is None:
            nopos["foreign or no address"] += 1
        r["lat"], r["lon"] = pos if pos else (None, None)
        out.append(r)
    write("events/universe.json", [{k: r[k] for k in ("ticker", "name", "cik", "sector", "hq_city", "hq_state", "zip",
                                                      "lat", "lon")} for r in out])
    return out, nopos


def vote(per_model, need=2):
    """per_model: list (one per model) of {ticker: [(city, state)]}. {ticker: {(norm city, STATE): [votes, city]}} kept at need."""
    count = {}
    for ans in per_model:
        for t, sites in ans.items():
            for key in {(norm(c), s.upper()): c for c, s in sites}.items():
                count.setdefault(t, {}).setdefault(key[0], [0, key[1]])[0] += 1
    return {t: {k: v for k, v in d.items() if v[0] >= need} for t, d in count.items()}


def build_sites(uni, models=MODELS):
    jobs = [(m, SYSTEM, "Companies (ticker, name): " + "; ".join("%s, %s" % (u["ticker"], u["name"]) for u in uni[i:i + 10]),
             SCHEMA) for m in models for i in range(0, len(uni), 10)]
    res = nv.many(jobs)
    per = {m: {} for m in models}
    errors = Counter()
    for (m, _, _, _), r in zip(jobs, res):
        if isinstance(r, str):
            errors[m] += 1
            continue
        for c in r.get("companies") or []:
            if isinstance(c, dict) and isinstance(c.get("sites"), list):
                per[m].setdefault(str(c.get("ticker", "")).upper().replace(".", "-"), []).extend(
                    (s["city"], s["state"]) for s in c["sites"][:6]
                    if isinstance(s, dict) and isinstance(s.get("city"), str) and isinstance(s.get("state"), str))
    places, kept, dropped = gazetteer("place"), {}, Counter()
    for t, d in vote(list(per.values())).items():
        u = next((x for x in uni if x["ticker"] == t), None)
        for (city, st), (n, shown) in d.items():
            pos = places.get((st, city))
            if u is None:
                dropped["ticker not in universe"] += 1
            elif pos is None:
                dropped["no gazetteer match"] += 1
            else:
                is_hq = norm(u["hq_city"] or "") == city and u["hq_state"] == st
                kept.setdefault(t, []).append({"city": shown, "state": st, "lat": pos[0], "lon": pos[1],
                                               "kind": "hq" if is_hq else "plant", "votes": n})
    for u in uni:                  # headquarters always present when located
        if u["lat"] is not None and not any(s["kind"] == "hq" for s in kept.get(u["ticker"], [])):
            kept.setdefault(u["ticker"], []).append({"city": u["hq_city"], "state": u["hq_state"], "lat": u["lat"],
                                                     "lon": u["lon"], "kind": "hq", "votes": None})
    write("events/sites.json", kept)
    return kept, dropped, errors, per


if __name__ == "__main__":
    uni, nopos = build_universe()
    print("universe", len(uni), "no position", dict(nopos), flush=True)
    if "--sites" in sys.argv:
        models = MODELS if "--kimi-slow" not in sys.argv else ["nvidia/nemotron-3-ultra-550b-a55b",
                                                                 "nvidia/nemotron-3.5-super-vl-120b-a12b", "qwen/qwen4-35b-a3b"]
        kept, dropped, errors, per = build_sites(uni, models)
        print("sites", sum(len(v) for v in kept.values()), "tickers", len(kept), "dropped", dict(dropped),
              "errors", dict(errors), "calls", nv.calls)
