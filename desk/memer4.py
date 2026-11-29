"""R4 shadow recorder: candidate C6 `raydium_deep_aged`, Raydium AMM v4 only, and its control P0r.

The rule is Meambot `research/bestmodel/PREREG-R4.md` (registered at commit 1a40204, Amendment 1 included); the process
is `research/bestmodel/PLAN-R4.md` there. Paper only: no wallet, key or order. Trades count from the deploy time this
recorder writes on its first pass (PLAN-R4 step 4), never from the registration commit.

This is an observer. It reads the desk's snapshots, screens and 15-minute decision clock, keeps its own state
(model.json key STATE_KEY) and its own log (r4.jsonl), and changes nothing the desk decides: not P0, not the screen,
not the docs/MEME.md section 2/3 exits or costs, not shadows.jsonl, not the GeckoTerminal budget. desk/meme.py calls
observe() once per pass inside a try block, so a failure here stays on this study's record.

Changing a number here after an R4 result is seen voids the test (PREREG-R4.md, pass bar: no loosening).
"""
import json
import urllib.request

STATE_KEY = "r4_v1"
LOG = "r4.jsonl"
PREREG = "Meambot research/bestmodel/PREREG-R4.md @ 1a40204"
ARMS = ("r4", "p0r")

AMM_V4 = "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8"     # Raydium AMM v4 program (Amendment 1)
RPC = "https://api.mainnet-beta.solana.com"
QUOTES = {"So11111111111111111111111111111111111111112": "SOL",
          "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC",
          "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT"}

# universe and entry (frozen)
MIN_AGE_H = 24.0
MIN_LIQ = 100000.0
MIN_V1H = 20000.0
MIN_R6H = -30.0               # pc_h6 > -30 %, R4 only (P0r shares the age, liquidity and volume floors)
FILL_AFTER_S = 60             # fill at the first snapshot 60-150 s after the decision, or cancel
FILL_BY_S = 150
SIZE = 20.0                   # $ per position
MAX_OPEN = 4                  # per arm, pending fills included
ARM_CASH = 1000.0
COOLDOWN_S = 3600             # 60-minute no-rebuy after an exit, per arm and mint

# exits (shared contract): the next sampled price, never the trigger price
STOP_PCT = -15.0
TARGET_PCT = 30.0
LIQ_PULL = 0.5
HOLD_S = 4 * 3600

# costs
POOL_FEE = 0.0025             # AMM v4, per side
NETWORK_PCT = 0.03            # measured round trip at $5 (nightly swap-costs 2026-11-22)
RETRY_SHARE = 0.125           # failed-tx penalty: this share of attempts retried one tick later at that tick's price
RETRY_S = 15 * 60             # one tick = the 15-minute decision tick
RETRY_GIVE_UP_S = 4 * 3600    # a retry price never sampled this long after it was due is recorded as missing
STRESS_PP = 1.0               # measured + 1 pp round trip
FLAT_PCT = 4.0                # flat 4 % round trip

OWNER_CHECKS_PER_RUN = 3      # read-only getAccountInfo calls one pass may make
PAIR_FETCHES_PER_RUN = 6      # DexScreener pair reads for open positions the desk's snapshot did not cover


# ---- pure rules ----------------------------------------------------------------------------------------------------

def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def px_liq(p):
    p = p or {}
    return (_num(p.get("priceUsd")) or None), _num((p.get("liquidity") or {}).get("usd"))


def venue(p):
    """('v4?', None) for a Raydium pair whose labels are absent or empty (it still needs the owner check),
    ('excluded', why) for a labelled Raydium pair, ('other', None) for any other venue."""
    if (p.get("dexId") or "") != "raydium":
        return "other", None
    labels = p.get("labels")
    if labels:
        return "excluded", "raydium pair labelled %s (not AMM v4)" % ",".join(str(x) for x in labels)
    return "v4?", None


def owner_verdict(owner):
    """(ok, why) for the owner program read from the pool account; None (no answer) is a fail."""
    if owner is None:
        return False, "owner check failed (unknown = fail)"
    if owner != AMM_V4:
        return False, "pool owner %s is not Raydium AMM v4" % owner
    return True, None


def floors(f):
    """The age, liquidity and h1 volume floors both arms share."""
    return bool(f.get("age_h") is not None and f["age_h"] >= MIN_AGE_H and f.get("liq") is not None
                and f["liq"] >= MIN_LIQ and (f.get("v1h") or 0) >= MIN_V1H)


def decide(p, f, screen_verdict, v4):
    """{arm: True/False} for one decision tick. v4: True (owner confirmed), False (excluded) or None (not Raydium).
    R4: Raydium AMM v4, quote SOL/USDC/USDT, floors, pc_h6 > -30 %, the desk's plain screen 'pass' (unknown = fail).
    P0r: every Solana venue on the same floors; its Raydium pools are AMM v4 only by the same rule."""
    if p.get("chainId") != "solana" or not floors(f):
        return {"r4": False, "p0r": False}
    raydium = (p.get("dexId") or "") == "raydium"
    if raydium and v4 is not True:
        return {"r4": False, "p0r": False}
    quote = ((p.get("quoteToken") or {}).get("address") or "")
    r4 = bool(raydium and quote in QUOTES and f.get("r6h") is not None and f["r6h"] > MIN_R6H
              and screen_verdict == "pass")
    return {"r4": r4, "p0r": True}


def exit_sample(entry_px, entry_ts, entry_liq, px, liq, now):
    """(price, why) or None for one sample. Missing price or zero liquidity = total loss. Stop first when more than
    one applies; every exit is at the sampled price."""
    if not px or (liq is not None and liq <= 0):
        return 0.0, "missing"
    if px <= entry_px * (1 + STOP_PCT / 100):
        return px, "stop"
    if px >= entry_px * (1 + TARGET_PCT / 100):
        return px, "target"
    if entry_liq and liq is not None and liq < entry_liq * LIQ_PULL:
        return px, "liquidity"
    if now >= entry_ts + HOLD_S:
        return px, "time"
    return None


def impact(size, liq):
    """Price impact of one leg: size against half the pool (the desk's own impact formula)."""
    return size / (liq / 2) if liq and liq > 0 else 1.0


def leg_net(entry_px, entry_liq, exit_px, exit_liq, size=SIZE):
    """Net %, primary costs, for one entry and one exit price: pool fee and impact on both legs, network once."""
    if not exit_px or not entry_px:
        return -100.0
    buy = entry_px * (1 + POOL_FEE + impact(size, entry_liq))
    sell = exit_px * (1 - POOL_FEE - impact(size, exit_liq))
    if sell <= 0:
        return -100.0
    return (sell / buy - 1) * 100 - NETWORK_PCT


def nets(row):
    """The reported nets for a closed row. primary: the expected net with each leg's attempt retried one tick later
    at RETRY_SHARE (a missing retry exit is a total loss; a missing retry entry is no trade, 0 %). Plus the two
    required stresses and the no-retry figure."""
    q = RETRY_SHARE
    e0 = (row["entry_px"], row["entry_liq"])
    e1 = (row.get("entry_retry_px"), row.get("entry_retry_liq"))
    x0 = (row["exit_px"], row.get("exit_liq"))
    x1 = (row.get("exit_retry_px"), row.get("exit_retry_liq"))
    total = 0.0
    for ew, (epx, eliq) in ((1 - q, e0), (q, e1)):
        for xw, (xpx, xliq) in ((1 - q, x0), (q, x1)):
            total += ew * xw * (0.0 if not epx else leg_net(epx, eliq, xpx, xliq))
    plain = leg_net(e0[0], e0[1], x0[0], x0[1])
    flat = -100.0 if not x0[0] else (x0[0] * (1 - FLAT_PCT / 200) / (e0[0] * (1 + FLAT_PCT / 200)) - 1) * 100
    return {"net_pct": round(total, 4), "net_no_retry_pct": round(plain, 4),
            "net_plus_1pp_pct": round(total - STRESS_PP, 4), "net_flat_4_pct": round(flat, 4)}


# ---- the observer --------------------------------------------------------------------------------------------------

def new(now):
    return {"deployed_ts": now, "prereg": PREREG, "owners": {}, "pending": [], "open": [], "settling": [],
            "cool": {}, "cash": {a: ARM_CASH for a in ARMS}, "counts": {a: {"decided": 0, "filled": 0, "cancelled": 0,
                                                                          "closed": 0} for a in ARMS},
            "excluded_pools": 0, "error": None}


def rpc_owner(pool, timeout=10):
    """Owner program of a pool account, from one read-only getAccountInfo (no data bytes). None: no such account."""
    from . import meme
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "getAccountInfo",
                       "params": [pool, {"encoding": "base64", "commitment": "confirmed",
                                         "dataSlice": {"offset": 0, "length": 0}}]}).encode()
    req = urllib.request.Request(RPC, body, {"Content-Type": "application/json", "User-Agent": meme.UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    if "error" in d:
        raise RuntimeError("RPC error %s" % (d["error"].get("code") if isinstance(d["error"], dict) else d["error"]))
    v = (d.get("result") or {}).get("value")
    return v.get("owner") if isinstance(v, dict) else None


def _iso(ts):
    from . import meme
    return meme._iso(ts)


def observe(study, now, decided, snap, screens, features, fetch_pair, owner_of, log):
    """One pass. decided: keys the desk decided on this pass (its 15-minute clock). snap: {key: DexScreener pair}.
    features: pair -> feature dict (memerules.features_from_pair). fetch_pair(pool) -> pair or None for an open
    position the snapshot did not cover. owner_of(pool) -> owner program (raises on a failed check), or None when no
    checker is available (then every Raydium pool is unknown = excluded). log(row) appends to r4.jsonl."""
    budget = {"owner": OWNER_CHECKS_PER_RUN, "pair": PAIR_FETCHES_PER_RUN}
    fetched = {}

    def sample(key, pool):
        p = snap.get(key)
        if p and p.get("pairAddress") == pool:
            return p
        if pool in fetched:
            return fetched[pool]
        if budget["pair"] <= 0:
            return None
        budget["pair"] -= 1
        try:
            fetched[pool] = fetch_pair(pool)
        except Exception:
            fetched[pool] = None
        return fetched[pool]

    def retry_fill(row, side):
        """Record the retry price for one leg once a sample at or after its due time exists."""
        due = row[side + "_ts"] + RETRY_S
        if row.get(side + "_retry_done") or now < due:
            return
        p = sample(row["key"], row["pool"])
        if p is not None:
            px, liq = px_liq(p)
            row.update({side + "_retry_px": px, side + "_retry_liq": liq, side + "_retry_ts": now,
                        side + "_retry_done": True})
        elif now >= due + RETRY_GIVE_UP_S:
            row.update({side + "_retry_px": None, side + "_retry_liq": None, side + "_retry_ts": None,
                        side + "_retry_done": True})

    # 1. exits for open positions (a position filled this pass is first sampled next pass)
    for pos in list(study["open"]):
        retry_fill(pos, "entry")
        p = sample(pos["key"], pos["pool"])
        if p is None:
            continue
        px, liq = px_liq(p)
        hit = exit_sample(pos["entry_px"], pos["entry_ts"], pos["entry_liq"], px, liq, now)
        pos["checked"] = now
        if not hit:
            continue
        study["open"].remove(pos)
        pos.update(exit_ts=now, exit_at=_iso(now), exit_px=hit[0], exit_liq=liq, why=hit[1],
                   gap_s=round(now - pos.get("last_seen", pos["entry_ts"]), 1))
        study["cool"][pos["arm"] + ":" + pos["key"]] = now + COOLDOWN_S
        study["settling"].append(pos)
    for pos in study["open"]:
        if pos.get("checked") == now:
            pos["last_seen"] = now

    # 2. settle: a close is written once both retry prices are known
    for row in list(study["settling"]):
        retry_fill(row, "entry")
        retry_fill(row, "exit")
        if row.get("entry_retry_done") and row.get("exit_retry_done"):
            study["settling"].remove(row)
            row = dict(row, **nets(row))
            for k in ("checked", "last_seen", "entry_retry_done", "exit_retry_done"):
                row.pop(k, None)
            study["cash"][row["arm"]] = round(study["cash"][row["arm"]] + SIZE * (1 + row["net_pct"] / 100), 6)
            study["counts"][row["arm"]]["closed"] += 1
            log(dict(row, event="close"))

    # 3. fills due from earlier decisions
    for pe in list(study["pending"]):
        if now - pe["decided"] < FILL_AFTER_S:
            continue
        study["pending"].remove(pe)
        p = snap.get(pe["key"])
        px, liq = px_liq(p if p and p.get("pairAddress") == pe["pool"] else None)
        is_open = sum(1 for x in study["open"] if x["arm"] == pe["arm"])
        ok = now - pe["decided"] <= FILL_BY_S and px and liq and liq > 0 and is_open < MAX_OPEN
        why = None if ok else ("no price in the 60-150 s fill window" if not (px and liq and liq > 0)
                               or now - pe["decided"] > FILL_BY_S else "arm already holds %d" % MAX_OPEN)
        log({"event": "fill" if ok else "cancel", "at": _iso(now), "ts": now, "arm": pe["arm"], "key": pe["key"],
             "pool": pe["pool"], "decided": pe["decided"], "px": px, "liq": liq, "why": why})
        if not ok:
            study["counts"][pe["arm"]]["cancelled"] += 1
            continue
        study["counts"][pe["arm"]]["filled"] += 1
        study["cash"][pe["arm"]] = round(study["cash"][pe["arm"]] - SIZE, 6)
        study["open"].append({"arm": pe["arm"], "key": pe["key"], "symbol": pe.get("symbol"), "pool": pe["pool"],
                              "dex": pe["dex"], "quote": pe.get("quote"), "decided": pe["decided"],
                              "entry_ts": now, "entry_at": _iso(now), "entry_px": px, "entry_liq": liq, "size": SIZE,
                              "screen": pe.get("screen"), "f": pe.get("f")})

    # 4. decisions on the desk's 15-minute clock
    held = {(x["arm"], x["key"]) for x in study["open"] + study["pending"] + study["settling"]}
    load = {a: sum(1 for x in study["open"] + study["pending"] if x["arm"] == a) for a in ARMS}
    for key in decided:
        p = snap.get(key)
        if not p or not p.get("pairAddress"):
            continue
        pool = p["pairAddress"]
        f = features(p)
        if not floors(f) or p.get("chainId") != "solana":
            continue                                     # outside both arms: no owner check, nothing to log
        kind, why = venue(p)
        v4 = None
        if kind == "excluded":
            v4 = False
            if pool not in study["owners"]:
                study["owners"][pool] = {"ts": now, "owner": None, "ok": False, "why": why}
                study["excluded_pools"] += 1
                log({"event": "exclude", "at": _iso(now), "ts": now, "key": key, "pool": pool, "dex": p.get("dexId"),
                     "labels": p.get("labels"), "owner": None, "why": why})
        elif kind == "v4?":
            rec = study["owners"].get(pool)
            if rec is None:
                if owner_of is not None and budget["owner"] <= 0:
                    continue                             # checked on a later tick; no decision without the check
                budget["owner"] -= 1
                owner, err = None, None
                if owner_of is None:
                    err = "no owner checker on this desk"
                else:
                    try:
                        owner = owner_of(pool)
                    except Exception as e:
                        err = "%s: %s" % (type(e).__name__, e)
                ok, why = owner_verdict(owner)
                if err:
                    why = "owner check failed (%s; unknown = fail)" % err
                rec = study["owners"][pool] = {"ts": now, "owner": owner, "ok": ok, "why": why}
                if not ok:
                    study["excluded_pools"] += 1
                    log({"event": "exclude", "at": _iso(now), "ts": now, "key": key, "pool": pool,
                         "dex": p.get("dexId"), "labels": p.get("labels"), "owner": owner, "why": why})
            v4 = rec["ok"]
        verdict = (screens.get(key) or {}).get("verdict", "unknown")
        dec = decide(p, f, verdict, v4)
        px, liq = px_liq(p)
        for arm in ARMS:
            if not dec[arm] or (arm, key) in held or now < study["cool"].get(arm + ":" + key, 0) \
                    or load[arm] >= MAX_OPEN or not px:
                continue
            quote = QUOTES.get(((p.get("quoteToken") or {}).get("address") or ""))
            small = {x: (round(y, 4) if isinstance(y, float) else y) for x, y in f.items()}
            study["pending"].append({"arm": arm, "key": key, "symbol": (p.get("baseToken") or {}).get("symbol"),
                                     "pool": pool, "dex": p.get("dexId"), "quote": quote, "decided": now,
                                     "screen": verdict, "f": small})
            held.add((arm, key))
            load[arm] += 1
            study["counts"][arm]["decided"] += 1
            log({"event": "decide", "at": _iso(now), "ts": now, "arm": arm, "key": key, "pool": pool,
                 "dex": p.get("dexId"), "quote": quote, "px": px, "liq": liq, "screen": verdict, "f": small})
