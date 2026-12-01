"""C1 call timing report (descriptive, read-only, 2026-12-01). No rule changes and no Helius calls.

Reads C:\\Trading\\research\\copy\\{calls,now-pushes,events}.jsonl (never writes there) and public prices:
GeckoTerminal minute candles and DexScreener pairs, cached under --cache, paced (GT 1 call / 2.5 s).
Writes one markdown report.

Definitions (stated in the report too):
- Hold: per C1 wallet and coin, the first BUY to that wallet's first SELL after it (chain time, events.jsonl, C1 roles).
- Signals: every [COPY NOW] push (now-pushes.jsonl) and every Telegram first buy (calls.jsonl rows with tg and first_buy).
- Price at the first wallet's buy: that wallet's own swap price (own_px_usd). Price at the call: DexScreener at the push
  (px_push, or the [COPY NOW] title's "now"); else the candle. Later prices: the close of the last full minute candle
  before call + 5/15/60 min, carried forward over minutes with no trade. Returns are price ratios, before any cost.
- Coin age at the call: the call time minus the earliest pairCreatedAt of the coin's DexScreener pairs; unknown when
  every pool listed today is newer than the call (the first pool is gone).
- Caller already sold: a C1 wallet that bought the coin before the call had sold it before the call. "Within 3 min":
  that sell came within 180 s of the wallet's own buy.
- Rug badge: any calling row with a creator rug count above 0.
"""
import argparse
import hashlib
import json
import statistics
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HOME = Path(r"C:\Trading\research\copy")
GT = "https://api.geckoterminal.com/api/v2/networks/solana/pools/%s/ohlcv/minute?aggregate=1&limit=100&currency=usd&token=%s&before_timestamp=%d"
DS = "https://api.dexscreener.com/tokens/v1/solana/%s"
AGE_BINS = ((0, 900, "<15 min"), (900, 3600, "15-60 min"), (3600, 21600, "1-6 h"), (21600, float("inf"), ">6 h"))
STEPS = (5, 15, 60)


def jl(path):
    """Rows of a live follower .jsonl, read share-safely (desk.memeseasons.read_shared); a torn last line is skipped."""
    from desk.memeseasons import read_shared
    out = []
    for ln in read_shared(path).decode("utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


class Web:
    """Cached GET with a pace per host. A cached answer is reused forever (the past does not change)."""

    def __init__(self, cache, pace=None, get=None):
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.pace = pace or {"api.geckoterminal.com": 2.5, "api.dexscreener.com": 1.0}
        self.last = {}
        self.get = get or self._get

    @staticmethod
    def _get(url):
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "research-client"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)

    def __call__(self, url):
        f = self.cache / (hashlib.sha1(url.encode()).hexdigest() + ".json")
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
        host = url.split("/")[2]
        for i in range(5):
            wait = self.pace.get(host, 1.0) - (time.time() - self.last.get(host, 0))
            if wait > 0:
                time.sleep(wait)
            self.last[host] = time.time()
            try:
                v = self.get(url)
                break
            except Exception as e:                     # 429 or a network error: back off, then give up on this URL
                if i == 4:
                    print("give up", url, e)
                    return None
                time.sleep(10 * (i + 1))
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(v), encoding="utf-8")
        tmp.replace(f)                                 # atomic: a killed run never leaves a torn cache file
        return v


def pairs_of(web, mints):
    out = {}
    ms = sorted(set(mints))
    for i in range(0, len(ms), 30):
        for p in web(DS % ",".join(ms[i:i + 30])) or []:
            out.setdefault((p.get("baseToken") or {}).get("address"), []).append(p)
    return out


def candles(web, pool, mint, t_from, t_to):
    """{minute start: (close, volume)} of mint's price in pool over [t_from, t_to], from GeckoTerminal (100 minutes a
    page; token= so a pool whose GT base is the other side, e.g. SOL, still prices the coin)."""
    got, before = {}, int(t_to) + 60
    while before > t_from:
        v = web(GT % (pool, mint, before)) or {}
        rows = ((v.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
        if not rows:
            break
        for ts, o, h, l, c, vol in rows:
            got[int(ts)] = (float(c), float(vol or 0))
        nb = min(int(r[0]) for r in rows)
        if nb >= before:                               # GT can return the candle at before_timestamp: no progress, stop
            break
        before = nb
    return got


def price_at(series, t):
    """Close of the last full minute candle that ended at or before t, carried forward; None if none yet."""
    best = None
    for m in sorted(series):
        if m + 60 <= t:
            best = series[m][0]
        else:
            break
    return best


def merge(*series):
    """One minute series from several pools: per minute the candle with the most volume."""
    out = {}
    for s in series:
        for m, (c, v) in s.items():
            if m not in out or v > out[m][1]:
                out[m] = (c, v)
    return out


def holds(events):
    """Per C1 wallet: [hold seconds] (first buy to first sell after it, per coin), open coins, swaps, (first, last) time."""
    w = {}
    for e in sorted(events, key=lambda e: (e.get("ts") or 0)):
        if "C1" not in (e.get("roles") or []) or e.get("ts") is None:
            continue
        d = w.setdefault(e["wallet"], {"tag": (e.get("tags") or ["?"])[0], "buy": {}, "held": [], "sold": set(),
                                       "swaps": 0, "t": [e["ts"], e["ts"]]})
        d["swaps"] += 1
        d["t"][1] = e["ts"]
        m = e["mint"]
        if e["side"] == "buy" and m not in d["buy"]:
            d["buy"][m] = e["ts"]
        elif e["side"] == "sell" and m in d["buy"] and m not in d["sold"]:
            d["sold"].add(m)
            d["held"].append(e["ts"] - d["buy"][m])
    return w


def sold_before(events, mint, t_call):
    """(any earlier C1 buyer sold before the call, any such sell within 180 s of that wallet's buy)."""
    buys, any_sold, fast = {}, False, False
    for e in sorted(events, key=lambda e: (e.get("ts") or 0)):
        if e.get("mint") != mint or "C1" not in (e.get("roles") or []) or (e.get("ts") or 0) >= t_call:
            continue
        if e["side"] == "buy":
            buys.setdefault(e["wallet"], e["ts"])
        elif e["wallet"] in buys:
            any_sold = True
            fast = fast or e["ts"] - buys[e["wallet"]] <= 180
    return any_sold, fast


def signals(calls, nows):
    by_id = {r["id"]: r for r in calls}
    out = []
    for n in nows:
        mem = [by_id[c] for c in n.get("calls") or [] if c in by_id]
        first = min(mem, key=lambda r: r.get("t_chain") or r["t_push"]) if mem else None
        now_px = None
        try:
            now_px = float(n["title"].split("now $")[1].split()[0])
        except (IndexError, ValueError):
            pass
        out.append({"kind": "COPY NOW", "symbol": n.get("symbol"), "mint": n["mint"], "t": n["t"],
                    "px_first": first.get("own_px_usd") if first else None, "px_call": now_px,
                    "pools": {r.get("pool") for r in mem if r.get("pool")},
                    "rug": any(sum((r.get("creator_rugs") or {}).values()) > 0 for r in mem), "members": mem})
    for r in calls:
        if r.get("tg") and r.get("first_buy") and r["side"] == "buy":
            out.append({"kind": "TG first buy", "symbol": r.get("symbol"), "mint": r["mint"], "t": r["t_push"],
                        "px_first": r.get("own_px_usd"), "px_call": r.get("px_push"),
                        "pools": {r["pool"]} if r.get("pool") else set(),
                        "rug": sum((r.get("creator_rugs") or {}).values()) > 0, "members": [r]})
    return out


def pct(a, b):
    return None if not a or b is None else (b / a - 1) * 100


def med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def f(x, nd=1, suf="%"):
    return "n/a" if x is None else ("%+.*f%s" % (nd, x, suf) if suf == "%" else "%.*f%s" % (nd, x, suf))


def utc(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%m-%d %H:%M:%S")


def build(home, web, now=None):
    now = now or time.time()
    calls = [r for r in jl(home / "calls.jsonl") if r.get("arm") == "C1"]
    nows, events = jl(home / "now-pushes.jsonl"), jl(home / "events.jsonl")
    sig = signals(calls, nows)
    pairs = pairs_of(web, [s["mint"] for s in sig])
    for s in sig:
        ps = pairs.get(s["mint"]) or []
        made = [p["pairCreatedAt"] / 1000 for p in ps if p.get("pairCreatedAt")]
        s["age"] = s["t"] - min(made) if made else None
        if s["age"] is not None and s["age"] < 0:      # every listed pool is newer than the call: true age unknown
            s["age"] = None
        top = max(ps, key=lambda p: ((p.get("liquidity") or {}).get("usd") or 0), default=None)
        pools = set(s["pools"]) | ({top["pairAddress"]} if top else set())
        s["series"] = merge(*[candles(web, p, s["mint"], s["t"] - 3600, min(now, s["t"] + 3660)) for p in sorted(pools)])
        if s["px_call"] is None:
            s["px_call"] = price_at(s["series"], s["t"])
        for k in STEPS:
            s["r%d" % k] = pct(s["px_call"], price_at(s["series"], s["t"] + 60 * k)) if s["t"] + 60 * k <= now else None
        s["rise"] = pct(s["px_first"], s["px_call"])
        s["sold"], s["sold3"] = sold_before(events, s["mint"], s["t"])
    return calls, nows, events, sig


def report(calls, nows, events, sig, now=None):
    now = now or time.time()
    L = ["# C1 call timing report (descriptive, %s UTC)" % datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d %H:%M"),
         "", "Read-only. No rule, list or alert changes. Returns are price ratios before any cost. **Small sample:** %d "
         "[COPY NOW] pushes and %d Telegram first buys; read every median below as anecdote, not evidence."
         % (sum(s["kind"] == "COPY NOW" for s in sig), sum(s["kind"] == "TG first buy" for s in sig)), ""]
    L += [__doc__.split("Definitions (stated in the report too):")[1].strip(), ""]

    w = holds(events)
    L += ["## 1. Per C1 wallet (events.jsonl, C1 roles, %s to %s UTC)" % (
        utc(min(e["ts"] for e in events if e.get("ts"))), utc(max(e["ts"] for e in events if e.get("ts")))), "",
          "| wallet | swaps | trades/day | coins bought | sold | median hold | sold within 5 min |", "|---|---|---|---|---|---|---|"]
    for d in sorted(w.values(), key=lambda d: d["tag"]):
        days = max((d["t"][1] - d["t"][0]) / 86400, 1 / 24)
        h = d["held"]
        L.append("| %s | %d | %.0f | %d | %d | %s | %s |" % (
            d["tag"], d["swaps"], d["swaps"] / days, len(d["buy"]), len(h),
            "n/a" if not h else "%.0f s" % statistics.median(h),
            "n/a" if not h else "%.0f%% (%d/%d)" % (100 * sum(x <= 300 for x in h) / len(h), sum(x <= 300 for x in h), len(h))))
    alls = [x for d in w.values() for x in d["held"]]
    if alls:
        L += ["", "All C1 wallets: %d sold positions, median hold %.0f s, %.0f%% sold within 5 min. Trades/day is swaps "
              "over each wallet's own first-to-last span (at least 1 h)." % (
                  len(alls), statistics.median(alls), 100 * sum(x <= 300 for x in alls) / len(alls))]

    for kind in ("COPY NOW", "TG first buy"):
        S = [s for s in sig if s["kind"] == kind]
        L += ["", "## 2. Every %s (n = %d)" % (kind, len(S)), "",
              "| call (UTC) | coin | age | rug | caller sold (3 min) | first buy | at call | rise before call | +5 | +15 | +60 |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
        for s in sorted(S, key=lambda s: s["t"]):
            L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                utc(s["t"]), s["symbol"], "n/a" if s["age"] is None else "%.0f min" % (s["age"] / 60),
                "⚠️" if s["rug"] else "", ("yes" + (" (3m)" if s["sold3"] else "")) if s["sold"] else "no",
                "n/a" if not s["px_first"] else "%.3g" % s["px_first"], "n/a" if not s["px_call"] else "%.3g" % s["px_call"],
                f(s["rise"], 0), f(s["r5"]), f(s["r15"]), f(s["r60"])))
        L += ["", "Groups (median +15 / +60 min, n with a +60 price):", "", "| group | n | median rise before call | +15 | +60 |",
              "|---|---|---|---|---|"]
        groups = [(lab, [s for s in S if s["age"] is not None and lo <= s["age"] < hi]) for lo, hi, lab in AGE_BINS]
        groups += [("age unknown", [s for s in S if s["age"] is None]), ("rug badge ⚠️", [s for s in S if s["rug"]]),
                   ("no rug badge", [s for s in S if not s["rug"]]),
                   ("a caller sold within 3 min", [s for s in S if s["sold3"]]),
                   ("no caller sold within 3 min", [s for s in S if not s["sold3"]])]
        for lab, G in groups:
            L.append("| %s | %d | %s | %s | %s (n=%d) |" % (lab, len(G), f(med(s["rise"] for s in G), 0),
                                                         f(med(s["r15"] for s in G)), f(med(s["r60"] for s in G)),
                                                         sum(s["r60"] is not None for s in G)))
        span = max((now - min(s["t"] for s in S)) / 86400, 1 / 24) if S else 1
        L += ["", "Filter replay (calls/day over %.1f days since the first one):" % span, "",
              "| filter | kept | calls/day | median +15 | median +60 |", "|---|---|---|---|---|"]
        rules = [("none", lambda s: True),
                 ("(a) skip coins under 30 min", lambda s: s["age"] is not None and s["age"] >= 1800),
                 ("(b) skip if a caller already sold", lambda s: not s["sold"]),
                 ("(c) skip ⚠️", lambda s: not s["rug"])]
        three = [r for _, r in rules[1:]]
        rules.append(("(d) all three", lambda s: all(r(s) for r in three)))
        for lab, keep in rules:
            K = [s for s in S if keep(s)]
            L.append("| %s | %d | %.1f | %s | %s |" % (lab, len(K), len(K) / span, f(med(s["r15"] for s in K)),
                                                     f(med(s["r60"] for s in K))))

    L += ["", "## 3. TOR and NAME timelines"]
    for sym in ("TOR", "NAME"):
        s = next((s for s in sig if s["kind"] == "COPY NOW" and s["symbol"] == sym), None)
        if not s:
            L += ["", "%s: no [COPY NOW] row found." % sym]
            continue
        L += ["", "### %s (`%s`), push %s UTC, coin age %s" % (
            sym, s["mint"], utc(s["t"]), "n/a" if s["age"] is None else "%.0f min" % (s["age"] / 60)), "",
              "| time (UTC) | event | price |", "|---|---|---|"]
        tl = [(r.get("t_chain") or r["t_push"], "%s buys %.2f SOL (calling wallet)" % (r["tag"], r["sol"]),
               "%.3g" % (r.get("own_px_usd") or 0)) for r in s["members"]]
        tl += [(e["ts"], "%s sells %.2f SOL" % ((e.get("tags") or ["?"])[0], e.get("sol") or 0), "")
               for e in events if e.get("mint") == s["mint"] and e["side"] == "sell" and "C1" in (e.get("roles") or [])
               and s["t"] - 3600 <= (e.get("ts") or 0) <= s["t"] + 3600]
        tl.append((s["t"], "**[COPY NOW] push**", "n/a" if not s["px_call"] else "%.3g" % s["px_call"]))
        L += ["| %s | %s | %s |" % (utc(t), what, px) for t, what, px in sorted(tl, key=lambda x: x[0])]
        for k in range(5, 61, 5):
            p = price_at(s["series"], s["t"] + 60 * k)
            L.append("| %s | +%d min | %s (%s) |" % (utc(s["t"] + 60 * k), k, "n/a" if p is None else "%.3g" % p,
                                                    f(pct(s["px_call"], p))))
    L += ["", "## Limits", "",
          "- One day of [COPY NOW] and Telegram calls; one restart-split day of wallet history. No pass bar, no test.",
          "- Candles: the call's pool plus the coin's most liquid pool now, per minute the one with more volume; a "
          "migration mid-hour can leave a stale curve price for a minute or two. Minutes with no trade carry the last close.",
          "- The 1st wallet's price is its own swap price (fees in); the call price is DexScreener's at the push.",
          "- Coin age uses today's DexScreener pair list; a pool removed since then is missing."]
    return "\n".join(x for x in L if x is not None) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default=str(HOME))
    ap.add_argument("--cache", default=str(HOME / "timing-cache"))
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    sig = build(Path(a.home), Web(a.cache))
    Path(a.out).write_text(report(*sig), encoding="utf-8")
    print("wrote", a.out)


if __name__ == "__main__":
    main()
