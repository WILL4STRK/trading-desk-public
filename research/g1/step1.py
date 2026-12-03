"""G1 step 1 (docs/MEME.md section 27): a paper entry on a pump.fun graduation seen on chain, and its random-entry control.

Paper only: no wallet, no key, no signing or order path, no Helius. Public Solana RPC through grads.py (poll and parse
unchanged), DexScreener, GeckoTerminal. Everything lives in HOME (C:\\Trading\\research\\g1s1\\): events.jsonl (append-only,
one flushed line per write, every event keyed by signature and leg, so a restart never duplicates a line), state.json
(replaced atomically; a heartbeat and the last-priced times, nothing the rules depend on but the 10-minute no-price run),
grads.jsonl and watch.log (written by grads.watch, unchanged).

  python research/g1/step1.py run          the long-running process (one at a time: an OS lock on step1.lock)
  python research/g1/step1.py status       counts only (graduations, fills, open, closed, cash, voided): no price, no return
  python research/g1/step1.py look N       formal dev look at N units (27.D); writes look-N.json once
  python research/g1/step1.py holdout      the holdout, once, after a dev pass

The state of every unit is a fold over events.jsonl (Engine.apply), so a restart rebuilds exactly what was logged.
"""
import argparse
import json
import os
import random
import statistics
import sys
import threading
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research.copy import common as C
from research.g1 import grads as G

HOME = Path(os.environ.get("G1S1_HOME", r"C:\Trading\research\g1s1"))
DEX = "https://api.dexscreener.com/tokens/v1/solana/%s"
GECKO = "https://api.geckoterminal.com/api/v2/networks/solana/tokens/multi/%s?include=top_pools"

SIZE = 20.0                    # $20 paper
CALLS_PER_MIN = 10             # 27.A: 10 DexScreener and 10 GeckoTerminal calls a minute, each
PER_CALL = 30                  # addresses per call, both sources
MISSED_S = 120.0               # 27.A: first seen more than 120 s after chain time = missed
ENTRY_DELAY_S = 3.0            # entry read at least 3 s after t_det (control: after t_chain + d)
ENTRY_WINDOW_S = 120.0         # no price in the 120 s after that = no fill (G1) / cash (control); outage time not counted
OUTAGE_MIN_MINTS = 3           # 27.A: "every mint asked" needs at least 3 mints
VOID_AFTER_S = 120.0           # an outage of more than 2 minutes voids the units it met
ENTRY_MIN_LIQ = 1000.0         # 27.2: an entry read counts as a price only at this liquidity or more (the dead-pool line)
CURVE_DEX = ("pumpfun", "pump-fun")   # 27.2: DexScreener dexId / GeckoTerminal dex of the bonding curve: never read
GAP_MIN_S = 15.0              # 27.1: our own downtime longer than this (heartbeat every 10 s) is an outage span
HOLD_S = 3600.0                # 27.C: 60-minute time exit, no stop, no target
GRACE_S = 120.0                # time limit with no price: 2 minutes of grace, then dead pool
DEAD_RUN_S = 600.0             # per-coin: no price for 10 minutes in a row
DEAD_LIQ = 1000.0
READ_WAIT_S, READ_OPEN_S = 15.0, 30.0   # a read when an entry read waits / for samples only (every open leg every 30 s)
D_MIN, D_MAX = 600.0, 14400.0  # 27.B: control delay uniform 10 min to 4 h
SEED = 27
LOOKS = (500, 1000, 1500)      # 27.D: dev block = first 1,500 units
DEV_N, HOLD_N = 1500, 3000     # holdout = units 1,501 to 3,000
BOOT = 10000
Q_DEV, Q_HOLD = 0.05 / 3, 0.05
VOID_MAX = 0.20


# ---- prices ---------------------------------------------------------------------------------------------------------------

def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def dex_prices(mints, http, pacer):
    """({mint: {px, liq, src}}, failed). The pair with the most liquidity. A price with no liquidity figure is no price
    (24.1 item 2). failed = at least one call raised."""
    out, failed = {}, False
    for i in range(0, len(mints), PER_CALL):
        chunk = mints[i:i + PER_CALL]
        pacer.wait()
        try:
            pairs = http(DEX % ",".join(chunk))
        except RuntimeError:
            failed = True
            continue
        best = {}
        for p in pairs if isinstance(pairs, list) else []:
            if str(p.get("dexId") or "").lower() in CURVE_DEX:      # 27.2: the bonding-curve pair is never read
                continue
            base = (p.get("baseToken") or {}).get("address")
            liq = _f((p.get("liquidity") or {}).get("usd")) or 0
            if base in chunk and (base not in best or liq > best[base][0]):
                best[base] = (liq, p)
        for m, (liq, p) in best.items():
            px = _f(p.get("priceUsd"))
            if px and liq:
                out[m] = {"px": px, "liq": liq, "src": "dex", "dex": p.get("dexId"), "pair": p.get("pairAddress")}
    return out, failed


def gecko_prices(mints, http, pacer):
    """({mint: {px, liq, src}}, failed) from GeckoTerminal's multi-token endpoint: up to 30 addresses a call; the token's
    price_usd and the reserve_in_usd of its largest pool among its top pools. No reserve figure = no price."""
    out, failed = {}, False
    for i in range(0, len(mints), PER_CALL):
        chunk = mints[i:i + PER_CALL]
        pacer.wait()
        try:
            j = http(GECKO % ",".join(chunk))
        except RuntimeError:
            failed = True
            continue
        j = j if isinstance(j, dict) else {}
        pools = {x.get("id"): dict(x.get("attributes") or {}, _rel=x.get("relationships") or {})
                 for x in j.get("included") or [] if x.get("type") == "pool"}
        for t in j.get("data") or []:
            a = t.get("attributes") or {}
            m = a.get("address")
            tops = ((t.get("relationships") or {}).get("top_pools") or {}).get("data") or []
            best = (0, None, None)                          # (reserve, pool address, dex id); curve pools never count (27.2)
            for x in tops:
                pa = pools.get(x.get("id")) or {}
                dex = ((pa.get("_rel") or {}).get("dex") or {}).get("data", {}).get("id")
                liq = _f(pa.get("reserve_in_usd")) or 0
                if str(dex or "").lower() not in CURVE_DEX and liq > best[0]:
                    best = (liq, pa.get("address") or str(x.get("id") or "").split("_", 1)[-1], dex)
            px = _f(a.get("price_usd"))
            if m in chunk and px and best[0]:
                out[m] = {"px": px, "liq": best[0], "src": "gecko", "dex": best[2], "pair": best[1]}
    return out, failed


class Reader:
    """One price read: DexScreener for every mint asked, then GeckoTerminal only for the mints DexScreener did not
    price (27.A). Returns {t, prices, outage, asked}. Outage (27.A): at least 3 distinct mints asked and none priced by
    either source, or a call to both sources failed."""

    def __init__(self, http=C.http_json, clock=time.time, sleep=time.sleep):
        self.http, self.clock = http, clock
        self.dex_pacer = C.Pacer(CALLS_PER_MIN, 60.0, clock, sleep)
        self.gk_pacer = C.Pacer(CALLS_PER_MIN, 60.0, clock, sleep)

    def read(self, mints, entry=()):
        """entry = the mints with an entry read waiting. For them `entry` in the result holds a price only if its
        liquidity is at least ENTRY_MIN_LIQ (27.2): DexScreener first, then GeckoTerminal (which is also asked for an
        entry mint whose DexScreener liquidity is under the floor). `prices` is the plain read (exits, outage test)."""
        asked = list(dict.fromkeys(mints))
        prices, dex_failed = dex_prices(asked, self.http, self.dex_pacer)
        low = [m for m in dict.fromkeys(entry) if m in prices and prices[m]["liq"] < ENTRY_MIN_LIQ]
        rest = [m for m in asked if m not in prices] + low
        gk, gk_failed, gk_called = {}, False, False
        if rest:
            gk, gk_failed = gecko_prices(rest, self.http, self.gk_pacer)
            gk_called = True
        got = dict(prices)
        for m in rest:
            if m in gk and m not in prices:
                got[m] = gk[m]
        ent = {}
        for m in dict.fromkeys(entry):
            for q in (prices.get(m), gk.get(m)):
                if q and q["liq"] >= ENTRY_MIN_LIQ:
                    ent[m] = q
                    break
        outage = (len(asked) >= OUTAGE_MIN_MINTS and not got) or (dex_failed and gk_called and gk_failed)
        return {"t": self.clock(), "prices": got, "entry": ent, "outage": bool(outage), "asked": asked}


# ---- the rule -------------------------------------------------------------------------------------------------------------

def net_pct(entry_px, entry_liq, px, liq):
    """Net % of one $20 round trip (27.C): buy at entry_px x (1 + 1.75 % + 20 / (liq / 2)); sell at px x (1 - 1.75 % -
    value / (liq / 2)) with value = $20 x px / entry_px, floored at 0."""
    buy = C.buy_fill(entry_px, entry_liq, SIZE)
    sell = C.sell_fill(px, liq, SIZE * px / entry_px)
    return round((sell / buy - 1) * 100, 4)


def control_delay(sig):
    """The control's delay d (27.B), seeded with 27 and the signature: the same d after any restart."""
    return round(random.Random("%d:%s" % (SEED, sig)).uniform(D_MIN, D_MAX), 3)


class Leg:
    def __init__(self, name, base):
        self.name, self.base = name, base          # base: t_det (G1) or t_chain + d (control)
        self.state = "wait"                        # wait, open, closed, cash, nofill, void
        self.entry = self.close = None
        self.last_px = None                        # last time a usable price came back for this coin


class Unit:
    def __init__(self, row):
        self.sig, self.mint = row["sig"], row["mint"]
        self.t_chain, self.t_det = row["t_chain"], row["t_det"]
        self.g1, self.ctl, self.d, self.void = Leg("g1", row["t_det"]), None, None, False

    def legs(self):
        return [l for l in (self.g1, self.ctl) if l]

    @property
    def resolved(self):
        return self.g1.state == "closed" and self.ctl is not None and self.ctl.state in ("closed", "cash")

    def net(self, leg):
        l = self.g1 if leg == "g1" else self.ctl
        return 0.0 if l.state == "cash" else l.close["net"]


class Engine:
    """All rule logic. clock and reader are injectable (tests); with reader=None it only reads (status, looks)."""

    def __init__(self, home=HOME, reader=None, clock=time.time):
        self.home, self.reader, self.clock = Path(home), reader, clock
        self.home.mkdir(parents=True, exist_ok=True)
        self.units, self.missed, self.outs, self.cur, self.gaps = {}, [], [], None, []
        self.n_out = 0
        self.log = C.Log(self.home / "events.jsonl")
        self.reads = C.Log(self.home / "reads.jsonl")      # one line per price read: time and mints asked (counts only)
        self.grads_path, self.off, self.last_read = self.home / "grads.jsonl", 0, 0.0
        for r in self.log.rows():                  # the state is the fold of what was logged
            self.apply(r)
        st = self._load_state()
        t0 = self.clock()
        for sig, u in self.units.items():
            for l in u.legs():
                if l.state == "open":
                    l.last_px = (st.get("last_px") or {}).get("%s:%s" % (sig, l.name), t0)
        beat = st.get("heartbeat")
        if (beat and reader is not None and t0 - beat > GAP_MIN_S and self.cur is None
                and "outage:%.3f" % beat not in self.log):
            # 27.1: our own downtime is an outage of that span: it pauses the clocks, and over 2 minutes it voids
            self.emit({"ev": "outage", "id": "outage:%.3f" % beat, "t": beat, "why": "gap"})
            self._end_outage(t0)

    # -- state -------------------------------------------------------------------------------------------------------------
    def _load_state(self):
        try:
            return json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self):
        lp = {"%s:%s" % (s, l.name): l.last_px for s, u in self.units.items() for l in u.legs() if l.state == "open"}
        C.atomic_write(self.home / "state.json", json.dumps(
            {"pid": os.getpid(), "heartbeat": self.clock(), "last_px": lp, "counts": self.counts()}, sort_keys=True))

    def emit(self, row):
        """Log first, then apply. A row whose id is already logged is not written again and not applied again."""
        if row["id"] in self.log:
            return False
        self.log.add(row)
        self.apply(row)
        return True

    def apply(self, r):
        ev = r["ev"]
        if ev == "grad":
            if r["status"] == "missed":
                self.missed.append(r)
            else:
                self.units[r["sig"]] = Unit(r)
            return
        if ev == "outage":
            self.cur, self.n_out = r["t"], self.n_out + 1
            if r.get("why") == "gap":
                self.gaps.append(r)
            return
        if ev == "outage_end":
            self.outs.append((self.cur, r["t"]))
            self.cur = None
            return
        u = self.units[r["sig"]]
        leg = u.g1 if r.get("leg") == "g1" else u.ctl
        if ev == "ctl_draw":
            u.d, u.ctl = r["d"], Leg("ctl", r["due"])
        elif ev == "fill":
            leg.state, leg.entry, leg.last_px = "open", r, r["t"]
        elif ev == "close":
            leg.state, leg.close = "closed", r
        elif ev == "nofill":                       # G1: no_price or outage (never a unit)
            leg.state, leg.close = "nofill", r
        elif ev == "cash":                         # control with no price: holds cash, net 0 %
            leg.state, leg.close = "cash", r
        elif ev == "void":
            u.void = True
            for l in u.legs():
                if l.state in ("wait", "open"):
                    l.state = "void"

    # -- time with the outages left out ----------------------------------------------------------------------------------
    def eff(self, t0, t1):
        """Seconds from t0 to t1 outside any outage: outage time stops the 120 s, 10-minute and 2-minute clocks (27.A)."""
        paused = 0.0
        for s, e in self.outs + ([(self.cur, t1)] if self.cur is not None else []):
            paused += max(0.0, min(e, t1) - max(s, t0))
        return (t1 - t0) - paused

    # -- graduations (grads.py writes grads.jsonl; this reads it) ----------------------------------------------------------
    def tail(self):
        try:
            with open(self.grads_path, "rb") as f:
                f.seek(self.off)
                raw = f.read()
        except OSError:
            return
        cut = raw.rfind(b"\n") + 1                 # a line still being written is read on the next call
        self.off += cut
        for ln in raw[:cut].splitlines():
            try:
                g = json.loads(ln)
                sig, mint, t_chain, t_det = g["sig"], g["mint"], float(g["t_chain"]), float(g["t_seen"])
            except (ValueError, KeyError, TypeError):
                continue
            lag = round(t_det - t_chain, 3)
            self.emit({"ev": "grad", "id": "grad:" + sig, "sig": sig, "mint": mint, "t_chain": t_chain, "t_det": t_det,
                       "lag": lag, "status": "missed" if lag > MISSED_S else "new"})

    # -- one round --------------------------------------------------------------------------------------------------------
    def step(self):
        now = self.clock()
        self.tail()
        ask, entry = [], []
        for u in self.units.values():
            for l in u.legs():
                if l.state == "open" or (l.state == "wait" and now >= l.base + ENTRY_DELAY_S):
                    ask.append(u.mint)
                    if l.state == "wait":
                        entry.append(u.mint)
        if not ask or self.reader is None or now - self.last_read < (READ_WAIT_S if entry else READ_OPEN_S):
            return
        self.last_read = now
        self.on_read(self.reader.read(ask, entry))

    def on_read(self, r):
        t, asked = r["t"], set(r["asked"])
        self.reads.add({"id": "read:%.3f" % t, "t": t, "n": len(asked), "outage": r["outage"]})
        if r["outage"]:
            if self.cur is None:
                self.emit({"ev": "outage", "id": "outage:%.3f" % t, "t": t})
            return                                  # during an outage nothing fires
        if self.cur is not None:
            self._end_outage(t)
        for u in list(self.units.values()):
            if u.void or u.mint not in asked:
                continue
            q = r["prices"].get(u.mint)
            for l in u.legs():
                if l.state == "wait" and t >= l.base + ENTRY_DELAY_S:
                    self._wait(u, l, r["entry"].get(u.mint), t)     # an entry read needs liquidity >= ENTRY_MIN_LIQ (27.2)
                elif l.state == "open":
                    self._open(u, l, q, t)

    def _end_outage(self, t):
        start = self.cur
        self.emit({"ev": "outage_end", "id": "outage_end:%.3f" % start, "t": t, "start": start})
        if t - start <= VOID_AFTER_S:
            return                                  # 2 minutes or less only pauses the clocks
        for sig, u in list(self.units.items()):
            if u.void:
                continue
            if u.g1.state == "wait":                # the graduation's own entry window met the outage: never a unit
                self.emit({"ev": "nofill", "id": sig + ":g1:nofill", "sig": sig, "leg": "g1", "t": t, "why": "outage"})
            elif any(l.state == "open" or (l.state == "wait" and l.base <= t) for l in u.legs()):
                self.emit({"ev": "void", "id": sig + ":void", "sig": sig, "t": t, "outage": start})

    def _wait(self, u, l, q, t):
        e = self.eff(l.base, t)
        if q and q["liq"] >= ENTRY_MIN_LIQ and e <= ENTRY_WINDOW_S:
            fill = C.buy_fill(q["px"], q["liq"], SIZE)
            self.emit({"ev": "fill", "id": "%s:%s:fill" % (u.sig, l.name), "sig": u.sig, "leg": l.name, "t": t,
                       "px": q["px"], "liq": q["liq"], "fill": fill, "src": q["src"], "dex": q.get("dex"),
                       "pair": q.get("pair")})
            if l.name == "g1":                      # the control's delay is drawn (and logged) before its entry read
                d = control_delay(u.sig)
                self.emit({"ev": "ctl_draw", "id": u.sig + ":ctl:draw", "sig": u.sig, "d": d, "due": u.t_chain + d})
        elif e >= ENTRY_WINDOW_S:
            if l.name == "g1":
                self.emit({"ev": "nofill", "id": u.sig + ":g1:nofill", "sig": u.sig, "leg": "g1", "t": t, "why": "no_price"})
            else:
                self.emit({"ev": "cash", "id": u.sig + ":ctl:cash", "sig": u.sig, "leg": "ctl", "t": t, "net": 0.0})

    def _close(self, u, l, t, why, net, q=None):
        self.emit({"ev": "close", "id": "%s:%s:close" % (u.sig, l.name), "sig": u.sig, "leg": l.name, "t": t, "why": why,
                   "net": net, "px": q and q["px"], "liq": q and q["liq"], "src": q and q["src"],
                   "dex": q and q.get("dex"), "pair": q and q.get("pair")})

    def _open(self, u, l, q, t):
        e = l.entry
        lim = e["t"] + HOLD_S
        if q:
            l.last_px = t
            if q["liq"] < DEAD_LIQ:
                self._close(u, l, t, "dead_pool", -100.0, q)
            elif q["liq"] < e["liq"] / 2:
                self._close(u, l, t, "liq_drop", net_pct(e["px"], e["liq"], q["px"], q["liq"]), q)
            elif t >= lim:
                self._close(u, l, t, "time", net_pct(e["px"], e["liq"], q["px"], q["liq"]), q)
        elif self.eff(l.last_px, t) >= DEAD_RUN_S:
            self._close(u, l, t, "dead_noprice", -100.0)
        elif t >= lim and self.eff(lim, t) >= GRACE_S:
            self._close(u, l, t, "dead_grace", -100.0)

    # -- counts only (27.D: no price, no return before the first look) ----------------------------------------------------
    def counts(self):
        us = list(self.units.values())
        g1 = [u.g1.state for u in us]
        return {"graduations": len(us) + len(self.missed), "missed": len(self.missed),
                "g1_fills": sum(u.g1.entry is not None for u in us),
                "g1_no_price": sum(u.g1.state == "nofill" and u.g1.close["why"] == "no_price" for u in us),
                "g1_outage": sum(u.g1.state == "nofill" and u.g1.close["why"] == "outage" for u in us),
                "g1_open": g1.count("open"), "g1_closed": g1.count("closed"),
                "ctl_open": sum(u.ctl is not None and u.ctl.state == "open" for u in us),
                "ctl_cash": sum(u.ctl is not None and u.ctl.state == "cash" for u in us),
                "voided": sum(u.void for u in us), "outages": self.n_out, "gaps": len(self.gaps),
                "resolved_units": sum(u.resolved and not u.void for u in us)}

    def read_gap_p90_s(self):
        """p90 of the seconds between consecutive price reads (the 10 a minute caps can stretch them); None under 2 reads."""
        ts = sorted(x["t"] for x in self.reads.rows())
        d = sorted(b - a for a, b in zip(ts, ts[1:]))
        return round(d[int(0.9 * (len(d) - 1))], 1) if d else None

    # -- looks (27.D) -----------------------------------------------------------------------------------------------------
    def counted(self):
        return sorted((u for u in self.units.values() if u.resolved and not u.void), key=lambda u: (u.t_chain, u.sig))

    def _ready(self, n):
        """The first n counted units, or SystemExit: needs n resolved units and no earlier unit or candidate still open."""
        cs = self.counted()
        if len(cs) < n:
            raise SystemExit("not ready: %d of %d units resolved" % (len(cs), n))
        last = cs[n - 1].t_chain
        for u in self.units.values():
            if u.void or u.resolved or u.g1.state in ("nofill", "void"):
                continue
            if u.t_chain <= last:
                raise SystemExit("not ready: %s (t_chain <= the %dth unit) is still open" % (u.sig[:8], n))
        return cs

    def _voided(self, lo, hi):
        return [u for u in self.units.values() if u.void and lo < u.t_chain <= hi]


def bootstrap_lo(units, q, n=None, seed=SEED):
    """The q quantile of mean(G1) - mean(control) over whole-coin resamples (27.D check 4). Every unit counts."""
    n = n or BOOT
    by = {}
    for u in units:
        a = by.setdefault(u.mint, [0.0, 0.0, 0])
        a[0] += u.net("g1")
        a[1] += u.net("ctl")
        a[2] += 1
    coins = list(by.values())
    m, rng, gains = len(coins), random.Random(seed), []
    for _ in range(n):
        g = c = k = 0
        for i in rng.choices(range(m), k=m):
            x = coins[i]
            g, c, k = g + x[0], c + x[1], k + x[2]
        gains.append((g - c) / k)
    gains.sort()
    return gains[int(q * n)]


def checks(units, q):
    """The four 27.D checks on these units."""
    g = [u.net("g1") for u in units]
    top3 = sorted(range(len(g)), key=lambda i: -g[i])[:3]
    rest = [x for i, x in enumerate(g) if i not in top3]
    t0, t1 = min(u.t_chain for u in units), max(u.t_chain for u in units)
    w = (t1 - t0) / 4 or 1.0
    sl = [[], [], [], []]
    for u in units:
        sl[min(3, int((u.t_chain - t0) / w))].append(u.net("g1"))
    pos = sum(1 for s in sl if s and statistics.mean(s) > 0)
    lo = bootstrap_lo(units, q)
    out = {"n": len(units), "g1_mean": statistics.mean(g), "g1_median": statistics.median(g),
           "ctl_mean": statistics.mean(u.net("ctl") for u in units),
           "g1_mean_without_best3": statistics.mean(rest) if rest else None, "slices_positive": pos,
           "slice_means": [statistics.mean(s) if s else None for s in sl], "gain_lo": lo, "q": q}
    out["c1_mean_median_above_0"] = out["g1_mean"] > 0 and out["g1_median"] > 0
    out["c2_mean_without_best3_above_0"] = bool(rest) and out["g1_mean_without_best3"] > 0
    out["c3_slices_3_of_4"] = pos >= 3
    out["c4_gain_bound_above_0"] = lo > 0
    return out


def _report(eng, units, voided, q, extra):
    c = checks(units, q)
    share = len(voided) / (len(voided) + len(units))
    ex = [u for u in units if u.g1.close["why"] not in ("dead_noprice", "dead_grace")]
    c.update(extra)
    c.update({"voided_units": [{"sig": u.sig, "mint": u.mint, "t_chain": u.t_chain} for u in voided],
              "voided": len(voided), "voided_share": share, "c5_voided_within_20pct": share <= VOID_MAX,
              "cash_controls": sum(u.ctl.state == "cash" for u in units),
              "per_coin_no_price_exits": len(units) - len(ex),
              "g1_mean_without_per_coin_no_price_exits": statistics.mean(u.net("g1") for u in ex) if ex else None,
              "outage_graduations": sum(u.g1.state == "nofill" and u.g1.close["why"] == "outage"
                                        for u in eng.units.values()),
              "no_price_graduations": sum(u.g1.state == "nofill" and u.g1.close["why"] == "no_price"
                                          for u in eng.units.values()),
              "outages": eng.n_out})
    c["pass"] = all(c[k] for k in ("c1_mean_median_above_0", "c2_mean_without_best3_above_0", "c3_slices_3_of_4",
                                   "c4_gain_bound_above_0", "c5_voided_within_20pct"))
    return c


def _write_once(path, obj):
    try:
        with open(path, "x", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(obj, indent=1, sort_keys=True))
            f.flush()
            os.fsync(f.fileno())
    except FileExistsError:
        raise SystemExit("%s exists: each look runs once" % Path(path).name) from None


def look(home, n):
    """Formal dev look at the first n units (27.D). Refuses: n not in LOOKS, a second run, not ready."""
    home = Path(home)
    if n not in LOOKS:
        raise SystemExit("looks are only at %s" % (LOOKS,))
    path = home / ("look-%d.json" % n)
    if path.exists():
        raise SystemExit("%s exists: each look runs once" % path.name)
    eng = Engine(home)
    units = eng._ready(n)[:n]
    voided = eng._voided(-1, units[-1].t_chain)
    rep = _report(eng, units, voided, Q_DEV, {"look": n})
    _write_once(path, rep)
    return rep


def holdout(home):
    """The holdout (units 1,501 to 3,000), once, after a dev look passed (27.D)."""
    home = Path(home)
    path = home / "holdout.json"
    if path.exists():
        raise SystemExit("holdout.json exists: the holdout is read once")
    passed = []
    for n in LOOKS:
        p = home / ("look-%d.json" % n)
        if p.exists() and json.loads(p.read_text(encoding="utf-8")).get("pass"):
            passed.append(n)
    if not passed:
        raise SystemExit("not open: no dev look has passed")
    eng = Engine(home)
    cs = eng._ready(HOLD_N)
    units = cs[DEV_N:HOLD_N]
    voided = eng._voided(cs[DEV_N - 1].t_chain, units[-1].t_chain)
    rep = _report(eng, units, voided, Q_HOLD, {"dev_passed_at": passed})
    _write_once(path, rep)
    return rep


# ---- the process ------------------------------------------------------------------------------------------------------------

def take_lock(home):
    import msvcrt
    p = Path(home) / "step1.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a+")
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        raise SystemExit("another step1.py holds %s" % p) from None
    C.atomic_write(Path(home) / "step1.pid", str(os.getpid()))
    return f


def refuse_live_folder():
    live = (Path.home() / "trading-desk").resolve()
    if C.HERE == live or live in C.HERE.parents:
        raise SystemExit("step1.py never runs from the live desk folder")


def run(home=HOME):
    refuse_live_folder()
    lock = take_lock(home)
    log = lambda m: print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), C.mask(m)), flush=True)
    eng = Engine(home, reader=Reader())
    watcher = threading.Thread(target=G.watch, args=(str(home), 1e6), daemon=True)   # grads.py unchanged: polls, parses
    watcher.start()
    log("step1: start, %d units, %s" % (len(eng.units), eng.counts()))
    beat = 0.0
    try:
        while True:
            if not watcher.is_alive():
                raise SystemExit("the grads.py watcher stopped")     # the runner restarts the process
            try:
                eng.step()
            except Exception as e:                  # one bad round never stops the process
                log("step1 round: %s" % C.mask(e))
            if time.time() - beat >= 10:
                eng.save()
                beat = time.time()
            time.sleep(1.0)
    finally:
        lock.close()


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("status")
    sub.add_parser("holdout")
    sub.add_parser("look").add_argument("n", type=int)
    a = ap.parse_args(argv)
    if a.cmd == "run":
        run()
    elif a.cmd == "status":
        e = Engine(HOME)
        print(json.dumps(dict(e.counts(), read_gap_p90_s=e.read_gap_p90_s(), reads=len(e.reads.ids)), indent=1, sort_keys=True))
    elif a.cmd == "look":
        print(json.dumps(look(HOME, a.n), indent=1, sort_keys=True))
    else:
        print(json.dumps(holdout(HOME), indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
