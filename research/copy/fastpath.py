"""C1 fast alert path: phone pushes at commitment "processed", separate from the paper copies (docs/MEME.md section 19).

Alert-only. Nothing here reads or writes the paper engine's state, fills, skips or closes, and the engine never reads
anything from here: the paper copies stay on follow.py's "confirmed" pipeline exactly as section 19.B says. Started by
`follow.py run --fast-alerts`.

Flow, per followed C1 wallet (the alert arms of 19.B; never the random controls):
  1. A second Helius WebSocket, `logsSubscribe` (mentions) at commitment "processed". t_seen = local time the notification
     arrived. A notification whose `err` is set is ignored.
  2. The swap is parsed with no RPC when the logs carry a pump.fun TradeEvent ("Program data:") whose user is the wallet:
     side, mint, SOL and tokens, and the chain's own timestamp (t_chain). Any other venue: getTransaction (the RPC serves
     "confirmed" at the earliest), polled for up to FAST_TX_WAIT_S, parsed with common.parse_swaps; t_chain = blockTime.
  3. The ntfy push goes out at once, before any price lookup: "[COPY] C1-07 BUY <SYMBOL> at $<the wallet's own price> ·
     <SOL size>", with DexScreener, Solscan and RugCheck links. A SELL adds "since buy: +x%" against the wallet's own price
     on the matching BUY call. The USD figure uses the last SOL/USD price already in memory (refreshed in the background,
     never fetched on the alert path); the symbol comes from memory or Helius getAsset (metadata, 1 s timeout, not a price).
     t_push = local time the push returned.
  4. Then the DexScreener price at t_push is read, and one line is appended to calls.jsonl.
  5. A call whose transaction the confirmed pipeline has not seen DROP_CHECK_S after the push is checked with
     getSignatureStatuses. Never landed or failed: a "[COPY] C1-07 BUY <SYMBOL> was dropped" push, logged in call-drops.jsonl.

calls.jsonl is append-only and atomic: each append writes the old bytes unchanged plus one line to a temp file, fsyncs it
and swaps it in with os.replace (retried while a reader holds the file), so a reader never sees half a line. One line per
BUY or SELL call; a SELL names its BUY's id. It is separate from the paper logs. At most ALERT_CAP pushes an hour (19.B).
"""
import base64
import json
import os
import queue
import statistics
import struct
import threading
import time
from pathlib import Path

from research.copy import common as C

PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
TRADE_DISC = bytes([189, 219, 127, 211, 78, 230, 97, 238])     # pump.fun TradeEvent (idl/pump.json)
TRADE_MIN = 129                                                  # through the virtual / real reserves
TOKEN_DECIMALS = 6                                               # every pump.fun mint
FAST_TX_WAIT_S = 6.0           # a non-pump.fun swap: at most 3 getTransaction tries, 2 s apart (was 40 in 10 s)
FAST_TX_EVERY = 2.0
GUARD_WINDOW_S = 3600.0        # the guard looks at the last hour of C1 detections (or since the fast path started)
GUARD_P90_S = 10.0             # C1 detection lag p90 above this pauses the fast path
GUARD_MIN_EVENTS = 20          # fewer C1 detections than this: no lag verdict yet
MISS_429_S = 600.0             # a missed C1 swap detected within this long after a Helius 429 counts as a 429 miss
PAUSED = "fast-paused.json"    # present = the fast path stays off, across restarts, until a person deletes it
BUSY_S = 60.0                  # the paper follower had a Helius 429 this recently: the fast path makes no Helius call
NTFY_BACKOFF_S = 900.0         # after an ntfy 429, no push for 15 minutes
DROP_CHECK_S = 90.0
SOL_EVERY = 60.0
SYMBOL_TIMEOUT = 1.0
PING_EVERY = 30.0
CALLS = "calls.jsonl"
DROPS = "call-drops.jsonl"
ALERT_ARMS = ("C1",)
_lock = threading.Lock()


# ---- parsing ---------------------------------------------------------------------------------------------------------------

def _b58(b):
    n, s = int.from_bytes(b, "big"), ""
    while n:
        n, r = divmod(n, 58)
        s = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"[r] + s
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + s


def decode_trade(raw):
    """{mint, sol (SOL), tokens (UI), side, user, ts} from a TradeEvent payload, or None."""
    if len(raw) < TRADE_MIN or raw[:8] != TRADE_DISC:
        return None
    sol, tok = struct.unpack("<QQ", raw[40:56])
    ts = struct.unpack("<q", raw[89:97])[0]
    if not sol or not tok:
        return None
    return {"mint": _b58(raw[8:40]), "sol": sol / C.LAMPORTS, "tokens": tok / 10 ** TOKEN_DECIMALS,
            "side": "buy" if raw[56] == 1 else "sell", "user": _b58(raw[57:89]), "ts": ts}


def swaps_from_logs(logs, wallet):
    """The wallet's pump.fun trades in one transaction's logs (no RPC)."""
    out = []
    for ln in logs or []:
        if not isinstance(ln, str) or not ln.startswith("Program data: "):
            continue
        try:
            raw = base64.b64decode(ln[14:], validate=False)
        except (ValueError, TypeError):
            continue
        t = decode_trade(raw)
        if t and t["user"] == wallet:
            out.append(t)
    return out


# ---- the ledger ------------------------------------------------------------------------------------------------------------

def append_atomic(path, row):
    """Append one JSON line: old bytes unchanged + the line, temp file, fsync, os.replace (retried while a reader holds
    the file on Windows). False if the id is already in the file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with _lock:
        try:
            old = p.read_bytes()
        except FileNotFoundError:
            old = b""
        for ln in old.splitlines():
            try:
                if json.loads(ln).get("id") == row["id"]:
                    return False
            except (ValueError, AttributeError):
                continue
        if old and not old.endswith(b"\n"):
            old = old[:old.rfind(b"\n") + 1]           # a torn tail can only come from outside this function: drop it
        data = old + C.mask(json.dumps(row, sort_keys=True, separators=(",", ":"))).encode("utf-8") + b"\n"
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for i in range(10):
            try:
                os.replace(tmp, p)
                return True
            except PermissionError:
                time.sleep(0.05 * (2 ** i) if i < 4 else 0.5)
        os.replace(tmp, p)
        return True


def read_rows(path):
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for ln in p.read_bytes().splitlines():
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def latency(rows, last=None):
    """{n, median_s, p90_s} of t_push - t_chain over the calls (the last `last` of them, if given)."""
    xs = [r["t_push"] - r["t_chain"] for r in rows if r.get("t_push") is not None and r.get("t_chain") is not None]
    if last:
        xs = xs[-last:]
    if not xs:
        return {"n": 0, "median_s": None, "p90_s": None}
    s = sorted(xs)
    return {"n": len(s), "median_s": round(statistics.median(s), 3), "p90_s": round(s[min(len(s) - 1, int(0.9 * len(s)))], 3)}


# ---- push text -------------------------------------------------------------------------------------------------------------

def _num(x):
    if x is None:
        return "?"
    if x >= 1:
        return "%.4f" % x
    s = "%.20f" % x
    i = len(s) - len(s.split(".")[1].lstrip("0"))
    return ("%%.%df" % min(20, max(4, i - 1 + 3))) % x


def _counts(rug):
    from research.copy import creators as CR
    return CR.counts(rug)


def push_text(tag, side, symbol, mint, own_sol_px, sol_usd, sol, since_buy=None, rug=None):
    """(title, message) of a call. Everything in it comes from the wallet's own swap, the tag and memory. rug: the rug
    memory's mark for the mint's creator (research/copy/creators.py), from local files only; display, never scoring."""
    px = ("$" + _num(own_sol_px * sol_usd)) if sol_usd else (_num(own_sol_px) + " SOL")
    title = "[COPY] %s %s %s at %s · %.2f SOL" % (tag, side.upper(), symbol, px, sol)
    if since_buy is not None:
        title += " · since buy: %+.1f%%" % since_buy
    links = ["https://dexscreener.com/solana/%s" % mint, "https://solscan.io/token/%s" % mint,
             "https://rugcheck.xyz/tokens/%s" % mint]
    from research.copy import creators as CR
    warn = "".join(x + "\n" for x in CR.alert_lines(rug))
    return title, "%s\n%s%s\n%s" % (title, warn, "\n".join(links), C.ALERT_DISCLAIMER)


# ---- the guard: the paper follower's health decides whether the fast path may run -----------------------------------------

def paused_since(home):
    """The pause record ({ts, why}) when the fast path is paused, else None."""
    try:
        v = json.loads((Path(home) / PAUSED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else {"why": "unreadable pause file"}


class Guard:
    """Reads the paper follower's events.jsonl as it grows and answers whether the fast path must pause: C1's detection
    lag p90 over the last hour (only since the fast path started) above GUARD_P90_S, with at least GUARD_MIN_EVENTS
    detections, or any C1 swap marked missed within MISS_429_S after a Helius 429."""

    def __init__(self, events_path, since, clock=time.time):
        self.path, self.since, self.clock = Path(events_path), since, clock
        self.offset, self.rows = 0, []
        try:
            self.offset = self.path.stat().st_size         # only detections from now on
        except OSError:
            pass

    def feed(self):
        try:
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                data = f.read()
        except OSError:
            return
        end = data.rfind(b"\n") + 1                       # a half-written last line waits for the next read
        self.offset += end
        for ln in data[:end].splitlines():
            try:
                r = json.loads(ln.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if isinstance(r, dict) and "C1" in (r.get("roles") or []) and isinstance(r.get("t_det"), (int, float)):
                self.rows.append((r["t_det"], r.get("lag"), bool(r.get("missed"))))

    def check(self, r429, now=None):
        now = self.clock() if now is None else now
        lo = max(self.since, now - GUARD_WINDOW_S)
        self.rows = [x for x in self.rows if x[0] >= lo]
        lags = sorted(x[1] for x in self.rows if isinstance(x[1], (int, float)))
        if len(lags) >= GUARD_MIN_EVENTS:
            p90 = lags[min(len(lags) - 1, int(len(lags) * 0.9))]
            if p90 > GUARD_P90_S:
                return "C1 detection lag p90 %.1f s over %d detections (limit %.0f s)" % (p90, len(lags), GUARD_P90_S)
        hits = [x for x in self.rows if x[2] and any(0 <= x[0] - t <= MISS_429_S for t in r429)]
        if hits:
            return "%d C1 swap%s missed after a Helius 429" % (len(hits), "" if len(hits) == 1 else "s")
        return None


# ---- the fast path ---------------------------------------------------------------------------------------------------------

class FastPath:
    """Owns its own WebSocket thread and one worker thread. Every outside call is injected so tests drive it offline:
    rpc(method, params), post(title, message) -> status, prices(mints) (follow.dex_prices), sol_usd() (cached SOL/USD),
    symbol(mint), landed(sig) -> True once the confirmed pipeline has parsed it, clock()."""

    def __init__(self, home, roles, rpc, post, prices, sol_usd, symbol, landed, log, clock=time.time, rugs=None,
                 busy=None):
        self.home = Path(home)
        self.calls_path, self.drops_path = self.home / CALLS, self.home / DROPS
        self.rpc, self.post, self.prices, self.sol_usd, self.symbol = rpc, post, prices, sol_usd, symbol
        self.landed, self.log, self.clock = landed, log, clock
        self.rugs = rugs                                # rugs(mint, cache_only) -> mark or None (creators.call_marks)
        self.busy = busy or (lambda: False)             # True while the paper follower's Helius is rate-limited
        self.push_off_until = -1e18                     # ntfy back-off
        self.paused = None                              # set by pause(): no more calls
        self.who = {}                                   # wallet -> [role] of the alert arms
        for w, rs in roles.items():
            rs = [r for r in rs if r["arm"] in ALERT_ARMS]
            if rs:
                self.who[w] = rs
        rows = read_rows(self.calls_path)
        self.ids = {r["id"] for r in rows}
        self.open_buy = {}                              # (tag, mint) -> the latest BUY call row
        for r in rows:
            if r["side"] == "buy":
                self.open_buy[(r["tag"], r["mint"])] = r
        self.sent = [r["t_push"] for r in rows if r.get("push") == "sent"]
        self.dropped = {r["call"] for r in read_rows(self.drops_path)}
        self.first_buys = {(r["tag"], r["mint"]) for r in rows if r["side"] == "buy"}   # push filter (see call())
        self.pending = {}                               # sig -> [call row] awaiting the confirmed pipeline
        self.q = queue.Queue()

    # -- one notification
    def on_notification(self, wallet, value, t_seen):
        """value = logsNotification result.value {signature, err, logs}. Returns the call rows written."""
        if wallet not in self.who or value.get("err") is not None or not value.get("signature"):
            return []
        sig = value["signature"]
        swaps = [dict(t, src="logs") for t in swaps_from_logs(value.get("logs"), wallet)]
        if not swaps:
            if self.busy():                             # the paper follower comes first: no call for this swap
                self.log("fast: skipped %s (Helius busy)" % sig[:8])
                return []
            swaps = self._from_tx(sig, wallet)
        out = []
        for s in swaps:
            for role in self.who[wallet]:
                row = self.call(role, wallet, sig, s, t_seen)
                if row:
                    out.append(row)
        return out

    def _from_tx(self, sig, wallet):
        end = self.clock() + FAST_TX_WAIT_S
        while True:
            try:
                tx = self.rpc("getTransaction", [sig, {"encoding": "jsonParsed", "commitment": "confirmed",
                                                       "maxSupportedTransactionVersion": C.TX_VERSION}])
            except Exception as e:
                self.log("fast getTransaction %s: %s" % (sig[:8], C.mask(e)))
                tx = None
            if tx:
                return [{"mint": s["mint"], "sol": s["sol"], "tokens": s["tokens"], "side": s["side"], "ts": s["ts"],
                         "src": "tx"} for s in C.parse_swaps(tx, {wallet})]
            if self.clock() >= end:
                return []
            time.sleep(FAST_TX_EVERY)

    def call(self, role, wallet, sig, s, t_seen):
        cid = "%s:%s:%s:%s" % (sig, wallet, role["arm"], s["side"])
        if self.paused or cid in self.ids or not s["tokens"]:
            return None
        tag, mint = role["tag"], s["mint"]
        # Push filter: only a wallet's first buy of each coin, and the sells of that position, go to the phone. Every call
        # is still written to calls.jsonl, so the Terminal shows them all.
        if s["side"] == "buy":
            pushable = (tag, mint) not in self.first_buys
            self.first_buys.add((tag, mint))
        else:
            pushable = (tag, mint) in self.first_buys
        own = s["sol"] / s["tokens"]                    # SOL per token, the wallet's own swap
        buy = self.open_buy.get((tag, mint)) if s["side"] == "sell" else None
        since = round((own / buy["own_px_sol"] - 1) * 100, 2) if buy and buy.get("own_px_sol") else None
        sym = (self.symbol(mint) if not self.busy() else None) or mint[:6]
        sol_usd = self.sol_usd()
        rug = None
        if self.rugs:
            try:
                rug = self.rugs(mint, True)             # two local files, no network: the push is not held up
            except Exception as e:
                self.log("fast rugs %s: %s" % (mint[:6], C.mask(e)))
        title, msg = push_text(tag, s["side"], sym, mint, own, sol_usd, s["sol"], since, rug)
        now = self.clock()
        self.sent = [t for t in self.sent if now - t < 3600]
        if not pushable:
            status = "not_pushed"
        elif now < self.push_off_until:
            status = "ntfy_backoff"
        elif len(self.sent) >= C.ALERT_CAP:
            status = "capped"
        else:
            status = self.post(title, msg)
        t_push = self.clock()
        if status not in ("capped", "ntfy_backoff", "not_pushed"):
            self.sent.append(t_push)                    # every attempt counts toward the cap, sent or failed
        if "429" in str(status):
            self.push_off_until = t_push + NTFY_BACKOFF_S
        q = {}
        try:                                            # after the push: the price at t_push, for the ledger only
            q = (self.prices([mint]) or {}).get(mint) or {}
        except Exception as e:
            self.log("fast price %s: %s" % (mint[:6], C.mask(e)))
        if rug is None and self.rugs:
            try:                                        # after the push: the creator may need a lookup (study field only)
                rug = self.rugs(mint, False)
            except Exception as e:
                self.log("fast rugs %s: %s" % (mint[:6], C.mask(e)))
        row = {"id": cid, "tag": tag, "arm": role["arm"], "wallet": wallet, "sig": sig, "mint": mint,
               "symbol": q.get("symbol") or sym, "side": s["side"], "sol": round(s["sol"], 9), "tokens": s["tokens"],
               "own_px_sol": own, "own_px_usd": own * sol_usd if sol_usd else None, "sol_usd": sol_usd,
               "px_push": q.get("px"), "t_px": q.get("t"), "pool": q.get("pool"),
               "t_chain": s.get("ts"), "t_seen": t_seen, "t_push": t_push, "src": s["src"], "push": status,
               "title": title, "buy_id": buy["id"] if buy else None, "since_buy_pct": since,
               "creator_rugs": _counts(rug)}
        append_atomic(self.calls_path, row)
        self.ids.add(cid)
        if s["side"] == "buy":
            self.open_buy[(tag, mint)] = row
        self.pending.setdefault(sig, []).append(row)
        return row

    def pause(self, why, now=None):
        """Turn the fast path off and record why (fast-paused.json keeps it off across restarts). One push says so."""
        if self.paused:
            return None
        now = self.clock() if now is None else now
        self.paused = {"ts": now, "at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now)), "why": why}
        C.atomic_write(self.home / PAUSED, json.dumps(self.paused))
        title = "[DUET] fast path paused"
        status = self.post(title, "%s\n%s\nThe paper follower keeps running. Delete %s to re-arm.\n%s"
                           % (title, why, PAUSED, C.ALERT_DISCLAIMER))
        self.log("fast path paused: %s (push: %s)" % (why, status))
        return status

    # -- dropped follow-ups
    def check_dropped(self, now=None):
        """Calls older than DROP_CHECK_S whose transaction the confirmed pipeline has not parsed: ask the chain once."""
        now = self.clock() if now is None else now
        for sig in [s for s, rows in self.pending.items() if now - rows[0]["t_push"] >= DROP_CHECK_S]:
            if self.landed(sig):
                self.pending.pop(sig)
                continue
            if self.busy():                              # ask the chain later, when Helius is quiet
                continue
            rows = self.pending.pop(sig)
            try:
                st = ((self.rpc("getSignatureStatuses", [[sig], {"searchTransactionHistory": True}]) or {}).get("value")
                      or [None])[0]
            except Exception as e:
                self.log("fast status %s: %s" % (sig[:8], C.mask(e)))
                self.pending[sig] = rows                # try again next sweep
                continue
            if st is not None and st.get("err") is None and st.get("confirmationStatus") in ("confirmed", "finalized"):
                continue                                 # it landed; the paper pipeline just had no swap for it
            why = "never landed" if st is None else "failed"
            for r in rows:
                if r["id"] in self.dropped:
                    continue
                title = "[COPY] %s %s %s was dropped" % (r["tag"], r["side"].upper(), r["symbol"])
                status = self.post(title, "%s (%s)\n%s" % (title, why, C.ALERT_DISCLAIMER))
                append_atomic(self.drops_path, {"id": r["id"] + ":dropped", "call": r["id"], "why": why,
                                                "t": self.clock(), "push": status})
                self.dropped.add(r["id"])
                if r["side"] == "buy" and self.open_buy.get((r["tag"], r["mint"]), {}).get("id") == r["id"]:
                    del self.open_buy[(r["tag"], r["mint"])]

    # -- threads
    def worker(self, stop):
        last_sol = 0.0
        while not stop.is_set():
            try:
                w, v, t_seen = self.q.get(timeout=1.0)
            except queue.Empty:
                w = None
            if w:
                try:
                    self.on_notification(w, v, t_seen)
                except Exception as e:
                    self.log("fast call: %s" % C.mask(e))
            if self.clock() - last_sol >= SOL_EVERY:      # keep SOL/USD warm, off the alert path
                last_sol = self.clock()
                try:
                    self.sol_usd(refresh=True)
                except Exception:
                    pass
            try:
                self.check_dropped()
            except Exception as e:
                self.log("fast drops: %s" % C.mask(e))


class FastStream(threading.Thread):
    """logsSubscribe (mentions) at "processed" for the fast path's wallets, on its own Helius WebSocket. No back-fill:
    a late alert is no alert."""

    def __init__(self, wss, fast, log):
        super().__init__(daemon=True)
        self.wss, self.fast, self.log = wss, fast, log
        self.stop = threading.Event()

    def run(self):
        back = 1
        while not self.stop.is_set():
            ws = None
            try:
                ws = C.WebSocket(self.wss, timeout=PING_EVERY + 15)
                subs, pend = {}, {}
                for i, w in enumerate(sorted(self.fast.who), 1):
                    pend[i] = w
                    ws.send(json.dumps({"jsonrpc": "2.0", "id": i, "method": "logsSubscribe",
                                        "params": [{"mentions": [w]}, {"commitment": "processed"}]}))
                back, last_ping = 1, time.time()
                while not self.stop.is_set():
                    if time.time() - last_ping >= PING_EVERY:
                        ws.ping()
                        last_ping = time.time()
                    try:
                        msg = json.loads(ws.recv())
                    except TimeoutError:
                        continue
                    t_seen = time.time()
                    if "id" in msg and msg.get("id") in pend:
                        if "result" in msg:
                            subs[msg["result"]] = pend.pop(msg["id"])
                        else:
                            self.log("fast subscribe failed for %s: %s" % (pend.pop(msg["id"])[:6], C.mask(msg.get("error"))))
                        continue
                    p = msg.get("params") or {}
                    v = (p.get("result") or {}).get("value") or {}
                    w = subs.get(p.get("subscription"))
                    if w:
                        self.fast.q.put((w, v, t_seen))
            except Exception as e:
                self.log("fast stream: %s; reconnect in %d s" % (C.mask(e), back))
            finally:
                if ws:
                    ws.close()
            self.stop.wait(back)
            back = min(back * 2, 60)


def symbol_lookup(helius_url, cache, http=C.http_json, pace=None):
    """mint -> symbol from memory, else Helius getAsset (metadata only, SYMBOL_TIMEOUT s, no retry); None if unknown.
    pace: the fast path's Helius pacer, so getAsset counts toward its calls a second."""
    def symbol(mint):
        if mint in cache:
            return cache[mint]
        try:
            if pace:
                pace()
            r = (http(helius_url, {"jsonrpc": "2.0", "id": 1, "method": "getAsset", "params": {"id": mint}},
                      timeout=SYMBOL_TIMEOUT) or {}).get("result") or {}
            s = ((r.get("content") or {}).get("metadata") or {}).get("symbol") or (r.get("token_info") or {}).get("symbol")
        except Exception:
            return None
        if s:
            cache[mint] = str(s)[:24]
        return cache.get(mint)
    return symbol
