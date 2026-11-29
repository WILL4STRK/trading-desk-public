"""Write research/copy/C1-CONTROL-POOL.json: the pool C1's random controls were drawn from (docs/MEME.md section 19).

The pool was not saved by the 2026-11-25 discovery run. This re-runs `discover.run_c1` on the same input from the cache
only: every Helius, GeckoTerminal or RugCheck call raises, so a cache miss stops the run and no credit is spent. The
result is accepted only if the reproduced C1 list and random list equal the frozen WALLETS-C1.json (every field except
`helius_credits`, which counts network calls). It then writes every eligible non-qualifying candidate the draw used:
address, swaps per day, quintile, runners, realized SOL, sorted by address.

Usage (from the repo root): py -3.13 -X utf8 research/copy/control_pool.py
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research.copy import common as C  # noqa: E402
from research.copy import discover as Dv  # noqa: E402

OUT = C.HERE / "C1-CONTROL-POOL.json"


class Offline(RuntimeError):
    pass


class NoHelius:
    credits = 0

    def rpc(self, *a, **k):
        raise Offline("cache miss (Helius): reproduction aborted, nothing fetched")


def no_http(*a, **k):
    raise Offline("cache miss (http): reproduction aborted, nothing fetched")


def reproduce(desk_path, cache):
    seen = {}
    real = Dv.draw_random

    def capture(c1, pool, seed=Dv.SEED):
        seen["c1"], seen["pool"] = c1, list(pool)
        return real(c1, pool, seed)

    Dv.draw_random = capture
    try:
        fx = Dv.Fetch(NoHelius(), cache, http=no_http, sleep=lambda s: None)
        with tempfile.TemporaryDirectory() as td:
            Dv.run_c1(fx, Path(desk_path), out_dir=Path(td), log=lambda *a: None)
            doc = json.loads((Path(td) / "WALLETS-C1.json").read_text(encoding="utf-8"))
    finally:
        Dv.draw_random = real
    return doc, seen["pool"]


def pool_doc(pool):
    edges = Dv.quintile_bins([p["swaps_per_day"] for p in pool])
    rows = [{"address": p["address"], "swaps_per_day": p["swaps_per_day"], "quintile": Dv.bin_of(p["swaps_per_day"], edges),
             "runners": p["runners"], "realized_sol": p["realized_sol"]} for p in sorted(pool, key=lambda p: p["address"])]
    return {"study": "C1", "section": "19", "seed": Dv.SEED, "quintile_edges_swaps_per_day": edges, "n": len(rows),
            "pool": rows}


def main():
    frozen = json.loads((C.HERE / "WALLETS-C1.json").read_text(encoding="utf-8"))
    doc, pool = reproduce(C.HOME / "input" / "discoveries.jsonl", C.HOME / "cache")
    for k in sorted(set(frozen) | set(doc)):
        if k != "helius_credits" and frozen.get(k) != doc.get(k):
            sys.exit("reproduction differs from WALLETS-C1.json in %r; pool not written" % k)
    out = pool_doc(pool)
    C.atomic_write(OUT, json.dumps(out, indent=1, sort_keys=True) + "\n")
    print("wrote %s: %d wallets, edges %s" % (OUT.name, out["n"], out["quintile_edges_swaps_per_day"]))


if __name__ == "__main__":
    main()
