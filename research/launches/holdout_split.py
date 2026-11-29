"""Model 6 holdout split (docs/MEME.md section 13.1, "Holdout"). Computed once, then locked.

Inputs: launch creation times (launch records, t_recv) and the collector's start / gap records only. Never reads a
trade price, a fill or a return. Writes C:\\Trading\\launches\\holdout-split.lock and refuses to run if it exists.

Window: the pilot's first 168 h of collector uptime, counted from the pilot start 2026-11-21 01:21:35 EST
(SAMPLE_BP 1500). Cumulative uptime U(t) counts only time the collector was running; gaps contribute zero.
Split: the moment U reaches 60 % of the window (100.8 h). Dev = eligible launches created before it; holdout = the rest
of the window. Uptime segments: each collector start record opens a segment; it closes at the gap record's stop_epoch
when one exists, otherwise at the last record of any kind written before the next start.

Usage: py -3.13 -X utf8 research/launches/holdout_split.py [--dry-run]
"""
import glob
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

D = Path(os.environ.get("LAUNCH_DIR", r"C:\Trading\launches"))
LOCK = D / "holdout-split.lock"
PILOT_START = 1795242095.579  # start record pid 17528, SAMPLE_BP 1500 (2026-11-21 01:21:35 EST)
GATE_H = 168.0
DEV_SHARE = 0.60
BIG_GAP_S = 300  # section 13: windows overlapping a gap over 5 minutes are excluded
WINDOW_S = 3600  # 60-minute recorded window per sampled coin
SOL = "11111111111111111111111111111111"


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%fZ")[:-4] + "Z"


def rows(pattern):
    for f in sorted(glob.glob(str(D / pattern))):
        with open(f, "rb") as fh:
            for line in fh:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue


def segments(starts, gaps, write_times):
    """starts: sorted start epochs (>= pilot start). gaps: {start_epoch: stop_epoch} from gap records."""
    write_times = sorted(write_times)
    segs = []
    import bisect
    for i, s in enumerate(starts):
        nxt = starts[i + 1] if i + 1 < len(starts) else None
        if nxt is None:
            end = write_times[-1]
        else:
            rec = gaps.get(round(nxt, 0))
            if rec is not None:
                end = rec
            else:
                j = bisect.bisect_left(write_times, nxt) - 1
                end = write_times[j]
        segs.append((s, max(s, end)))
    return segs


def uptime_at(segs, t):
    return sum(max(0.0, min(e, t) - s) for s, e in segs if s < t)


def time_at_uptime(segs, u):
    acc = 0.0
    for s, e in segs:
        if acc + (e - s) >= u:
            return s + (u - acc)
        acc += e - s
    return None


def main(dry):
    if LOCK.exists():
        sys.exit("holdout-split.lock already exists; the split is computed once. Not recomputing.")
    events = list(rows("events-*.jsonl"))
    starts = sorted(e["t"] for e in events if e.get("event") == "start" and e["t"] >= PILOT_START - 1)
    gap_recs = [e for e in events if e.get("event") == "gap" and "kind" in e]
    gaps = {round(g["start_epoch"], 0): g["stop_epoch"] for g in gap_recs}
    # the start record for a gap is written a fraction of a second after the gap's start_epoch
    for s in starts:
        for g in gap_recs:
            if abs(s - g["start_epoch"]) < 5:
                gaps[round(s, 0)] = g["stop_epoch"]
    writes = [e["t"] for e in events if isinstance(e.get("t"), (int, float))]
    launches = [r for r in rows("launches-*.jsonl") if r.get("event") == "launch"]
    writes += [r["t_recv"] for r in launches]
    for r in rows("trades-*.jsonl"):
        if isinstance(r.get("t"), (int, float)):
            writes.append(r["t"])
    for r in rows("rugcheck-*.jsonl"):
        if isinstance(r.get("t"), (int, float)):
            writes.append(r["t"])
    writes = [w for w in writes if w >= PILOT_START]
    segs = segments(starts, gaps, writes)
    total_h = uptime_at(segs, float("inf")) / 3600
    if total_h < GATE_H:
        sys.exit("gate not met: %.2f h uptime < %.0f h" % (total_h, GATE_H))
    t_end = time_at_uptime(segs, GATE_H * 3600)
    t_split = time_at_uptime(segs, GATE_H * DEV_SHARE * 3600)
    off = [(segs[i][1], segs[i + 1][0]) for i in range(len(segs) - 1)]
    big = [(a, b) for a, b in off if b - a > BIG_GAP_S]

    def interrupted(t):
        return any(a - WINDOW_S <= t <= b for a, b in big)

    sides = {"dev": [], "holdout": []}
    for r in launches:
        t = r["t_recv"]
        if t < PILOT_START or t >= t_end:
            continue
        sides["dev" if t < t_split else "holdout"].append(r)

    # quote mint per sampled coin, from its own trades (a quote_mint field only; no price is read)
    sampled_mints = {r["mint"] for s in sides.values() for r in s if r.get("sampled")}
    quote = {}
    for r in rows("trades-*.jsonl"):
        m = r.get("mint")
        if m in sampled_mints and m not in quote:
            quote[m] = r.get("quote_mint")

    def funnel(side):
        delivered = sides[side]
        pump = [r for r in delivered if r.get("pool") == "pump"]
        sampled = [r for r in pump if r.get("sampled")]
        intr = [r for r in sampled if interrupted(r["t_recv"])]
        kept = [r for r in sampled if not interrupted(r["t_recv"])]
        nontrade = [r for r in kept if r["mint"] not in quote]
        nonsol = [r for r in kept if r["mint"] in quote and quote[r["mint"]] not in (None, SOL)]
        sol = [r for r in kept if quote.get(r["mint"]) in (None, SOL) and r["mint"] in quote]
        return {
            "delivered_launches": len(delivered),
            "pump": len(pump),
            "sampled": len(sampled),
            "window_interrupted": len(intr),
            "no_trades_recorded": len(nontrade),
            "non_sol_quote": len(nonsol),
            "sol_quoted_with_trades": len(sol),
            "sol_quoted_mayhem": sum(1 for r in sol if r.get("is_mayhem")),
            "first_launch": iso(min(r["t_recv"] for r in delivered)) if delivered else None,
            "last_launch": iso(max(r["t_recv"] for r in delivered)) if delivered else None,
        }

    out = {
        "section": "docs/MEME.md 13.1 Holdout",
        "computed_at": iso(datetime.now(timezone.utc).timestamp()),
        "pilot_start": iso(PILOT_START),
        "window_uptime_h": GATE_H,
        "uptime_on_record_h": round(total_h, 3),
        "window_end": iso(t_end),
        "window_end_epoch": t_end,
        "split_uptime_h": round(GATE_H * DEV_SHARE, 3),
        "split": iso(t_split),
        "split_epoch": t_split,
        "segments": [{"start": iso(s), "end": iso(e), "h": round((e - s) / 3600, 4)} for s, e in segs],
        "off_periods": [{"from": iso(a), "to": iso(b), "s": round(b - a, 1)} for a, b in off],
        "gaps_over_5min": [{"from": iso(a), "to": iso(b), "s": round(b - a, 1)} for a, b in big],
        "counts": {"dev": funnel("dev"), "holdout": funnel("holdout")},
        "note": "eligibility here is the data funnel only; 'parameters unknown' needs the fill code and is not counted",
    }
    body = json.dumps(out, indent=1)
    out_hash = hashlib.sha256(body.encode()).hexdigest()
    print(body)
    print("sha256", out_hash)
    if not dry:
        with open(LOCK, "x", encoding="utf-8") as fh:  # "x": never overwrite
            fh.write(body + "\n")
        print("wrote", LOCK)


if __name__ == "__main__":
    main("--dry-run" in sys.argv)
