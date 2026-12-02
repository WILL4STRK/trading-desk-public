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

Instant pushes (display and alerts only): when CONSENSUS_N distinct C1 wallets have first-bought one coin within
CONSENSUS_WINDOW_S, a "[COPY NOW]" ntfy push goes out at once (one per coin per 24 h, logged in now-pushes.jsonl); the
15-minute digest stays as the summary. With C:\\Trading\\secrets\\telegram.json present, Telegram gets (at most one message
a second): first buys of at least TG_MIN_SOL, the sells of those positions, and every [COPY NOW]. Each starts with a tier:
🔴 STRONG (STRONG_WALLETS C1 wallets in 10 min, or a STRONG_TOP wallet with STRONG_TOP_SOL or more; and no rug badge,
liquidity at least STRONG_MIN_LIQ, can't-sell check clear), 🟡 normal, 🟡 ⚠️ creator rug history; sells 🟢 in profit since
the buy call, ⚪ not. Each Telegram message carries the market cap from the same DexScreener read as its price and
liquidity ("mcap ?" if none), a pump.fun link under the DexScreener link for pump.fun coins, and ends with the time it was
built, "🕒 23:31:07 ET (04:31:07Z)" (UTC only if tzdata is missing); no disclaimer line (ntfy
pushes and the digest keep it). The Terminal still shows every call.
TG_STRONG_ONLY (default True): Telegram gets only buys and [COPY NOW] whose final tier is 🔴 STRONG (after the rug filter: a
downgraded ⚠️ one is not sent), and the sells of buys that were sent. Nothing else goes. calls.jsonl keeps the tier, and ntfy,
the digest and the paper files are untouched. False = every first buy of TG_MIN_SOL, its sells and every [COPY NOW], as before.
TG_NOW_NO_SELLER (default True): a [COPY NOW] is not sent to Telegram if any one of its calling wallets already sold the coin
after its own buy call (the same sold_tags tracking as the rug filter, live and rebuilt from calls.jsonl).
Rug filter (Telegram text only; not yet registered in docs/MEME.md): a STRONG buy or a [COPY NOW] whose calling wallets have mostly already sold
(TG_SOLD_MIN or more of them, and at least half, sold the coin before the alert) goes out as "🟡 ⚠️ ..." with the line "⚠️ 3 of 5 callers already
sold". The check reads only the calls already written, no network, so it always answers. calls.jsonl, now-pushes.jsonl,
ntfy, the digest and the paper files are untouched; calls.jsonl keeps the unfiltered tier. TG_RUG_FILTER = False turns it off.
"""
import base64
import datetime
import json
import os
import queue
import re
import statistics
import struct
import threading
import time
import zoneinfo
from pathlib import Path

from research.copy import common as C
from research.copy import follow as FW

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
DIGEST_S = 900                 # one digest push per 15-minute clock slot (:00, :15, :30, :45), only with new coins
DIGEST_MAX = 10                # coins listed in one digest
DIGESTS = "digests.jsonl"      # one line per digest slot that had first buys (pushed or not)
TERMINAL_URL = "http://127.0.0.1:8790/"   # the desk's Terminal (opens on this PC only)
PAUSED = "fast-paused.json"    # present = the fast path stays off, across restarts, until a person deletes it
QUEUE_MAX = 500                # notifications waiting for the worker; a full queue drops its oldest (counted)
QUEUE_STALE_S = 30.0           # a notification older than this at dequeue is dropped unread: a late alert is no alert
BUSY_S = 60.0                  # the paper follower had a Helius 429 this recently: the fast path makes no Helius call
FOLLOWER_HOLD_S = 5.0          # a follower-seen call waits this long, so the fast path's earlier sighting of the same
                               # transaction (if any) is the one kept
GUARD_GRACE_S = 600.0          # after each start the guard ignores the follower's catch-up for this long
DROP_CHECK_S = 90.0
SOL_EVERY = 60.0
SYMBOL_TIMEOUT = 1.0
PING_EVERY = 30.0
CALLS = "calls.jsonl"
DROPS = "call-drops.jsonl"
ALERT_ARMS = ("C1",)
CONSENSUS_N = 5                # a [COPY NOW] push when this many distinct C1 wallets first-buy one coin (owner's choice,
                               # 2026-12-01; 2026-11-30 replay busiest hour 9 pushes, 73 that day; N=2, 3, 4: 45, 27, 14)
CONSENSUS_WINDOW_S = 600.0     # ... within 10 minutes of each other (chain time)
CONSENSUS_QUIET_S = 86400.0    # at most one [COPY NOW] push per coin per 24 h
NOWS = "now-pushes.jsonl"      # one line per [COPY NOW] push (sent, capped or blocked)
TELEGRAM_FILE = C.SECRETS / "telegram.json"   # {"token": ..., "chat_id": ...}; absent = no Telegram
TG_EVERY = 1.0                 # at most one Telegram message a second
TG_QUEUE_MAX = 2000            # messages waiting beyond this are dropped (and counted)
TG_NET_RETRIES = 3             # a timeout or connection error: up to 3 more tries, TG_RETRY_S apart, then "telegram lost"
TG_RETRY_S = 2.0
TG_NET_ERR = re.compile(r"^(URLError|TimeoutError|timeout|Connection\w*Error|RemoteDisconnected|IncompleteRead)\b")
TG_MIN_SOL = 1.0               # Telegram gets a first buy only when the wallet spent at least this much SOL
STRONG_WALLETS = 3             # STRONG: this many distinct C1 wallets first-bought the coin within STRONG_WINDOW_S ...
STRONG_WINDOW_S = 600.0
STRONG_TOP = tuple("C1-%02d" % i for i in range(1, 6))   # ... or one of these wallets bought STRONG_TOP_SOL or more,
STRONG_TOP_SOL = 2.0
STRONG_MIN_LIQ = 5000.0        # and the coin has no rug badge, liquidity at least this (USD) and no can't-sell reason
def _new_york():
    """The Telegram build time's zone; None when tzdata is missing or broken (then UTC only), never a crash at import."""
    try:
        return zoneinfo.ZoneInfo("America/New_York")
    except Exception:                                  # ZoneInfoNotFoundError, or unreadable zone data
        return None


NEW_YORK = _new_york()
_TZ_LOGGED = [False]           # FastPath logs a missing New York zone once per process
TG_RUG_FILTER = True          # Telegram text only: mark a STRONG / [COPY NOW] when its callers mostly sold already
TG_STRONG_ONLY = True          # Telegram: only a final 🔴 STRONG buy / [COPY NOW], and the sells of buys it sent; False = all, as before
TG_NOW_NO_SELLER = True        # Telegram: no [COPY NOW] when any one of its calling wallets already sold the coin (not only TG_SOLD_MIN)
TG_SOLD_MIN = 3                # ... at least this many of its calling wallets sold the coin before the alert
CANT_SELL_TTL_S = 600.0        # the fast path's own can't-sell answers are reused this long (unknown ones are not kept)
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


def _badges(counts):
    from research.copy import creators as CR
    return CR.badges(counts) if counts else []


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


# ---- consensus: several C1 wallets first-buying one coin --------------------------------------------------------------------

class Consensus:
    """Fires once when `n` distinct tags first-buy one mint within `window` seconds (chain time) of each other, then stays
    quiet on that mint for `quiet` seconds. last: {mint: t} of earlier pushes (from now-pushes.jsonl after a restart)."""

    def __init__(self, n, window=CONSENSUS_WINDOW_S, quiet=CONSENSUS_QUIET_S, last=None):
        self.n, self.window, self.quiet = n, window, quiet
        self.last = dict(last or {})
        self.buys = {}                                  # mint -> [(t, tag, row)] within `window` of the newest

    def add(self, mint, tag, t, row=None):
        """Returns the members [(t, tag, row)], one per tag and oldest first, when this buy completes a group; else None."""
        if t - self.last.get(mint, -1e18) < self.quiet:
            return None
        lst = sorted([x for x in self.buys.get(mint, []) if abs(t - x[0]) <= self.window] + [(t, tag, row)],
                     key=lambda x: x[0])
        self.buys[mint] = lst
        for a in lst:                                   # every window that starts at a buy and holds this one
            if not a[0] <= t <= a[0] + self.window:
                continue
            members, tags = [], set()
            for x in lst:
                if a[0] <= x[0] <= a[0] + self.window and x[1] not in tags:
                    tags.add(x[1])
                    members.append(x)
            if len(tags) >= self.n:
                self.last[mint] = t
                self.buys.pop(mint, None)
                return members
        if len(self.buys) > 5000:                       # memory: forget mints with no buy inside the window
            self.buys = {m: v for m, v in self.buys.items() if t - v[-1][0] <= self.window}
        return None


def replay_consensus(first_buys, n, window=CONSENSUS_WINDOW_S, quiet=CONSENSUS_QUIET_S):
    """[(t, mint, members)] the consensus push would have sent for these first buys [(t, mint, tag)], in time order."""
    c, out = Consensus(n, window, quiet), []
    for t, mint, tag in sorted(first_buys, key=lambda x: x[0]):
        m = c.add(mint, tag, t)
        if m:
            out.append((t, mint, m))
    return out


def now_text(members, symbol, mint, now_usd, rugs=None):
    """(title, message) of a [COPY NOW] push: "SYMBOL · N wallets in X min · first at $a · now $b (+y%)", rug badges,
    the DexScreener link. members: [(t, tag, row)] oldest first; first price = the oldest member's own price."""
    first_usd = (members[0][2] or {}).get("own_px_usd")
    span = max(1, int(round((members[-1][0] - members[0][0]) / 60.0)))
    chg = " (%+.0f%%)" % ((now_usd / first_usd - 1) * 100) if now_usd and first_usd else ""
    title = "[COPY NOW] %s · %d wallets in %d min · first at %s · now %s%s" % (
        symbol, len(members), span, ("$" + _num(first_usd)) if first_usd else "?", ("$" + _num(now_usd)) if now_usd else "?", chg)
    badges = "; ".join(b["text"] for b in _badges(rugs))
    return title, "%s\n%s%s\n%s" % (title, badges + "\n" if badges else "", "https://dexscreener.com/solana/%s" % mint,
                                   C.ALERT_DISCLAIMER)


# ---- Telegram tiers: which calls go, and the first characters of each message --------------------------------------------

def tg_tier(n_wallets, tag, sol, rug, liq, cant_sell):
    """"strong", "normal" or "rug" for a buy that passed TG_MIN_SOL (or a [COPY NOW]). cant_sell: the can't-sell reasons
    ([] = clear, None = unknown; unknown is never STRONG). cant_sell may be a function, called only when all else is STRONG."""
    from research.copy import creators as CR
    if CR.any_rug(rug):
        return "rug"
    if not (n_wallets >= STRONG_WALLETS or (tag in STRONG_TOP and sol >= STRONG_TOP_SOL)):
        return "normal"
    if liq is None or liq < STRONG_MIN_LIQ:
        return "normal"
    why = cant_sell() if callable(cant_sell) else cant_sell
    return "strong" if why == [] else "normal"


TG_PREFIX = {"strong": "🔴 STRONG · ", "normal": "🟡 ", "rug": "🟡 ⚠️ ", "warn": "🟡 ⚠️ "}


def tg_warn_tier(tier, warn):
    """The tier the Telegram text uses: a STRONG or normal alert with a filter warning is "warn"; a "rug" or sell is left as is."""
    return "warn" if warn and tier in ("strong", "normal") else tier


def _usd(x):
    return ("$" + _num(x)) if x else "$?"


def _liq(x):
    return "liq ?" if x is None else "liq $%dk" % round(x / 1000.0)


def _mcap(x):
    if not x:
        return "mcap ?"
    return "mcap $%dk" % round(x / 1000.0) if x < 999500 else "mcap $%.1fM" % (x / 1e6)


def _built(t):
    """"🕒 23:31:07 ET (04:31:07Z)": the time a Telegram message was built, New York time (DST-correct) with UTC.
    Without a usable New York zone: "🕒 04:31:07Z"."""
    u = datetime.datetime.fromtimestamp(t, datetime.timezone.utc)
    z = u.strftime("%H:%M:%S")
    try:
        return "🕒 %s ET (%sZ)" % (u.astimezone(NEW_YORK).strftime("%H:%M:%S"), z) if NEW_YORK else "🕒 %sZ" % z
    except Exception:
        return "🕒 %sZ" % z


def _pump(mint, dex):
    """A pump.fun coin: the mint ends in "pump", or the DexScreener read's dexId is pumpfun / pumpswap."""
    return mint.endswith("pump") or dex in ("pumpfun", "pumpswap")


def tg_text(tier, tag, side, symbol, mint, sol, px_usd, liq=None, n_wallets=1, span_s=0, since=None, rug=None, now=False, warn=None,
            mcap=None, t=None, dex=None):
    """One Telegram message: the tier line, rug badges (if any), the DexScreener link, the pump.fun link (pump.fun coins
    only; dex: the read's dexId), the time it was built (t; _built).
    "🔴 STRONG · C1-07 BUY SYMBOL · 2.4 SOL · 3 wallets in 6 min · $price · liq $xk · mcap $yk"; a sell starts 🟢 (in profit
    since the buy call) or ⚪; now=True: a [COPY NOW] line. No disclaimer here (ntfy pushes and digests keep it)."""
    wallets = " · %d wallets in %d min" % (n_wallets, max(1, int(round(span_s / 60.0)))) if n_wallets >= 2 else ""
    if side == "sell":
        line = "%s %s SELL %s · %.2f SOL · %s since call · %s · %s" % (
            "🟢" if since is not None and since > 0 else "⚪", tag, symbol, sol,
            "?" if since is None else "%+.0f%%" % since, _usd(px_usd), _mcap(mcap))
    elif now:
        line = "%s[COPY NOW] %s%s · %s · %s · %s" % (TG_PREFIX[tier], symbol, wallets, _usd(px_usd), _liq(liq), _mcap(mcap))
    else:
        line = "%s%s BUY %s · %.2f SOL%s · %s · %s · %s" % (TG_PREFIX[tier], tag, symbol, sol, wallets, _usd(px_usd), _liq(liq),
                                                       _mcap(mcap))
    badges = "; ".join([b["text"] for b in _badges(rug)] + ([warn] if warn else [])) if side != "sell" else ""
    return "%s\n%shttps://dexscreener.com/solana/%s%s%s" % (line, badges + "\n" if badges else "", mint,
                                                          "\nhttps://pump.fun/coin/" + mint if _pump(mint, dex) else "",
                                                          "" if t is None else "\n" + _built(t))


def wallets_within(buys, t, window=STRONG_WINDOW_S):
    """(distinct tags, span s) of the first buys [(t, tag)] of one coin in the `window` seconds up to t."""
    xs = [x for x in buys if t - window <= x[0] <= t]
    return len({x[1] for x in xs}), (t - min(x[0] for x in xs)) if xs else 0.0


# ---- Telegram: the filtered calls, instantly, when a bot is configured -----------------------------------------------------

class Telegram:
    """Sends each call's text to one Telegram chat, at most one message every TG_EVERY s, from a queue on its own thread.
    The token is kept only in the URL and in common's mask list, so no log line or error ever shows it."""

    def __init__(self, token, chat_id, log, http=C.http_json, clock=time.time, sleep=time.sleep, every=TG_EVERY,
                 maxq=TG_QUEUE_MAX):
        C._KEYS.add(token)
        self.url = "https://api.telegram.org/bot%s/sendMessage" % token
        self.chat_id, self.log, self.http, self.clock, self.sleep, self.every = chat_id, log, http, clock, sleep, every
        self.q = queue.Queue(maxsize=maxq)
        self.next_at = 0.0
        self.sent = self.failed = self.dropped = 0

    @classmethod
    def load(cls, log, path=None, **kw):
        """A Telegram sender when the file exists and holds a token and chat_id, else None (nothing is sent)."""
        p = Path(path or TELEGRAM_FILE)
        if not p.exists():
            return None
        try:
            v = json.loads(p.read_text(encoding="utf-8"))
            token, chat = str(v["token"]).strip(), v["chat_id"]
            if not token:
                raise ValueError("empty token")
        except Exception as e:
            log("telegram: %s is unreadable (%s); off" % (p.name, type(e).__name__))   # never the file's text
            return None
        return cls(token, chat, log, **kw)

    def __call__(self, title, message, cid=None):
        """Queue one message (cid: the call's id, for the log); never blocks the call path."""
        try:
            self.q.put_nowait((message, cid))
        except queue.Full:
            self.dropped += 1
            if self.dropped % 100 == 1:
                self.log("telegram: queue full, %d dropped so far" % self.dropped)

    def send_one(self, text, cid=None, tries=3, net_retries=TG_NET_RETRIES):
        floods = nets = 0
        while True:
            wait = self.next_at - self.clock()
            if wait > 0:
                self.sleep(wait)
            self.next_at = self.clock() + self.every
            try:
                self.http(self.url, {"chat_id": self.chat_id, "text": text, "disable_web_page_preview": True})
                self.sent += 1
                return "sent"
            except Exception as e:
                err = C.mask(e)
                if "429" in err:                         # Telegram's flood limit: wait as told, then try again
                    floods += 1
                    if floods >= tries:
                        self.failed += 1
                        self.log("telegram: still rate-limited after %d tries; message dropped (call %s)" % (tries, cid))
                        return "error"
                    self.next_at = self.clock() + (C.retry_after_s(err) or 5.0)
                    continue
                if TG_NET_ERR.match(err):                # a timeout or dropped connection: try again shortly
                    if nets < net_retries:
                        nets += 1
                        self.next_at = self.clock() + TG_RETRY_S
                        continue
                    self.failed += 1
                    self.log("telegram lost %s after %d retries: %s" % (cid, nets, err))
                    return "lost"
                self.failed += 1
                self.log("telegram: %s (call %s)" % (err, cid))
                return "error"

    def worker(self, stop):
        while not stop.is_set():
            try:
                text, cid = self.q.get(timeout=1.0)
            except queue.Empty:
                continue
            self.send_one(text, cid)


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
                 busy=None, consensus_n=CONSENSUS_N, tg=None, cant_sell=None):
        self.home = Path(home)
        self.calls_path, self.drops_path = self.home / CALLS, self.home / DROPS
        self.rpc, self.post, self.prices, self.sol_usd, self.symbol = rpc, post, prices, sol_usd, symbol
        self.landed, self.log, self.clock = landed, log, clock
        if NEW_YORK is None and not _TZ_LOGGED[0]:
            _TZ_LOGGED[0] = True
            log("telegram: time zone America/New_York unavailable; Telegram times show UTC only")
        self.rugs = rugs                               # rugs(mint, cache_only) -> mark or None (creators.call_marks)
        self.busy = busy or (lambda: False)             # True while the paper follower's Helius is rate-limited
        self.paused = None                              # set by pause(): no more calls
        self.window = []                                # first buys since the last digest slot
        self.fq = queue.Queue()                         # (t_det, role, wallet, swap) from the paper follower
        self.held = []
        self.next_digest = (int(self.clock() // DIGEST_S) + 1) * DIGEST_S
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
        self.q = queue.Queue(maxsize=QUEUE_MAX)
        self.q_dropped = {"stale": 0, "overflow": 0, "paused": 0}
        self.q_logged = dict(self.q_dropped)
        self.tg = tg                                    # tg(title, message): queue one Telegram message (Telegram), or None
        self.cant_sell_fn = cant_sell                   # cant_sell(mint) -> reasons ([] clear, None unknown), or None
        self.cs_cache = {}                              # mint -> (t, reasons) of known answers
        self.tg_buys = {(r["tag"], r["mint"]) for r in rows if r["side"] == "buy" and r.get("tg")}   # their sells are tiered "sell" in calls.jsonl
        # shortcut: after a restart a STRONG buy the rug filter downgraded (so not sent) counts as sent: its sell may go once; the row keeps the unfiltered tier
        self.tg_sent = {(r["tag"], r["mint"]) for r in rows if r["side"] == "buy" and r.get("tg") == "strong"}   # buys sent to Telegram (TG_STRONG_ONLY): their sells go
        self.coin_buys = {}                             # mint -> [(t, tag)] first buys (the STRONG wallet count)
        for r in rows:
            if r["side"] == "buy" and r.get("first_buy"):
                self.coin_buys.setdefault(r["mint"], []).append((r.get("t_chain") or r["t_push"], r["tag"]))
        self.sold_tags = {}                             # mint -> {tag} that sold the coin after its own buy call (rug filter)
        self.bought = set()                             # (tag, mint) with a BUY call row written, any size, first or not, dropped or not
        for r in rows:                                  # the same two updates as call() makes, in file order
            k = (r["tag"], r["mint"])
            if r["side"] == "buy":
                self.bought.add(k)
            elif k in self.bought:
                self.sold_tags.setdefault(r["mint"], set()).add(r["tag"])
        self.nows_path = self.home / NOWS
        self.consensus = Consensus(consensus_n, last={r["mint"]: r["t_chain"] for r in read_rows(self.nows_path)})

    # -- one notification
    def on_notification(self, wallet, value, t_seen):
        """value = logsNotification result.value {signature, err, logs}. Returns the call rows written."""
        if self.paused or wallet not in self.who or value.get("err") is not None or not value.get("signature"):
            return []
        sig = value["signature"]
        swaps = [dict(t, src="logs") for t in swaps_from_logs(value.get("logs"), wallet)]
        if not swaps:
            if FW.no_token_program(value.get("logs")):   # no token balance moved: no swap, no read (the follower's filter)
                return []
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

    def call(self, role, wallet, sig, s, t_seen, follower=False):
        """One call row. follower=True: seen by the paper follower (confirmed); no Helius call is made for it, it is
        written even while the fast path is paused, and it is never checked for a drop."""
        cid = "%s:%s:%s:%s" % (sig, wallet, role["arm"], s["side"])
        if (self.paused and not follower) or cid in self.ids or not s["tokens"]:
            return None
        tag, mint = role["tag"], s["mint"]
        # No push per call. A wallet's first buy of each coin goes into the next 15-minute digest (digest()); every call is
        # still written to calls.jsonl, so the Terminal shows them all.
        first = s["side"] == "buy" and (tag, mint) not in self.first_buys
        if first:
            self.first_buys.add((tag, mint))
        own = s["sol"] / s["tokens"]                    # SOL per token, the wallet's own swap
        buy = self.open_buy.get((tag, mint)) if s["side"] == "sell" else None
        since = round((own / buy["own_px_sol"] - 1) * 100, 2) if buy and buy.get("own_px_sol") else None
        sym =(self.symbol(mint) if not (follower or self.busy()) else None) or mint[:6]
        sol_usd = self.sol_usd()
        rug = None
        if self.rugs:
            try:
                rug = self.rugs(mint, True)             # two local files, no network: the push is not held up
            except Exception as e:
                self.log("fast rugs %s: %s" % (mint[:6], C.mask(e)))
        title, msg = push_text(tag, s["side"], sym, mint, own, sol_usd, s["sol"], since, rug)
        status = "digest" if first else "not_pushed"
        t_push = self.clock()                           # the call's time (the latency strip: chain to call)
        q = {}
        try:                                            # the price at the call, for the ledger and the digest's first price
            q = (self.prices([mint]) or {}).get(mint) or {}
        except Exception as e:
            self.log("fast price %s: %s" % (mint[:6], C.mask(e)))
        if rug is None and self.rugs and not follower:
            try:                                        # after the call: the creator may need a lookup (study field only)
                rug = self.rugs(mint, False)
            except Exception as e:
                self.log("fast rugs %s: %s" % (mint[:6], C.mask(e)))
        if follower and q.get("symbol"):
            sym = q["symbol"]
            title, msg = push_text(tag, s["side"], sym, mint, own, sol_usd, s["sol"], since, rug)
        t_buy = s.get("ts") or t_push
        n_w, span = 1, 0.0
        if first:
            lst = [x for x in self.coin_buys.get(mint, []) if t_buy - x[0] <= STRONG_WINDOW_S] + [(t_buy, tag)]
            self.coin_buys[mint] = lst
            if len(self.coin_buys) > 5000:              # memory: forget coins with no first buy inside the window
                self.coin_buys = {m: v for m, v in self.coin_buys.items() if t_buy - v[-1][0] <= STRONG_WINDOW_S}
            n_w, span = wallets_within(lst, t_buy)
        tier, tg_msg = None, None
        px_usd = own * sol_usd if sol_usd else q.get("px")
        if self.tg and first and s["sol"] >= TG_MIN_SOL:
            tier = tg_tier(n_w, tag, s["sol"], rug, q.get("liq"), lambda: self.cant_sell(mint))
            warn = self.sold_warn(mint, [x[1] for x in lst])          # the logged tier stays as it was; only the text changes
            final = tg_warn_tier(tier, warn)
            tg_msg = None if TG_STRONG_ONLY and final != "strong" else tg_text(final, tag, "buy", q.get("symbol") or sym, mint, s["sol"], px_usd,
                             q.get("liq"), n_w, span, rug=rug, warn=warn, mcap=q.get("mcap"), t=self.clock(),
                             dex=q.get("dex"))
        elif self.tg and s["side"] == "sell" and (tag, mint) in self.tg_buys:
            tier = "sell"
            tg_msg = None if TG_STRONG_ONLY and (tag, mint) not in self.tg_sent else tg_text(None, tag, "sell", q.get("symbol") or sym, mint, s["sol"], px_usd, since=since,
                             mcap=q.get("mcap"), t=self.clock(), dex=q.get("dex"))
        row = {"id": cid, "tag": tag, "arm": role["arm"], "wallet": wallet, "sig": sig, "mint": mint,
               "symbol": q.get("symbol") or sym, "side": s["side"], "sol": round(s["sol"], 9), "tokens": s["tokens"],
               "own_px_sol": own, "own_px_usd": own * sol_usd if sol_usd else None, "sol_usd": sol_usd,
               "px_push": q.get("px"), "t_px": q.get("t"), "pool": q.get("pool"),
               "t_chain": s.get("ts"), "t_seen": t_seen, "t_push": t_push, "src": s["src"], "push": status,
               "title": title, "buy_id": buy["id"] if buy else None, "since_buy_pct": since,
               "creator_rugs": _counts(rug), "first_buy": first, "liq": q.get("liq"), "wallets_10m": n_w, "tg": tier}
        append_atomic(self.calls_path, row)
        if first:
            self.window.append(row)
        self.ids.add(cid)
        if s["side"] == "buy":
            self.open_buy[(tag, mint)] = row
            self.bought.add((tag, mint))
        elif (tag, mint) in self.bought:                # not open_buy: check_dropped() deletes from that, the restart rebuild cannot
            self.sold_tags.setdefault(mint, set()).add(tag)
        if not follower:
            self.pending.setdefault(sig, []).append(row)
        if tg_msg:                                      # Telegram: filtered first buys and their sells (TG_MIN_SOL)
            self.tg(title, tg_msg, cid)
        if tier and s["side"] == "buy":
            self.tg_buys.add((tag, mint))
            if tg_msg:
                self.tg_sent.add((tag, mint))
        if first:
            members = self.consensus.add(mint, tag, s.get("ts") or t_push, row)
            if members:
                self.push_now(members, row, mcap=q.get("mcap"), dex=q.get("dex"))
        return row

    def push_now(self, members, row, now=None, mcap=None, dex=None):
        """The [COPY NOW] push, sent at once (not held for the digest); the same cap and ntfy block as the digest.
        mcap, dex: from the same DexScreener read as row's px_push and liq (Telegram text only, never written to a file)."""
        now = self.clock() if now is None else now
        title, msg = now_text(members, row.get("symbol") or row["mint"][:6], row["mint"], row.get("px_push"),
                              row.get("creator_rugs"))
        self.sent = [t for t in self.sent if now - t < 3600]
        if C.ntfy_blocked_until(now):
            status = "ntfy_blocked"
        elif len(self.sent) >= C.ALERT_CAP:
            status = "capped"
        else:
            status = self.post(title, msg)
            self.sent.append(now)
        if "429" in str(status):
            until = C.ntfy_block("copy now", status, now, C.retry_after_s(status))
            self.log("ntfy blocked until %s UTC (%s)" % (time.strftime("%H:%M", time.gmtime(until)), status))
        rec = {"id": "now:%s:%d" % (row["mint"], int(members[-1][0])), "mint": row["mint"], "symbol": row.get("symbol"),
               "tags": [m[1] for m in members], "calls": [(m[2] or {}).get("id") for m in members],
               "t_chain": members[-1][0], "span_s": members[-1][0] - members[0][0], "t": now, "push": status,
               "title": title}
        append_atomic(self.nows_path, rec)
        if self.tg:                                     # every [COPY NOW] goes to Telegram, whatever the buy's size
            rug = row.get("creator_rugs")
            top = [m for m in members if m[1] in STRONG_TOP and ((m[2] or {}).get("sol") or 0) >= STRONG_TOP_SOL]
            tier = tg_tier(len(members), top[0][1] if top else None, STRONG_TOP_SOL, rug, row.get("liq"),
                           lambda: self.cant_sell(row["mint"]))
            warn = self.sold_warn(row["mint"], [m[1] for m in members])
            final = tg_warn_tier(tier, warn)
            sold = TG_NOW_NO_SELLER and bool({m[1] for m in members} & self.sold_tags.get(row["mint"], set()))
            if not sold and (not TG_STRONG_ONLY or final == "strong"):
                self.tg(title, tg_text(final, None, "buy", row.get("symbol") or row["mint"][:6], row["mint"], 0,
                                       row.get("px_push"), row.get("liq"), len(members), members[-1][0] - members[0][0],
                                       rug=rug, now=True, warn=warn, mcap=mcap, t=self.clock(), dex=dex), rec["id"])
        return rec

    def sold_warn(self, mint, tags):
        """"⚠️ 3 of 5 callers already sold" when at least TG_SOLD_MIN of these calling wallets (distinct tags), and at least half
        of them, have sold the coin after their own buy call; else None. Reads only calls already seen: no network, no wait,
        so it always answers."""
        if not TG_RUG_FILTER:
            return None
        tags = set(tags)
        n = len(tags & self.sold_tags.get(mint, set()))
        return "⚠️ %d of %d callers already sold" % (n, len(tags)) if n >= TG_SOLD_MIN and 2 * n >= len(tags) else None

    def cant_sell(self, mint, now=None):
        """Can't-sell reasons for a STRONG candidate ([] clear, None unknown), known answers kept CANT_SELL_TTL_S."""
        now = self.clock() if now is None else now
        hit = self.cs_cache.get(mint)
        if hit and now - hit[0] < CANT_SELL_TTL_S:
            return hit[1]
        if not self.cant_sell_fn:
            return None
        try:
            why = self.cant_sell_fn(mint)
        except Exception as e:
            self.log("fast cant-sell %s: %s" % (mint[:6], C.mask(e)))
            return None
        if why is not None:
            self.cs_cache[mint] = (now, why)
        return why

    # -- calls from the paper follower (works with the fast path paused or never started)
    def from_follower(self, tx, t_det):
        """The paper follower read this transaction at t_det (confirmed). Its C1 swaps become calls after FOLLOWER_HOLD_S,
        from the transaction already in hand: no Helius call. A swap first seen more than MISSED_AFTER_S after its block
        (19.B: missed) is no call. Display and alerts only; the paper engine never reads calls.jsonl."""
        for s in C.parse_swaps(tx, set(self.who)):
            if s.get("ts") is None or t_det - s["ts"] > C.MISSED_AFTER_S:
                continue
            for role in self.who.get(s["wallet"], []):
                if s["ts"] >= role.get("start", 0):
                    self.fq.put((t_det, role, s["wallet"], {"mint": s["mint"], "sol": s["sol"], "tokens": s["tokens"],
                                                           "side": s["side"], "ts": s["ts"], "src": "follower",
                                                           "sig": s["sig"]}))

    def flush_follower(self, now=None):
        """Write the follower's calls that have waited FOLLOWER_HOLD_S. One call per transaction: if the fast path
        already wrote it (same signature, wallet, arm and side), the fast path's row, with its earlier t_seen, stays."""
        now = self.clock() if now is None else now
        while True:
            try:
                self.held.append(self.fq.get_nowait())
            except queue.Empty:
                break
        due = [x for x in self.held if x[0] + FOLLOWER_HOLD_S <= now]
        self.held = [x for x in self.held if x[0] + FOLLOWER_HOLD_S > now]
        out = []
        for t_det, role, wallet, s in sorted(due, key=lambda x: x[0]):
            row = self.call(role, wallet, s["sig"], s, t_det, follower=True)
            if row:
                out.append(row)
        return out

    def digest(self, now=None):
        """At each 15-minute slot end: one push listing up to DIGEST_MAX coins first-bought by C1 wallets in the slot,
        ranked by distinct wallets (ties by the earliest buy): "SYMBOL · N wallets · first at $x · now +y%", and the
        Terminal link. Nothing when the slot had no first buy. Returns the digest record or None."""
        now = self.clock() if now is None else now
        if now < self.next_digest:
            return None
        lo, hi = self.next_digest - DIGEST_S, self.next_digest
        self.next_digest = (int(now // DIGEST_S) + 1) * DIGEST_S
        rows = [r for r in self.window if r["t_push"] < hi and r["id"] not in self.dropped]
        self.window = [r for r in self.window if r["t_push"] >= hi]
        if not rows:                                    # the digest runs with the fast path paused (follower calls)
            return None
        coins = {}
        for r in sorted(rows, key=lambda r: r["t_push"]):
            c = coins.setdefault(r["mint"], {"mint": r["mint"], "symbol": r.get("symbol") or r["mint"][:6], "tags": [],
                                             "first_t": r["t_push"], "first_usd": r.get("own_px_usd"),
                                             "rugs": r.get("creator_rugs")})
            if r["tag"] not in c["tags"]:
                c["tags"].append(r["tag"])
        top = sorted(coins.values(), key=lambda c: (-len(c["tags"]), c["first_t"]))[:DIGEST_MAX]
        try:
            px = self.prices([c["mint"] for c in top]) or {}
        except Exception as e:
            self.log("fast digest price: %s" % C.mask(e))
            px = {}
        lines = []
        for c in top:
            nowpx = (px.get(c["mint"]) or {}).get("px")
            chg = "now %+.0f%%" % ((nowpx / c["first_usd"] - 1) * 100) if nowpx and c["first_usd"] else "now ?"
            first = ("$" + _num(c["first_usd"])) if c["first_usd"] else "?"
            n = len(c["tags"])
            rug = " · " + "; ".join(b["text"] for b in _badges(c.get("rugs"))) if _badges(c.get("rugs")) else ""
            lines.append("%s · %d wallet%s · first at %s · %s%s" % (c["symbol"], n, "" if n == 1 else "s", first, chg, rug))
            c.update(now_px=nowpx, n=n)
        title = "[COPY] %s-%s UTC · %d new coin%s" % (time.strftime("%H:%M", time.gmtime(lo)), time.strftime("%H:%M", time.gmtime(hi)),
                                                      len(coins), "" if len(coins) == 1 else "s")
        dex = "https://dexscreener.com/solana/%s" % top[0]["mint"]      # the top coin, opens on the phone
        msg = "%s\n%s%s\nTop coin: %s\nTerminal: %s\n%s" % (title, "\n".join(lines),
                                                            "\n(+%d more)" % (len(coins) - len(top)) if len(coins) > len(top) else "",
                                                            dex, TERMINAL_URL, C.ALERT_DISCLAIMER)
        self.sent = [t for t in self.sent if now - t < 3600]
        if C.ntfy_blocked_until(now):
            status = "ntfy_blocked"
        elif len(self.sent) >= C.ALERT_CAP:
            status = "capped"
        else:
            status = self.post(title, msg)
            self.sent.append(now)                       # every attempt counts toward the cap, sent or failed
        if "429" in str(status):
            until = C.ntfy_block("copy digest", status, now, C.retry_after_s(status))
            self.log("ntfy blocked until %s UTC (%s)" % (time.strftime("%H:%M", time.gmtime(until)), status))
        rec = {"id": "digest:%d" % lo, "from": lo, "to": hi, "t": now, "coins": len(coins), "first_buys": len(rows),
               "listed": [{"symbol": c["symbol"], "mint": c["mint"], "wallets": c["n"], "first_usd": c["first_usd"],
                           "now_px": c["now_px"]} for c in top], "push": status, "chars": len(msg)}
        append_atomic(self.home / DIGESTS, rec)
        return rec

    def pause(self, why, now=None):
        """Turn the fast path off and record why (fast-paused.json keeps it off across restarts). One push says so."""
        if self.paused:
            return None
        now = self.clock() if now is None else now
        self.paused = {"ts": now, "at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now)), "why": why}
        C.atomic_write(self.home / PAUSED, json.dumps(self.paused))
        title = "[DUET] fast path paused"
        if C.ntfy_blocked_until(now):
            status = "ntfy_blocked"
        else:
            status = self.post(title, "%s\n%s\nThe paper follower keeps running. Delete %s to re-arm.\n%s"
                               % (title, why, PAUSED, C.ALERT_DISCLAIMER))
            if "429" in str(status):
                C.ntfy_block("DUET", status, now, C.retry_after_s(status))
        self.drain()
        self.log("fast path paused: %s (push: %s)" % (why, status))
        return status

    # -- the notification queue (one worker, so it is bounded and stale items are dropped unread)
    def enqueue(self, wallet, value, t_seen):
        if self.paused:
            self.q_dropped["paused"] += 1
            return
        while True:
            try:
                self.q.put_nowait((wallet, value, t_seen))
                return
            except queue.Full:
                try:
                    self.q.get_nowait()
                    self.q_dropped["overflow"] += 1
                except queue.Empty:
                    pass

    def next_item(self, timeout=1.0):
        """The next notification still under QUEUE_STALE_S old, or None; older ones are dropped and counted."""
        while True:
            try:
                item = self.q.get(timeout=timeout) if timeout else self.q.get_nowait()
            except queue.Empty:
                return None
            if self.clock() - item[2] <= QUEUE_STALE_S:
                return item
            self.q_dropped["stale"] += 1

    def drain(self):
        """Empty the queue with no read (on pause)."""
        while True:
            try:
                self.q.get_nowait()
                self.q_dropped["paused"] += 1
            except queue.Empty:
                return

    def log_drops(self):
        if self.q_dropped != self.q_logged:
            new = {k: self.q_dropped[k] - self.q_logged[k] for k in self.q_dropped}
            self.log("fast queue: dropped %s since the last note (totals %s)" % (new, self.q_dropped))
            self.q_logged = dict(self.q_dropped)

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
                append_atomic(self.drops_path, {"id": r["id"] + ":dropped", "call": r["id"], "why": why,
                                                "t": self.clock(), "push": "not_pushed"})   # the digest leaves it out
                self.dropped.add(r["id"])
                if r["side"] == "buy" and self.open_buy.get((r["tag"], r["mint"]), {}).get("id") == r["id"]:
                    del self.open_buy[(r["tag"], r["mint"])]

    # -- threads
    def worker(self, stop):
        last_sol = last_drops = 0.0
        while not stop.is_set():
            item = self.next_item()
            w, v, t_seen = item if item else (None, None, None)
            if self.clock() - last_drops >= 60:
                last_drops = self.clock()
                self.log_drops()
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
                self.flush_follower()
            except Exception as e:
                self.log("follower calls: %s" % C.mask(e))
            try:
                self.check_dropped()
            except Exception as e:
                self.log("fast drops: %s" % C.mask(e))
            try:
                self.digest()
            except Exception as e:
                self.log("fast digest: %s" % C.mask(e))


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
                        self.fast.enqueue(w, v, t_seen)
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
