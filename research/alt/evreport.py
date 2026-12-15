"""Every event test of PREREG2.md through the quant formulas at once: python -m research.alt.evreport
Reads DATA/out/ev_<part>.json, writes DATA/out/events_report.json and prints one Markdown table."""
import json

import numpy as np

from research.alt import DATA, common, quant

PARTS = ("physical", "records", "round2")               # news: not run, PREREG2.md deviation 3


def same_day(results, tabs):
    """Adds the descriptive control: trade minus the mean of all stocks entered that day, before cost."""
    mean = {}
    for h in quant.HOLDS:
        grid = np.array([t["abn"][h] - t["base"][h] for t in tabs])
        n = (~np.isnan(grid)).sum(0)
        mean[h] = np.where(n > 0, np.nansum(grid, 0) / np.maximum(n, 1), np.nan)
    for r in results:
        for period, pick in (("dev", lambda t: t["entry"] <= quant.SPLIT), ("holdout", lambda t: t["entry"] > quant.SPLIT)):
            q = [t for t in r["trades"] if pick(t)]
            r[period]["same_day_0x"] = common.summary(
                [r["direction"] * (t["abn"] - t["base"] - mean[r["hold"]][t["i"]]) for t in q],
                [common.quarter(t["entry"]) for t in q])


def pct(v):
    return "" if v is None else f"{v * 100:+.2f}%"


def num(v, places=2):
    return "" if v is None else f"{v:.{places}f}"


def main():
    results = []
    for part in PARTS:
        path = DATA / "out" / f"ev_{part}.json"
        if path.exists():
            results += json.loads(path.read_text())
        else:
            print("missing:", part)
    names = [u["ticker"] for u in json.loads((DATA / "events" / "universe.json").read_text())]
    same_day(results, [t for t in map(quant.load, names) if t])
    quant.report(results)
    print("primary tests", len(results))
    print("| test | days | dev n | dev mean | holdout n | holdout mean | 95% interval | p | Holm p | BH p | Sharpe | "
          "deflated | same-day, before cost | verdict |")
    print("|" + " --- |" * 14)
    for r in results:
        d, h, s = r["dev"]["cost1x"], r["holdout"]["cost1x"], r["holdout"]["sharpe"]
        ci = f"{pct(h['ci95'][0])} to {pct(h['ci95'][1])}" if h["ci95"] else ""
        print("|", " | ".join([r["test"], str(r["hold"]), str(d["n"]), pct(d["mean"]), str(h["n"]), pct(h["mean"]), ci,
                               num(h["p"], 3), num(r.get("holm")), num(r.get("bh")), num(s and s["annual"]),
                               num(r["deflated_sharpe"]), pct(r["holdout"]["same_day_0x"]["mean"]), r["verdict"]]), "|")
    out = [{k: v for k, v in r.items() if k != "trades"} for r in results]
    (DATA / "out" / "events_report.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
