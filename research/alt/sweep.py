"""Wide idea search: 12 models x 14 angles propose event types; group, rank, mark those PREREG2.md tests, probe URLs."""
import json
import re
import sys
from pathlib import Path
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from research.alt import DATA, nv
from research.alt.places import write

MODELS = ["moonshotai/kimi-k3.1-pro", "minimaxai/minimax-m3.1-flash", "nvidia/nemotron-3-ultra-550b-a55b",
          "nvidia/nemotron-3.5-super-vl-120b-a12b", "nvidia/nemotron-3.5-lightning-30b-a3b",
          "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning", "nvidia/ising-calibration-1.5-31b", "qwen/qwen4-35b-a3b",
          "stepfun-ai/step-5-preview", "thinkingmachines/inkling-2-small", "thinkingmachines/inkling-2-mini",
          "poolside/laguna-xs-2.1"]
ANGLES = ["weather at facilities", "natural disasters", "accidents and fires", "labour", "cyber and outages",
          "regulators and recalls", "courts", "supply chain and ports", "energy and the power grid",
          "public attention and web traffic", "executives and corporate jets", "jobs and real estate",
          "government contracts and policy", "strange or overlooked"]
IDEA = {"type": "object", "required": ["event", "mechanism", "sectors", "direction", "free_source_url",
                                       "history_start_year", "public_lag"],
        "properties": {"event": {"type": "string"}, "mechanism": {"type": "string"},
                       "sectors": {"type": "array", "items": {"type": "string"}}, "direction": {"type": "string"},
                       "free_source_url": {"type": "string"}, "history_start_year": {"type": "integer"},
                       "public_lag": {"type": "string"}}}
SCHEMA = {"type": "object", "required": ["ideas"], "properties": {"ideas": {"type": "array", "items": IDEA}}}
SYSTEM = ("You propose research ideas: kinds of real-world event, with a dated free public record, that could move "
          "the share price of US-listed companies. Give exactly 8 distinct event types for the angle given. "
          "direction is long, short or either. free_source_url is the page you believe publishes the records.")
GROUPS = {"type": "object", "required": ["groups"], "properties": {"groups": {"type": "array", "items": {
    "type": "object", "required": ["name", "ids"], "properties": {"name": {"type": "string"},
                                                                   "ids": {"type": "array", "items": {"type": "integer"}}}}}}}
JUDGE = "moonshotai/kimi-k3.1-pro"
GROUPER = "nvidia/nemotron-3-ultra-550b-a55b"


def group(items, system):
    """items: [(id, text)] -> [{name, ids}] covering every id once (leftovers become single groups)."""
    out = nv.ask(GROUPER, system, "\n".join("%d: %s" % it for it in items), GROUPS)
    seen, res = set(), []
    for g in out.get("groups") or []:
        ids = [i for i in g.get("ids", []) if isinstance(i, int) and i not in seen and i in dict(items)]
        seen.update(ids)
        if ids:
            res.append({"name": str(g.get("name", "")), "ids": ids})
    return res + [{"name": t, "ids": [i]} for i, t in items if i not in seen]


def tested(names, prereg):
    """{name index: PREREG id or None}, one model decides from the table."""
    schema = {"type": "object", "required": ["rows"], "properties": {"rows": {"type": "array", "items": {
        "type": "object", "required": ["id", "test"], "properties": {"id": {"type": "integer"}, "test": {"type": "string"}}}}}}
    out = nv.ask(GROUPER, "Below is a table of tests already planned. For each numbered idea say which test id (first "
                 "column) already covers the same kind of event, or the word none. Same kind of event, not a loose "
                 "relation.\n" + prereg, "\n".join("%d: %s" % (i, n) for i, n in enumerate(names)), schema)
    return {r["id"]: (None if str(r["test"]).lower() in ("none", "") else r["test"]) for r in out.get("rows", [])
            if isinstance(r.get("id"), int)}


def probe(url):
    if not re.match(r"https?://", url or ""):
        return "not a url"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "alt-signals-research/1.0"}), timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:
        return type(e).__name__


NO_CATCH = ("A group is one specific kind of event with one kind of public record. Never make a catch-all group: no "
            "'other', 'various', 'miscellaneous', no agency or topic names. An item that fits no group stays alone. "
            "Every id in exactly one group.")
BATCH, MAX_GROUP = 25, 40


PASSES = 2
STOP = {"the", "and", "of", "for", "or", "to", "in", "on", "at", "by", "with", "from", "a", "an", "event", "events"}


def words(name):
    return {w for w in re.findall(r"[a-z0-9]+", name.lower()) if len(w) > 2 and w not in STOP}


def chain(groups):
    """Order groups so that each is followed by the unused one with the most name words in common."""
    left, out = list(groups), []
    while left:
        cur = left.pop(0) if not out else max(left, key=lambda g: len(words(g["name"]) & words(out[-1]["name"])) /
                                              (len(words(g["name"]) | words(out[-1]["name"])) or 1))
        if out:
            left.remove(cur)
        out.append(cur)
    return out


def merge_pass(subs):
    final = []
    for k in range(0, len(subs), 30):
        part = subs[k:k + 30]
        for g in group([(i, p["name"]) for i, p in enumerate(part)],
                       "Merge group names that are the same kind of event with the same kind of record. " + NO_CATCH):
            kids = [part[i] for i in g["ids"]]
            n = sum(len(c["ids"]) for c in kids)
            final += [{"name": g["name"], "ids": [i for c in kids for i in c["ids"]]}] if n <= MAX_GROUP else kids
    return final


def regroup(ideas):
    """Small batches in alphabetical order, so near-duplicates sit together; then merge group names the same way.
    A merged group above MAX_GROUP ideas is split back into its parts."""
    ordered = sorted(ideas, key=lambda x: x["event"].lower())
    subs = []
    for k in range(0, len(ordered), BATCH):
        subs += group([(x["id"], x["event"]) for x in ordered[k:k + BATCH]],
                      "Group near-duplicate event types: the same kind of event under different words. Name each group "
                      "briefly. " + NO_CATCH)
    for _ in range(PASSES):
        subs = merge_pass(chain(subs))
    final = subs
    by_id, out = {x["id"]: x for x in ideas}, []
    for g in final:
        members = [by_id[i] for i in g["ids"]]
        out.append({"event_group": g["name"], "n_models": len({x["model"] for x in members}), "n_ideas": len(members),
                    "examples": [x["event"] for x in members[:3]], "urls": sorted({x["free_source_url"] for x in members})[:6]})
    return out


def finish(ideas, bad):
    final = regroup(ideas)
    prereg = "\n".join(l for l in (Path(__file__).with_name("PREREG2.md")).read_text(
        encoding="utf-8").splitlines() if l.startswith("| ") and not l.startswith("| ---"))
    for k in range(0, len(final), 40):
        t = tested([f["event_group"] for f in final[k:k + 40]], prereg)
        for i, f in enumerate(final[k:k + 40]):
            f["prereg_test"] = t.get(i)
    final.sort(key=lambda f: (-f["n_models"], -f["n_ideas"]))
    top = [f for f in final if not f["prereg_test"]][:25]
    with ThreadPoolExecutor(8) as ex:
        for f, st in zip(top, ex.map(lambda f: [(u, probe(u)) for u in f["urls"][:3]], top)):
            f["url_status"] = st
    write("events/ideas.json", {"calls_failed": bad, "n_ideas": len(ideas), "groups": final, "ideas": ideas})
    print("ideas", len(ideas), "groups", len(final), "largest", max(f["n_ideas"] for f in final), "calls", nv.calls)


def main():
    if "--regroup" in sys.argv:
        old = json.loads((DATA / "events/ideas.json").read_text(encoding="utf-8"))
        return finish(old["ideas"], old["calls_failed"])
    jobs = [(m, SYSTEM, "Angle: " + a, SCHEMA) for m in MODELS for a in ANGLES]
    ideas, bad = [], []
    for (m, _, user, _), r in zip(jobs, nv.many(jobs)):
        if isinstance(r, str):
            bad.append({"model": m, "angle": user[7:], "error": r})
            continue
        for x in (r.get("ideas") or [])[:8]:
            if isinstance(x, dict) and isinstance(x.get("event"), str):
                ideas.append(dict(x, model=m, angle=user[7:]))
    for i, x in enumerate(ideas):
        x["id"] = i
    finish(ideas, bad)


if __name__ == "__main__":
    main()
