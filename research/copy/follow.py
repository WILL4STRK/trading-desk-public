"""C1 / C1-S follower (docs/MEME.md section 19.B). Paper only: no wallet, no signing key, no order path. It watches the frozen
wallets over a read-only Helius log subscription, parses their swaps, and books paper copies from DexScreener prices.

    python research/copy/follow.py run       the long-running process (one at a time: an OS lock on state\\follow.lock)
    python research/copy/follow.py status    counts from state.json
    python research/copy/follow.py run --fast-alerts   also the alert-only fast path (research/copy/fastpath.py): a second
                                             subscription at "processed" that pushes calls and writes calls.jsonl. It never
                                             touches the paper engine; fills are the same with it or without it. It is
                                             the only source of C1's phone alerts (19.6); the paper engine pushes nothing.
    python research/copy/follow.py calls     the fast path's latency: median and p90 of t_push - t_chain

Logs (append-only JSONL, one unique id per line, so a restart never duplicates a line) in C:\\Trading\\research\\copy\\:
events.jsonl (every followed-wallet swap, its detection lag, missed or not), fills.jsonl (paper legs), skips.jsonl,
closes.jsonl (closed copies: net, the wallet's own result, copy gap), alerts.jsonl. state.json is replaced atomically.
"""
import argparse
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research.copy import common as C

DEX = "https://api.dexscreener.com/tokens/v1/solana/%s"
RUGCHECK_SUM = "https://api.rugcheck.xyz/v1/tokens/%s/report/summary"
SAMPLE_EVERY = 5.0
POSITION_EVERY = 30.0
SETTINGS_EVERY = 3600.0
PING_EVERY = 30.0
SEEN_KEEP = 20000
SAVE_EVERY_S = 1.0             # state.json (about 3 MB) at most once a second, and on exit (19.10)
ASK_EVERY_S = 1.0              # DexScreener re-asks for copies waiting on a price, at most once a second (19.10)
LAG_WINDOW_S = 600.0           # C1 detection lag p90 over this window, for the watchdog (state.json c1_lag)


class Every:
    """Calls fn at most once every `s` seconds; force=True calls it now (on exit)."""

    def __init__(self, s, fn, clock=time.time):
        self.s, self.fn, self.clock, self.last = s, fn, clock, None

    def __call__(self, force=False):
        now = self.clock()
        if force or self.last is None or now - self.last >= self.s:
            self.last = now
            self.fn()


# ---- the frozen lists -> who we follow ---------------------------------------------------------------------------------------

CONFIG = C.HERE / "follow-config.json"           # {"lists": ["C1"]}: the frozen lists this follower follows, nothing else
LIST_FILES = {"C1": "WALLETS-C1.json", "C1S": "WALLETS-C1S.json"}


def load_config(path=None):
    """The list names in follow-config.json. Only these are loaded: a WALLETS-*.json that happens to sit in the folder is
    never read. An unknown name, an empty list or a missing file stops the follower."""
    p = Path(path or CONFIG)
    try:
        names = json.loads(p.read_text(encoding="utf-8")).get("lists")
    except (OSError, ValueError, AttributeError) as e:
        raise SystemExit("cannot read %s: %s" % (p.name, e))
    if not isinstance(names, list) or not names or any(n not in LIST_FILES for n in names) or len(set(names)) != len(names):
        raise SystemExit("%s must name one or more of %s" % (p.name, sorted(LIST_FILES)))
    return names


def load_roles(lists=("C1",), paths=None, check=C.frozen_check):
    """wallet -> roles from the named frozen lists only. paths: {name: path} overrides (tests). A named list that is
    missing stops the follower: it never follows less than its config says without saying so."""
    paths = dict(paths or {})
    for n in lists:
        if n not in LIST_FILES:
            raise SystemExit("unknown list %r" % n)
        p = Path(paths.get(n) or C.HERE / LIST_FILES[n])
        if not p.exists():
            raise SystemExit("%s is named in the follower's config but missing" % p.name)
        paths[n] = p
    roles, frozen = {}, {}
    c1_path = paths.get("C1") if "C1" in lists else None
    c1s_path = paths.get("C1S") if "C1S" in lists else None

    def add(w, arm, start, cluster=None):
        stats = {k: w.get(k) for k in ("runners", "early_buys", "swaps_per_day", "realized_sol", "win_share", "rules",
                                       "lead_mints", "lead_median_s") if w.get(k) is not None}
        roles.setdefault(w["address"], []).append({"arm": arm, "tag": w["tag"], "cluster": cluster, "stats": stats,
                                                   "start": start})
    if c1_path:
        fz = check(c1_path)
        frozen["C1"] = fz
        doc = json.loads(c1_path.read_text(encoding="utf-8"))
        if doc.get("started"):
            for w in doc.get("c1") or []:
                add(w, "C1", fz["start"])
            for w in doc.get("random") or []:
                add(w, "random", fz["start"])
    if c1s_path:
        fz = check(c1s_path)
        frozen["C1S"] = fz
        doc = json.loads(c1s_path.read_text(encoding="utf-8"))
        for w in doc.get("sides") or []:
            add(w, "C1S", fz["start"], w.get("cluster"))
        for w in doc.get("mains") or []:
            add(w, "main", fz["start"], w.get("cluster"))
    return roles, frozen


# ---- prices -----------------------------------------------------------------------------------------------------------------

def dex_prices(mints, http=C.http_json, clock=time.time):
    """{mint: {px, liq, native (SOL per token), pool, symbol, t, mcap}} from DexScreener, the pair with the most liquidity.
    `t` is the local time the answer arrived (the sample time). SOL's own USD price converts non-SOL quotes."""
    out = {}
    ms = [m for m in dict.fromkeys(mints) if C.B58.match(m)]
    for i in range(0, len(ms), 30):
        chunk = ms[i:i + 30]
        try:
            pairs = http(DEX % ",".join(chunk))
        except RuntimeError:
            continue
        t = clock()
        if not isinstance(pairs, list):
            continue
        sol_usd = None
        best = {}
        for p in pairs:
            base = (p.get("baseToken") or {}).get("address")
            liq = (p.get("liquidity") or {}).get("usd")
            if base in chunk and (base not in best or (liq or 0) > ((best[base].get("liquidity") or {}).get("usd") or 0)):
                best[base] = p
        for m, p in best.items():
            try:
                px = float(p.get("priceUsd") or 0) or None
            except ValueError:
                px = None
            q = (p.get("quoteToken") or {}).get("address")
            native = None
            try:
                if q == C.SOL_MINT:
                    native = float(p.get("priceNative") or 0) or None
                elif px:
                    sol_usd = sol_usd or sol_price(http, clock)
                    native = px / sol_usd if sol_usd else None
            except ValueError:
                pass
            out[m] = {"px": px, "liq": (p.get("liquidity") or {}).get("usd"), "native": native, "pool": p.get("pairAddress"),
                      "symbol": (p.get("baseToken") or {}).get("symbol") or m[:6], "t": t,
                      "mcap": p.get("marketCap") or p.get("fdv"),       # Telegram text only; the paper engine never reads
                      "dex": p.get("dexId")}                            # mcap or dex
    return out


_SOL = {"t": -1e18, "v": None}


def sol_price(http=C.http_json, clock=time.time):
    """SOL in USD from DexScreener (the most liquid SOL/USDC or SOL/USDT pair), cached for 60 s."""
    if clock() - _SOL["t"] < 60 and _SOL["v"]:
        return _SOL["v"]
    try:
        pairs = http(DEX % C.SOL_MINT)
    except RuntimeError:
        return _SOL["v"]
    best = None
    for p in pairs if isinstance(pairs, list) else []:
        if ((p.get("baseToken") or {}).get("address") == C.SOL_MINT and (p.get("quoteToken") or {}).get("symbol") in ("USDC", "USDT")
                and p.get("priceUsd") and (best is None or ((p.get("liquidity") or {}).get("usd") or 0) > ((best.get("liquidity") or {}).get("usd") or 0))):
            best = p
    if best:
        _SOL.update(t=clock(), v=float(best["priceUsd"]))
    return _SOL["v"]


# ---- alerts -----------------------------------------------------------------------------------------------------------------

class Alerter:
    """The desk's ntfy settings (server and topic) for the fast path's pushes (fastpath.py, 19.6). The engine itself no longer
    pushes anything. send() is kept for the cap tests: at most 20 in any hour (the sent times live in state)."""

    def __init__(self, state, log, settings=C.ntfy_settings, post=None, clock=time.time):
        self.state, self.log, self.settings, self.clock = state, log, settings, clock
        self.post = post or self._post
        self.server, self.topic, self.read_at = None, "", -1e18

    def _post(self, server, body):
        C.http_json(server, body)

    def refresh(self):
        now = self.clock()
        if now - self.read_at >= SETTINGS_EVERY:
            self.read_at = now
            try:
                self.server, self.topic = self.settings()
            except Exception as e:
                self.state.setdefault("errors", []).append("settings: %s" % C.mask(e))

    def send(self, aid, title, message):
        if aid in self.log:
            return "dup"
        self.refresh()
        now = self.clock()
        sent = [t for t in self.state.get("alert_times", []) if now - t < 3600]
        self.state["alert_times"] = sent
        if not self.topic:
            status = "no_topic"
        elif len(sent) >= C.ALERT_CAP:
            status = "capped"
        else:
            try:
                self.post(self.server, {"topic": self.topic, "title": title, "message": message, "tags": ["memo"]})
                sent.append(now)
                status = "sent"
            except Exception as e:
                status = "error: %s" % C.mask(e)
        self.log.add({"id": aid, "t": now, "title": title, "status": status})
        return status


# ---- the paper engine -------------------------------------------------------------------------------------------------------

class Engine:
    """All copy rules of 19.B. Pure apart from the injected price, check and alert functions and the clock, so tests drive it
    with fixtures. Every id is deterministic (signature, wallet, arm, leg), and a leg already in fills.jsonl is replayed from
    the log instead of being filled again, so a restart cannot duplicate or re-price anything."""

    def __init__(self, home, roles, prices, check, alerter=None, clock=time.time):
        self.home = Path(home)
        self.roles, self.prices, self.check, self.clock = roles, prices, check, clock
        self.events = C.Log(self.home / "events.jsonl")
        self.fills = C.Log(self.home / "fills.jsonl")
        self.skips = C.Log(self.home / "skips.jsonl")
        self.closes = C.Log(self.home / "closes.jsonl")
        self.alerts_log = C.Log(self.home / "alerts.jsonl")
        self.state_path = self.home / "state.json"
        self.state = self._load()
        self.alerter = alerter(self.state, self.alerts_log) if alerter else None
        self._fill_rows = {r["id"]: r for r in self.fills.rows()}
        self.last_pos_check = 0.0
        self.last_ask = None
        self.c1_lags = []                               # (t_det, lag) of C1 detections, for the watchdog

    def _load(self):
        if self.state_path.exists():
            s = json.loads(self.state_path.read_text(encoding="utf-8"))
        else:
            s = {}
        for k, v in (("positions", {}), ("pending", []), ("seen", []), ("last_sig", {}), ("mint_checks", {}),
                     ("alert_times", []), ("counts", {}), ("errors", [])):
            s.setdefault(k, v)
        return s

    def save(self):
        self.state["seen"] = self.state["seen"][-SEEN_KEEP:]
        self.state["errors"] = self.state["errors"][-50:]
        self.state["heartbeat"] = self.clock()
        cut = self.clock() - LAG_WINDOW_S
        self.c1_lags = [x for x in self.c1_lags if x[0] >= cut]
        lags = sorted(x[1] for x in self.c1_lags)
        self.state["c1_lag"] = {"n": len(lags), "p90": round(lags[int(len(lags) * 0.9)], 1) if lags else None}
        C.atomic_write(self.state_path, json.dumps(self.state, sort_keys=True))

    def count(self, k):
        self.state["counts"][k] = self.state["counts"].get(k, 0) + 1

    def skip(self, sid, arm, mint, why, **extra):
        if self.skips.add(dict({"id": sid, "t": self.clock(), "arm": arm, "mint": mint, "why": why}, **extra)):
            self.count("skip_" + why.split(":")[0])

    # -- detection
    def on_tx(self, tx, t_det):
        """Every swap of a followed wallet in this transaction."""
        sig = (tx["transaction"].get("signatures") or [None])[0]
        for s in C.parse_swaps(tx, set(self.roles)):
            self.on_swap(s, t_det)
        if sig and sig not in self.state["seen"]:
            self.state["seen"].append(sig)

    def on_swap(self, s, t_det):
        lag = t_det - s["ts"] if s["ts"] is not None else None
        missed = lag is None or lag > C.MISSED_AFTER_S
        eid = "%s:%s" % (s["sig"], s["wallet"])
        roles = [r for r in self.roles.get(s["wallet"], []) if s["ts"] is not None and s["ts"] >= r["start"]]
        if not roles:
            return
        if lag is not None and any(r["arm"] == "C1" for r in roles):
            self.c1_lags.append((t_det, lag))
        self.events.add(dict(s, id=eid, t_det=t_det, lag=lag, missed=missed, roles=[r["arm"] for r in roles],
                             tags=[r["tag"] for r in roles], clusters=[r["cluster"] for r in roles]))
        if missed:
            self.count("missed")
            return
        for r in roles:                                 # no push here: C1's phone alerts come from the fast path only (19.6)
            if s["side"] == "buy":
                self.plan_buy(s, r, t_det)
            else:
                self.plan_sell(s, r, t_det)

    def _open(self, arm):
        return [p for p in self.state["positions"].values() if p["arm"] == arm and not p.get("closed")]

    def _pending_buys(self, arm):
        return [l for l in self.state["pending"] if l["arm"] == arm and l["leg"] == "buy"]

    def plan_buy(self, s, r, t_det):
        arm, mint = r["arm"], s["mint"]
        lid = "%s:%s:%s:buy" % (s["sig"], s["wallet"], arm)
        if lid in self.fills or any(l["id"] == lid for l in self.state["pending"]):
            return
        held = {p["mint"] for p in self._open(arm)} | {l["mint"] for l in self._pending_buys(arm)}
        if mint in held:
            return self.skip(lid, arm, mint, "one_per_coin")
        if len(self._open(arm)) + len(self._pending_buys(arm)) >= C.MAX_OPEN:
            return self.skip(lid, arm, mint, "max_open")
        why = self.mint_check(mint)
        if why is None:
            return self.skip(lid, arm, mint, "cant_sell_unknown")
        if why:
            return self.skip(lid, arm, mint, "cant_sell", reasons=why)
        self.state["pending"].append({"id": lid, "leg": "buy", "arm": arm, "mint": mint, "wallet": s["wallet"],
                                      "tag": r["tag"], "t_det": t_det, "due": t_det + C.DELAY_S,
                                      "deadline": t_det + C.FILL_WINDOW_S, "lag": t_det - s["ts"],
                                      "own_sol": s["sol"], "own_tokens": s["tokens"], "wallet_ts": s["ts"]})

    def plan_sell(self, s, r, t_det):
        arm, mint = r["arm"], s["mint"]
        pos = next((p for p in self._open(arm) if p["mint"] == mint and p["wallet"] == s["wallet"]), None)
        if pos is None:
            return
        f = C.mirror_fraction(s["tokens"], s["pre_tokens"])
        lid = "%s:%s:%s:sell" % (s["sig"], s["wallet"], arm)
        if lid in self.fills or any(l["id"] == lid for l in self.state["pending"]):
            return
        own = pos["own"]
        if own["left"] > 0:                       # the wallet's own lot sells the same fraction at its own price
            q = own["left"] * f
            own["received"] += q * (s["sol"] / s["tokens"])
            own["left"] -= q
        self.state["pending"].append({"id": lid, "leg": "sell", "arm": arm, "mint": mint, "wallet": s["wallet"],
                                      "pid": pos["pid"], "fraction": f, "t_det": t_det, "due": t_det + C.DELAY_S,
                                      "deadline": t_det + C.FILL_WINDOW_S, "why": "mirror"})

    def mint_check(self, mint):
        """Cached can't-sell reasons ([] = clear, None = unknown)."""
        c = self.state["mint_checks"].get(mint)
        if c is None or (c.get("why") is None and self.clock() - c.get("t", 0) > 600):
            why = self.check(mint)
            c = {"why": why, "t": self.clock()}
            self.state["mint_checks"][mint] = c
        return c["why"]

    # -- fills
    def tick(self):
        now = self.clock()
        due = [l for l in self.state["pending"] if l["due"] <= now]
        if due:
            replay = [l for l in due if l["id"] in self._fill_rows]
            for l in replay:
                self._apply(l, self._fill_rows[l["id"]])
            need = [l for l in due if l not in replay]
            ask = bool(need) and (self.last_ask is None or now - self.last_ask >= ASK_EVERY_S)
            if ask:
                self.last_ask = now
            px = self.prices([l["mint"] for l in need]) if ask else {}
            for l in need:
                q = px.get(l["mint"])
                if q and q.get("px") and q["t"] >= l["due"]:
                    self.fill(l, q)
                elif now > l["deadline"]:
                    self.state["pending"].remove(l)
                    self.skip(l["id"], l["arm"], l["mint"], "no_price_in_window")
        if now - self.last_pos_check >= POSITION_EVERY:
            self.last_pos_check = now
            self.check_positions(now)

    def fill(self, l, q):
        if l["leg"] == "buy":
            fp = C.buy_fill(q["px"], q.get("liq"))
            if fp is None:
                self.state["pending"].remove(l)
                return self.skip(l["id"], l["arm"], l["mint"], "no_liquidity")
            row = {"id": l["id"], "leg": "buy", "arm": l["arm"], "mint": l["mint"], "t": q["t"], "px": q["px"],
                   "liq": q.get("liq"), "fill": fp, "native": q.get("native"), "symbol": q.get("symbol"),
                   "pool": q.get("pool"), "t_det": l["t_det"], "lag": l["lag"], "delay": q["t"] - l["t_det"]}
        else:
            pos = self.state["positions"].get(l["pid"])
            if not pos or pos.get("closed"):
                self.state["pending"].remove(l)
                return
            tokens = pos["left"] * l["fraction"]
            fp = C.sell_fill(q["px"], q.get("liq"), tokens * q["px"])
            row = {"id": l["id"], "leg": "sell", "arm": l["arm"], "mint": l["mint"], "pid": l["pid"], "t": q["t"],
                   "px": q["px"], "liq": q.get("liq"), "fill": fp, "tokens": tokens, "native": q.get("native"),
                   "fraction": l["fraction"], "why": l.get("why"), "t_det": l["t_det"], "delay": q["t"] - l["t_det"]}
        self.fills.add(row)
        self._fill_rows[row["id"]] = row
        self._apply(l, row)

    def _apply(self, l, row):
        if l in self.state["pending"]:
            self.state["pending"].remove(l)
        if row["leg"] == "buy":
            pid = row["id"]
            if pid in self.state["positions"]:
                return
            tokens = C.SIZE_USD / row["fill"]
            self.state["positions"][pid] = {
                "pid": pid, "arm": row["arm"], "mint": row["mint"], "wallet": l["wallet"], "tag": l.get("tag"),
                "symbol": row.get("symbol"), "pool": row.get("pool"), "t": row["t"], "wallet_ts": l.get("wallet_ts"),
                "fill": row["fill"], "tokens": tokens, "left": tokens, "proceeds": 0.0, "lag": l.get("lag"),
                "own": {"paid": l["own_sol"], "lot": l["own_tokens"], "left": l["own_tokens"], "received": 0.0}}
            self.count("buys")
            return
        pos = self.state["positions"].get(row["pid"])
        if not pos or pos.get("closed") or row["id"] in pos.setdefault("legs", []):
            return
        pos["legs"].append(row["id"])
        pos["proceeds"] += row["tokens"] * row["fill"]
        pos["left"] -= row["tokens"]
        if pos["left"] <= pos["tokens"] * 1e-9:
            self.close(pos, row["why"] or "mirror", row["t"], row.get("native"))

    def check_positions(self, now):
        opn = [p for p in self.state["positions"].values() if not p.get("closed")]
        if not opn:
            return
        px = self.prices([p["mint"] for p in opn])
        for p in opn:
            q = px.get(p["mint"])
            if q is None:
                continue
            if q.get("liq") is not None and q["liq"] < C.DEAD_LIQ:
                self.close(p, "dead_pool", q["t"], q.get("native"), dead=True)
            elif q["t"] - p["t"] >= C.TIME_EXIT_S and q.get("px"):
                lid = "%s:time" % p["pid"]
                l = {"id": lid, "leg": "sell", "arm": p["arm"], "mint": p["mint"], "wallet": p["wallet"], "pid": p["pid"],
                     "fraction": 1.0, "t_det": q["t"], "due": q["t"], "deadline": q["t"], "why": "time"}
                if lid in self._fill_rows:
                    self._apply(l, self._fill_rows[lid])
                else:
                    self.fill(l, q)

    def close(self, p, why, t, native, dead=False):
        """Net per copied buy, the wallet's own result on the same lot, and the copy gap."""
        if dead:
            p["left"] = 0.0
        p["closed"] = True
        net = copy_net(p["proceeds"])
        own = own_result(p["own"], native)
        row = {"id": p["pid"], "arm": p["arm"], "tag": p["tag"], "wallet": p["wallet"], "mint": p["mint"],
               "symbol": p.get("symbol"), "entry_t": p["t"], "exit_t": t, "why": why, "net_pct": net,
               "own_pct": own, "gap_pct": None if own is None else round(own - net, 4), "lag": p.get("lag")}
        self.closes.add(row)
        self.count("closes")
        return row


def copy_net(proceeds, size=C.SIZE_USD):
    """Net % of one copied buy: dollars back over all its sells / $20 - 1."""
    return round((proceeds / size - 1) * 100, 4)


def own_result(own, native_at_exit):
    """The copied wallet's own % on the copied lot: SOL received for the fractions it sold, plus what is left valued at our
    exit sample's SOL price, over the SOL it paid. None if unknown."""
    if not own or not own.get("paid"):
        return None
    left_val = own["left"] * native_at_exit if own.get("left") and native_at_exit else 0.0
    if own.get("left") and native_at_exit is None:
        return None
    return round(((own["received"] + left_val) / own["paid"] - 1) * 100, 4)


# ---- can't-sell check (live) ------------------------------------------------------------------------------------------------

def make_check(helius, http=C.http_json):
    pace = C.Pacer(1, 1.1)

    def check(mint):
        try:
            acct = (helius.rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}]) or {}).get("value")
        except Exception:
            return None
        a = C.mint_blocks(acct)
        if a is None:
            return None
        pace.wait()
        try:
            b = C.rugcheck_blocks(http(RUGCHECK_SUM % mint))
        except RuntimeError:
            return None
        if b is None:
            return None
        return a + b
    return check


# ---- the live loop ----------------------------------------------------------------------------------------------------------

class Stream(threading.Thread):
    """logsSubscribe (mentions) for every followed wallet on one Helius WebSocket; pushes (signature, wallet) to a queue.
    Reconnects with backoff and asks the main loop to back-fill after each reconnect."""

    def __init__(self, wss, wallets, q, log):
        super().__init__(daemon=True)
        self.wss, self.wallets, self.q, self.log = wss, sorted(wallets), q, log
        self.stop = threading.Event()

    def run(self):
        back = 1
        while not self.stop.is_set():
            ws = None
            try:
                ws = C.WebSocket(self.wss, timeout=PING_EVERY + 15)
                subs, pend = {}, {}
                for i, w in enumerate(self.wallets, 1):
                    pend[i] = w
                    ws.send(json.dumps({"jsonrpc": "2.0", "id": i, "method": "logsSubscribe",
                                        "params": [{"mentions": [w]}, {"commitment": "confirmed"}]}))
                self.q.put(("backfill", None))
                back, last_ping = 1, time.time()
                while not self.stop.is_set():
                    if time.time() - last_ping >= PING_EVERY:
                        ws.ping()
                        last_ping = time.time()
                    try:
                        msg = json.loads(ws.recv())
                    except TimeoutError:
                        continue
                    if "id" in msg and msg.get("id") in pend:
                        if "result" in msg:
                            subs[msg["result"]] = pend.pop(msg["id"])
                        else:
                            self.log("subscribe failed for %s: %s" % (pend.pop(msg["id"])[:6], C.mask(msg.get("error"))))
                        continue
                    p = msg.get("params") or {}
                    v = ((p.get("result") or {}).get("value") or {})
                    w = subs.get(p.get("subscription"))
                    if w and v.get("signature") and v.get("err") is None:
                        self.q.put(("sig", (v["signature"], w, v.get("logs"))))
            except Exception as e:
                self.log("stream: %s; reconnect in %d s" % (C.mask(e), back))
            finally:
                if ws:
                    ws.close()
            self.stop.wait(back)
            back = min(back * 2, 60)


def catchup_order(sigs, now):
    """The catch-up order (19.7, infrastructure): every wallet's unseen signatures together, those still inside the
    MISSED_AFTER_S window first, then the rest; each group oldest first, so a wallet's buy is still read before its sell.
    Both arms are mixed by time, so neither waits behind the other."""
    fresh = [s for s in sigs if s.get("blockTime") is not None and now - s["blockTime"] <= C.MISSED_AFTER_S]
    old = [s for s in sigs if s not in fresh]
    key = lambda s: (s.get("blockTime") or 0, s["signature"])
    return sorted(fresh, key=key) + sorted(old, key=key)


def backfill(h, eng, wallets, log, clock=time.time):
    """Signatures since the last processed one per wallet, read for every wallet first and then processed in
    catchup_order(). A wallet seen for the first time starts from now (19.1 item 8). The fill rules do not change: a swap
    first seen more than MISSED_AFTER_S after its block is missed, and a copy fills at the first sample DELAY_S after it
    is seen."""
    todo = []
    for w in sorted(wallets):
        last = eng.state["last_sig"].get(w)
        try:
            sigs = h.rpc("getSignaturesForAddress", [w, dict({"limit": 100, "commitment": "confirmed"},
                                                             **({"until": last} if last else {}))]) or []
        except Exception as e:
            log("backfill %s: %s" % (w[:6], C.mask(e)))
            continue
        if sigs:
            eng.state["last_sig"][w] = sigs[0]["signature"]
        if not last:
            continue
        todo += [s for s in sigs if s.get("err") is None and s["signature"] not in eng.state["seen"]]
    seen = set()
    for s in catchup_order(todo, clock()):
        if s["signature"] in seen:                    # a swap between two followed wallets is listed twice
            continue
        seen.add(s["signature"])
        process(h, eng, s["signature"], log)


CALLS = None                   # the call book (fastpath.FastPath) when run with --fast-alerts; display and alerts only


TOKEN_PROGRAMS = ("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")


def one_pass(h, eng, roles, item, log):
    """One main-loop pass: the queued item (a back-fill or a notification), then due fills and position checks. The
    state save is paced separately (Every(SAVE_EVERY_S, eng.save))."""
    if item:
        kind, v = item
        if kind == "backfill":
            backfill(h, eng, roles, log)
        elif kind == "sig":
            sig, w, logs = v
            on_sig(h, eng, sig, logs, log)
            eng.state["last_sig"][w] = sig
    eng.tick()


def no_token_program(logs):
    """True only when a notification's logs are complete and show no SPL Token (or Token-2022) program: then no token
    balance moved, so the transaction holds no swap and getTransaction is skipped. Missing or truncated logs: read it."""
    if not logs or any("Log truncated" in l for l in logs):
        return False
    return not any(p in l for l in logs for p in TOKEN_PROGRAMS)


def skip_read(eng, sig):
    """What process() leaves behind for a transaction with no swap, without the Helius read: its signature in `seen`."""
    if sig not in eng.state["seen"]:
        eng.state["seen"].append(sig)


def on_sig(h, eng, sig, logs, log):
    """One stream notification: skipped with no Helius read when its logs show no token program, else process()."""
    if no_token_program(logs):
        skip_read(eng, sig)
    else:
        process(h, eng, sig, log)


def process(h, eng, sig, log):
    if sig in eng.state["seen"]:
        return
    try:
        tx = h.rpc("getTransaction", [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": C.TX_VERSION,
                                            "commitment": "confirmed"}])
    except Exception as e:
        log("getTransaction %s: %s" % (sig[:8], C.mask(e)))
        return
    if tx:
        t = time.time()
        eng.on_tx(tx, t)
        if CALLS is not None:                          # after the paper engine, from the same transaction: no extra call
            try:
                CALLS.from_follower(tx, t)
            except Exception as e:
                log("follower calls: %s" % C.mask(e))


def take_lock(home):
    import msvcrt
    p = Path(home) / "follow.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a+")
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        raise SystemExit("another follow.py holds %s" % p)
    C.atomic_write(Path(home) / "follow.pid", str(os.getpid()))
    return f


def refuse_live_folder():
    live = (Path.home() / "trading-desk").resolve()
    if C.HERE == live or live in C.HERE.parents:
        raise SystemExit("follow.py never runs from the live desk folder")


def cached_sol_usd(refresh=False):
    """SOL/USD for the fast path: the value already in memory; refresh=True (worker thread, off the alert path) renews it."""
    if refresh:
        sol_price()
    return _SOL["v"]


def make_busy(*clients, clock=time.time):
    """True while any of these Helius clients had a 429 within fastpath.BUSY_S."""
    from research.copy import fastpath as F
    return lambda: any(clock() - t < F.BUSY_S for c in clients for t in list(c.r429))


def make_cant_sell(eng, own_check, busy):
    """cant_sell(mint) for a STRONG candidate only: the paper engine's cached answer, read and never written; else the
    fast path's own check (its Helius pacer), never while busy(). [] clear, None unknown."""
    def cant_sell(mint):
        c = eng.state["mint_checks"].get(mint)
        if c and c.get("why") is not None:
            return list(c["why"])
        return None if busy() else own_check(mint)
    return cant_sell


def start_fast(home, h, roles, eng, log, stream=True):
    """The call book: calls.jsonl, the 15-minute digest and follower-seen calls. stream=True also opens the fast path's
    own "processed" subscription with its own Helius pacer; stream=False (fast path paused) makes no Helius call."""
    from research.copy import fastpath as F
    from research.copy import creators as CR

    def post(title, message):
        a = eng.alerter
        if a is None:
            return "no_alerter"
        a.refresh()
        if not a.topic:
            return "no_topic"
        try:
            a.post(a.server, {"topic": a.topic, "title": title, "message": message, "tags": ["zap"]})
            return "sent"
        except Exception as e:
            return "error: %s" % C.mask(e)
    if stream:
        fh = C.Helius(C.load_key(), rps=1)             # its own pacer: at most 6 + 1 RPC calls/s
        rugs = CR.call_marks(CR.Creators(fh), CR.LEDGER)   # the desk's rug ledger, read only (display and study field)
        busy = make_busy(h, fh)
        rpc, symbol = fh.rpc, F.symbol_lookup(fh.url, {}, pace=fh.pace.wait)
    else:
        fh = None
        rugs = CR.call_marks(CR.Creators(None), CR.LEDGER)  # cache only: no Helius
        busy = lambda: True                            # never a fast-path Helius call

        def rpc(method, params):
            raise RuntimeError("no fast-path Helius while the stream is off")
        symbol = lambda m: None
    tg = F.Telegram.load(log)                          # None unless C:\Trading\secrets\telegram.json exists
    cant_sell = make_cant_sell(eng, make_check(fh) if fh else (lambda m: None), busy)
    fast = F.FastPath(home, roles, rpc, post, dex_prices, cached_sol_usd, symbol,
                      lambda sig: sig in eng.state["seen"], log, rugs=rugs, busy=busy, tg=tg, cant_sell=cant_sell)
    stop = threading.Event()
    threading.Thread(target=fast.worker, args=(stop,), daemon=True).start()
    if tg:
        threading.Thread(target=tg.worker, args=(stop,), daemon=True).start()
        log("telegram: first buys of %g SOL+, their sells and [COPY NOW], at most 1 message a second" % F.TG_MIN_SOL)
    st = None
    if stream:
        st = F.FastStream(fh.wss, fast, log)
        st.start()
        log("fast path: %d wallets at processed" % len(fast.who))
    else:
        log("calls: from the paper follower only (fast path off); digests on")
    return fast, st, stop, fh


RECENT_429_S = 600
CALL_LOG_S = 3600              # after each start, every Helius call is logged for this long (helius-calls.jsonl)


def tx_type(tx):
    """What a getTransaction answer was, for the call log: not_found, failed, swap, token_change (token balances moved but
    no swap was parsed) or no_token_change."""
    if not tx:
        return "not_found"
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return "failed"
    try:
        if C.parse_swaps(tx):
            return "swap"
    except Exception:
        pass
    key = lambda b: (b.get("accountIndex"), b.get("mint"), (b.get("uiTokenAmount") or {}).get("amount"))
    pre = sorted(map(key, meta.get("preTokenBalances") or []), key=str)
    post = sorted(map(key, meta.get("postTokenBalances") or []), key=str)
    return "token_change" if pre != post else "no_token_change"


def call_logger(path, who, until, clock=time.time):
    """on_call hook for C.Helius: one line per call until `until` (method, status, and for getTransaction the type).
    A log only: it never changes a call, a detection or a fill."""
    lock = threading.Lock()

    def on_call(method, params, result, status):
        now = clock()
        if now > until and status == "ok":             # 429s and errors are always logged: research stops on them
            return
        row = {"t": round(now, 3), "who": who, "method": method, "status": status}
        if method == "getTransaction" and status == "ok":
            row["type"] = tx_type(result)
        line = json.dumps(row) + "\n"
        with lock, open(path, "a", encoding="utf-8") as f:
            f.write(line)
    return on_call


def recent_429(*hs, now=None):
    """Times (UTC epoch) of this process's Helius rate-limit answers in the last RECENT_429_S seconds, for state.json. The
    desk's creator lookups (desk/memerug.py) read them and stand aside while any is there. Display only."""
    now = time.time() if now is None else now
    return sorted(round(t, 1) for h in hs if h is not None for t in list(getattr(h, "r429", ())) if now - t < RECENT_429_S)


def run(home=C.HOME, fast_alerts=False):
    refuse_live_folder()
    lock = take_lock(home)
    logf = Path(home) / "follow.log"

    def log(msg):
        with open(logf, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), C.mask(msg)))
    roles, frozen = load_roles(load_config())
    if not roles:
        raise SystemExit("no frozen list to follow")
    key = C.load_key()
    h = C.Helius(key)
    h.pace = C.AdaptivePacer()                        # 5/s, halves on a 429, +1/s per clean minute, at most 6
    calls_log = Path(home) / "helius-calls.jsonl"
    h.on_call = call_logger(calls_log, "follower", time.time() + CALL_LOG_S)
    eng = Engine(home, roles, dex_prices, make_check(h), alerter=Alerter)
    for k, fz in frozen.items():
        old = eng.state.setdefault("frozen", {}).get(k)
        if old and old["sha256"] != fz["sha256"]:
            raise SystemExit("%s list hash changed since the first start: a new list is a new study" % k)
        eng.state["frozen"][k] = fz
    log("start: %d wallets, lists %s" % (len(roles), {k: v["sha256"][:12] for k, v in frozen.items()}))
    q = queue.Queue()
    st = Stream(h.wss, roles, q, log)
    st.start()
    fast, guard, guard_at = None, None, 0.0
    if fast_alerts:
        from research.copy import fastpath as FPm
        held = FPm.paused_since(home)
        if held:
            log("fast path stays off: paused %s (%s); delete %s to re-arm" % (held.get("at"), held.get("why"), FPm.PAUSED))
            fast = start_fast(home, h, roles, eng, log, stream=False)
        else:
            fast = start_fast(home, h, roles, eng, log)
            fast[3].on_call = call_logger(calls_log, "fast", time.time() + CALL_LOG_S)
            guard = FPm.Guard(Path(home) / "events.jsonl", time.time() + FPm.GUARD_GRACE_S)   # judge after the catch-up
        global CALLS
        CALLS = fast[0]
    try:
        saver = Every(SAVE_EVERY_S, eng.save)
        while True:
            try:
                item = q.get(timeout=1.0)
            except queue.Empty:
                item = None
            one_pass(h, eng, roles, item, log)
            eng.state["credits"] = h.credits
            eng.state["helius_429"] = recent_429(h, fast[3] if fast else None)
            if guard and time.time() - guard_at >= 60:      # the paper follower first: a breach turns the fast path off
                guard_at = time.time()
                guard.feed()
                why = guard.check(list(h.r429) + list(fast[3].r429))
                if why:
                    fast[0].pause(why)                  # the stream stops; follower calls and digests go on
                    fast[1].stop.set()
                    guard = None
            saver()
    finally:
        try:
            eng.save()
        except Exception as e:
            log("save on exit: %s" % C.mask(e))
        st.stop.set()
        if fast:
            if fast[1]:
                fast[1].stop.set()
            fast[2].set()
        lock.close()


def status(home=C.HOME):
    p = Path(home) / "state.json"
    s = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    opn = [x for x in (s.get("positions") or {}).values() if not x.get("closed")]
    print(json.dumps({"heartbeat": s.get("heartbeat"), "counts": s.get("counts"), "open": len(opn),
                      "pending": len(s.get("pending") or []), "credits": s.get("credits")}, indent=1))


def calls(home=C.HOME):
    from research.copy import fastpath as F
    rows = F.read_rows(Path(home) / F.CALLS)
    print(json.dumps({"calls": len(rows), "all": F.latency(rows), "last_50": F.latency(rows, 50)}, indent=1))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["run", "status", "calls"])
    ap.add_argument("--fast-alerts", action="store_true")
    a = ap.parse_args(argv)
    if a.what == "run":
        run(fast_alerts=a.fast_alerts)
    elif a.what == "calls":
        calls()
    else:
        status()


if __name__ == "__main__":
    main()
