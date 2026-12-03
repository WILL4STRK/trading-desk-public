"""S1 daily wallet-candidate scan on Alchemy (docs/MEME.md section 26 as amended by 26.1). Research only: candidates, no order path, no Helius.

    python research/scan/scan.py run [--day YYYY-MM-DD] [--dry]     scan one UTC day (default: yesterday); --dry writes to dryrun/
    python research/scan/scan.py status

The rules are section 19.A's (research/copy/discover.py is reused), narrowed by 26.1: the pool address only, its first 400
transactions plus up to 100 before the run, at most 20 runners and 20 wallet histories a day. Alchemy: getSignaturesForAddress and
getTransaction only; the budget is a formula of cu.json's four figures. The endpoint comes from C:/Trading/secrets/alchemy.url and is
masked everywhere. Output: candidates-YYYY-MM-DD.jsonl and summary-YYYY-MM-DD.json in the scan folder.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research.copy import common as C
from research.copy import discover as D

ROOT = Path(os.environ.get("SCAN_HOME", r"C:\Trading\research\scan"))
URL_FILE = C.SECRETS / "alchemy.url"
ALCHEMY_LOCK = Path(os.environ.get("ALCHEMY_LOCK", "C:/Trading/research/alchemy.lock"))   # 26.1c.E (never under secrets)
CU_FILE = ROOT / "cu.json"
DESK_FILE = Path(os.environ.get("SCAN_DESK_FILE", r"C:\Users\Willr\trading-desk\data\accounts\meme\discoveries.jsonl"))

# 26.1.B: the budget is a formula of four dashboard figures (cu.json); these shares and caps are the rule
DAY_SHARE = 0.4             # day cap = DAY_SHARE x monthly free CU / 30
PHASE2_SHARE = 0.75         # early buyers of runners; phase 3 (wallet histories) gets the rest
PACE_SHARE = 0.4            # 26.1b.A: requests a second = min(PACE_MAX, PACE_SHARE x cups / max(cu_sig, cu_tx))
PACE_MAX = 1.5
CU_KEYS = ("cu_sig", "cu_tx", "monthly_free_cu", "cups")
PROVISIONAL = {"cu_sig": 40, "cu_tx": 40, "monthly_free_cu": 30_000_000, "cups": 300}   # docs and user's figures, unverified
EARLY_FIRST = 400           # 26.1.C item 2: the first 400 successful transactions of the pool
EARLY_RUN = 100             # plus up to 100 in the 6 h before the run
POOL_PAGES = 150            # 26.1c.C: 1,000 signatures a page; a pool not reached in 150 pages is excluded and listed
MAX_RUNNERS = 20            # runners a day (SHA-256 order of the mint); the rest are counted
MAX_WALLETS = 20            # wallet histories a day
HIST_PAGES = 11
HIST_TX_CAP = 300           # more successful transactions than this in a history window: too_active
GT_PER_MIN = 6
RETRY_WAIT = (2, 4, 8)      # 26.1c.A: up to 3 retries; the server's Retry-After wins when it is whole seconds
RETRY_WAIT_SIG = (5, 15, 45)  # 26.1d.B: getSignaturesForAddress waits, every failure kind
SIG_GAP = 3.0               # 26.1d.A: at least 3 s between getSignaturesForAddress attempts, on top of the shared pace
SIG = "getSignaturesForAddress"
RETRY_AFTER_MAX = 60        # a longer Retry-After is not waited for: the call fails
LOCK_YOUNG = 30             # an unreadable alchemy.lock younger than this (by mtime) is busy, not stale
FAIL_STOP = 3
DAY = 86400


class Stop(RuntimeError):
    """Base: the run or the current item ends."""


class DayCap(Stop):
    pass


class PhaseCap(Stop):
    pass


class ClockStop(Stop):
    """The run's --stop-by time has come: no further call is sent; the day ends cleanly like a cap."""


class CoinCap(Stop):
    pass


class ProviderStop(Stop):
    pass


class ProviderFail(RuntimeError):
    pass


class RpcError(ProviderFail):
    """A definite answer from the node (a missing or unsupported transaction): not retried."""


class HistoryTooLong(RuntimeError):
    pass


class CallFail(RuntimeError):
    """A failed HTTP call: kind 'http' (status, headers) or 'transport'. The text never holds the URL."""

    def __init__(self, text, kind="transport", status=None, headers=None):
        super().__init__(text)
        self.kind, self.status, self.headers = kind, status, headers or {}


# ---- secrets and the Alchemy client -------------------------------------------------------------------------------------

def load_url(path=None):
    """The endpoint from its file. The URL, its host and its path segments are remembered only so C.mask() removes them."""
    u = Path(path or URL_FILE).read_text(encoding="utf-8").strip()
    if not u:
        raise RuntimeError("empty endpoint file")
    p = urllib.parse.urlsplit(u)
    for s in [u, p.netloc, p.path.strip("/"), p.query] + [x for x in p.path.split("/") if len(x) >= 8]:
        if s:
            C._KEYS.add(s)
    return u


def _post(url, body, timeout=40):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": C.UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise CallFail("HTTP %d" % e.code, "http", e.code, dict(e.headers.items()) if e.headers else {}) from None
    except Exception as e:
        raise CallFail(type(e).__name__, "transport") from None


def rate_headers(h):
    """26.1c.B: Retry-After and the rate-limit headers, as sent."""
    return {k: v for k, v in (h or {}).items() if k.lower() == "retry-after" or k.lower().startswith(("x-ratelimit", "ratelimit", "x-rate"))}


def retry_after(h):
    """Whole seconds from a Retry-After header, else None (an HTTP-date is ignored)."""
    for k, v in (h or {}).items():
        if k.lower() == "retry-after" and re.fullmatch(r"\s*\d{1,6}\s*", str(v)):
            return int(v)
    return None


def load_budget(path=None, dry=False):
    """26.1.B: the four dashboard figures and what follows from them. A real run needs all four verified; a dry run may use the
    provisional figures (the summary says so)."""
    path = Path(path or CU_FILE)
    raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if raw is None:
        if not dry:
            raise SystemExit("no %s: a real run needs the four verified figures" % path)
        raw = dict(PROVISIONAL, verified={})
    ver = raw.get("verified") or {}
    for k in CU_KEYS:
        if not isinstance(raw.get(k), (int, float)) or raw[k] <= 0:
            raise SystemExit("cu.json: %s missing" % k)
    unverified = [k for k in CU_KEYS if ver.get(k) is not True]
    if unverified and not dry:
        raise SystemExit("cu.json: not verified: %s" % ", ".join(unverified))
    cu_sig, cu_tx, m, cups = (raw[k] for k in CU_KEYS)
    day_cap = int(DAY_SHARE * m / 30)
    return {"cu_sig": cu_sig, "cu_tx": cu_tx, "monthly_free_cu": m, "cups": cups, "provisional": bool(unverified),
            "day_cap": day_cap, "phase2_cap": int(PHASE2_SHARE * day_cap),
            "coin_cap": POOL_PAGES * cu_sig + (EARLY_FIRST + EARLY_RUN) * cu_tx,
            "rps": min(PACE_MAX, PACE_SHARE * cups / max(cu_sig, cu_tx))}


class Meter:
    """Compute units by cu.json's figures (26.1.B): calls and units per method and per phase. Only a successful call is booked
    (26.1c.A: a failed attempt is not charged); check() still refuses a call the caps would not allow."""

    def __init__(self, day_cap, phase2_cap, coin_cap):
        self.day_cap, self.phase2_cap, self.coin_cap = day_cap, phase2_cap, coin_cap
        self.used = 0
        self.phase = "setup"
        self.by_phase = defaultdict(int)
        self.calls = defaultdict(int)
        self.units = defaultdict(int)
        self.coin_used = None

    def check(self, cost):
        if self.used + cost > self.day_cap:
            raise DayCap("day cap %d" % self.day_cap)
        if self.phase == "phase2" and self.by_phase["phase2"] + cost > self.phase2_cap:
            raise PhaseCap("phase 2 cap %d" % self.phase2_cap)
        if self.coin_used is not None and self.coin_used + cost > self.coin_cap:
            raise CoinCap("coin cap %d" % self.coin_cap)

    def book(self, method, cost):
        self.used += cost
        self.by_phase[self.phase] += cost
        self.calls[method] += 1
        self.units[method] += cost
        if self.coin_used is not None:
            self.coin_used += cost

    def report(self):
        return {"units_total": self.used, "units_by_phase": dict(self.by_phase), "calls_by_method": dict(self.calls),
                "units_by_method": dict(self.units)}


class Rpc:
    """JSON-RPC reads at most `rps` a second, retries included (26.1c.A). A successful call is booked; every failed attempt goes to
    errors.jsonl (26.1c.B). The URL is never raised or logged."""

    def __init__(self, url, meter, cost, post=_post, rps=1.0, sleep=time.sleep, pace=None, errors=None, clock=time.time,
                 sig_pace=None, stop_by=None):
        self.url, self.m, self.cost, self.post, self.sleep = url, meter, cost, post, sleep
        self.pace = pace or C.Pacer(rps, 1.0, sleep=sleep)
        self.sig_pace = sig_pace or C.Pacer(1, SIG_GAP, sleep=sleep)     # 26.1d.A
        self.stop_by = stop_by
        self.tally = defaultdict(lambda: [0, 0])    # (axis, key) -> [attempts, HTTP 429s]   (26.1d.C)
        self.bursts = defaultdict(lambda: [0, 0])   # 10-minute UTC window start -> [first tries, first-try 429s]
        self.fails = 0
        self.rpc_errors = defaultdict(int)   # errors by text, for the report
        self.errors, self.clock = Path(errors) if errors else None, clock
        self.err_lines = defaultdict(int)    # errors.jsonl lines by kind and status
        self.attempts = 0                    # every request sent, retries included

    def _log_error(self, method, attempt, kind, status, wait, headers, text):
        key = "%s %s" % (kind, status if status is not None else text)
        self.err_lines[key] += 1
        if self.errors is None:
            return
        ms = round(self.clock() * 1000)
        row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms // 1000)) + ".%03dZ" % (ms % 1000), "method": method,
               "attempt": attempt, "kind": kind, "status": status, "wait": wait, "phase": self.m.phase,
               "headers": rate_headers(headers), "error": text}
        with open(self.errors, "a", encoding="utf-8") as f:
            f.write(C.mask(json.dumps(row, sort_keys=True)) + "\n")

    def _count(self, method, attempt, t, is429):
        for key in (("method", method), ("phase", self.m.phase)):
            self.tally[key][0] += 1
            self.tally[key][1] += is429
        if attempt == 1:
            w = int(t // 600 * 600)
            self.bursts[w][0] += 1
            self.bursts[w][1] += is429

    def rate_report(self):
        """26.1d.C: the 429 share per method and per phase, and the first-try 429 share per 10-minute UTC window."""
        def row(n, k):
            return {"attempts": n, "http_429": k, "share": round(k / n, 4) if n else None}
        out = {"by_method": {}, "by_phase": {}}
        for (axis, key), (n, k) in sorted(self.tally.items()):
            out["by_" + axis][key] = row(n, k)
        out["first_try_by_10min"] = [{"window_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(w)), "first_tries": n,
                                      "first_try_429": k, "share": round(k / n, 4) if n else None}
                                     for w, (n, k) in sorted(self.bursts.items())]
        return out

    def rpc(self, method, params):
        cost = self.cost[method]
        err = None
        waits = RETRY_WAIT_SIG if method == SIG else RETRY_WAIT
        for attempt in range(1, len(waits) + 2):
            if self.stop_by is not None and self.clock() >= self.stop_by:
                raise ClockStop("stop-by time reached")
            self.m.check(cost)
            if method == SIG:
                self.sig_pace.wait()          # its own pace first, then the shared one: both apply, retries included
            self.pace.wait()                  # retries wait in the same queue as first tries
            self.attempts += 1
            t_sent = self.clock()
            kind, status, headers, retryable = "rpc", None, {}, True
            try:
                r = self.post(self.url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            except RuntimeError as e:
                err = C.mask(e)
                self.rpc_errors["%s: %s" % (method, err)[:100]] += 1
                status = getattr(e, "status", None)
                if status is None and (g := re.match(r"HTTP (\d+)", str(e))):
                    status = int(g.group(1))
                kind = "http" if status is not None else "transport"
                headers = getattr(e, "headers", {})
                retryable = status is None or status == 429 or status >= 500
            else:
                e = r.get("error") if isinstance(r, dict) else {"code": 0, "message": "bad reply"}
                if not e:
                    self._count(method, attempt, t_sent, False)
                    self.m.book(method, cost)
                    self.fails = 0
                    return r.get("result")
                code = e.get("code")
                err = C.mask("%s error %s: %s" % (method, code, e.get("message")))
                if code not in (429, -32429, -32005, -32603, -32000, 0):
                    self._count(method, attempt, t_sent, False)
                    self.fails = 0
                    raise RpcError(err)               # a definite answer (missing, unsupported): the caller decides
                status = code
            self._count(method, attempt, t_sent, status == 429 or status == -32429)
            wait = None
            if retryable and attempt <= len(waits):
                ra = retry_after(headers)
                wait = waits[attempt - 1] if ra is None else ra
                if wait > RETRY_AFTER_MAX:
                    wait = None
            self._log_error(method, attempt, kind, status, wait, headers, err)
            if wait is None:
                break
            self.sleep(wait)
        self.fails += 1
        if self.fails >= FAIL_STOP:
            raise ProviderStop("%d failed calls in a row (%s)" % (self.fails, err))
        raise ProviderFail(err)

    def sigs(self, address, before=None, until=None):
        cfg = {"limit": 1000}
        if before:
            cfg["before"] = before
        if until:
            cfg["until"] = until
        return self.rpc("getSignaturesForAddress", [address, cfg]) or []

    def tx(self, sig):
        """The transaction, or None when the node answers that it has none (counted in rpc_errors)."""
        try:
            return self.rpc("getTransaction", [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": C.TX_VERSION}])
        except RpcError as e:
            self.rpc_errors[str(e)[:100]] += 1
            return None


# ---- address history -------------------------------------------------------------------------------------------------------

def sigs_back(cs, address, stop_time, to_end=False, until=None, max_pages=POOL_PAGES, stop_n=None):
    """Signatures of address, newest first, paged backwards, with blockTime >= stop_time (to_end: all the way to the first
    signature). Returns (sigs, reached) where reached is False if max_pages (or stop_n signatures) came first."""
    out, before, pages = [], None, 0
    while pages < max_pages:
        page = cs.sigs(address, before, until)
        pages += 1
        if not page:
            return out, True
        for s in page:
            bt = s.get("blockTime")
            if to_end or (bt is not None and bt >= stop_time):
                out.append(s)
        if len(page) < 1000:
            return out, True
        last = page[-1].get("blockTime")
        if not to_end and last is not None and last < stop_time:
            return out, True
        if stop_n is not None and len(out) >= stop_n:
            return out, False
        before = page[-1]["signature"]
    return out, False


def in_window(sigs, a, b):
    """Successful signatures with a <= blockTime < b, oldest first (ties by signature)."""
    xs = [s for s in sigs if s.get("err") is None and s.get("blockTime") is not None and a <= s["blockTime"] < b]
    return sorted(xs, key=lambda s: (s["blockTime"], s["signature"]))


def coin_early(cs, mint, pool, t_c, t_run, creator):
    """Early buys of one runner (26.1.C): the pool's first EARLY_FIRST successful transactions plus up to EARLY_RUN in
    [max(t_c, t_run - 6 h), t_run). {wallet: {"sol", "buys"}}, dev wallets, counts. Raises HistoryTooLong, Stop, ProviderFail."""
    sg, reached = sigs_back(cs, pool, 0, to_end=True)
    if not reached:
        raise HistoryTooLong(pool[:6])
    ok = sorted((s for s in sg if s.get("err") is None and s.get("blockTime") is not None),
                key=lambda s: (s["blockTime"], s["signature"]))
    a = max(t_c, t_run - D.PRE_RUN_S)
    seen = {s["signature"]: s for s in ok[:EARLY_FIRST]}
    seen.update({s["signature"]: s for s in [x for x in ok if a <= x["blockTime"] < t_run][:EARLY_RUN]})
    txs, missing = {}, 0
    for sig in sorted(seen, key=lambda g: (seen[g]["blockTime"], g)):
        t = cs.tx(sig)
        if t:
            txs[sig] = t
        else:
            missing += 1
    dev = {creator} if creator else set()
    if ok and ok[0]["signature"] in txs:
        dev.add(C.fee_payer(txs[ok[0]["signature"]]))        # fee payer of the pool's earliest transaction
    early = {}
    for t in txs.values():
        for s in C.parse_swaps(t):
            if s["mint"] == mint and s["side"] == "buy" and s["wallet"] not in dev:
                e = early.setdefault(s["wallet"], {"sol": 0.0, "buys": 0})
                e["sol"] += s["sol"]
                e["buys"] += 1
    return early, {x for x in dev if x}, {"tx_missing": missing, "txs": len(seen), "pool_sigs": len(sg)}


def update_history(cs, db, w, d0, today):
    """The wallet's swap history over [D0, now), cached and extended. Returns the stored row (dict)."""
    row = db.hist(w)
    if row and (row["day"] == today or row["status"] != "ok"):
        return row
    row = row or {"address": w, "day": today, "status": "ok", "n_sigs": 0, "n_ok": 0, "newest": None, "swaps": []}
    page_sigs, reached = [], True
    before = None
    pages = 0
    while True:
        pg = cs.sigs(w, before, row["newest"])
        pages += 1
        if not pg:
            break
        stop = False
        for s in pg:
            bt = s.get("blockTime")
            if bt is not None and bt < d0:
                stop = True
                break
            page_sigs.append(s)
        if stop or len(pg) < 1000:
            break
        if row["n_sigs"] + len(page_sigs) >= D.EXCHANGE_SIGS or pages >= HIST_PAGES:
            reached = False
            break
        before = pg[-1]["signature"]
    n_sigs = row["n_sigs"] + len(page_sigs)
    ok = sorted((s for s in page_sigs if s.get("err") is None), key=lambda s: (s.get("blockTime") or 0, s["signature"]))
    if n_sigs >= D.EXCHANGE_SIGS:
        row.update(status="exchange", n_sigs=n_sigs, day=today)
    elif not reached or row["n_ok"] + len(ok) > HIST_TX_CAP:
        row.update(status="too_active", n_sigs=n_sigs, day=today)
    else:
        swaps = list(row["swaps"])
        for s in ok:
            t = cs.tx(s["signature"])
            if t:
                swaps += C.parse_swaps(t, {w})
        row.update(n_sigs=n_sigs, n_ok=row["n_ok"] + len(ok), swaps=swaps, day=today)
        if page_sigs:
            row["newest"] = page_sigs[0]["signature"]
    db.put_hist(row)
    return row


# ---- ledger ------------------------------------------------------------------------------------------------------------------

FINAL = ("no_candles", "not_runner", "done", "dropped_coin_cap", "dropped_history", "dropped_fail")
KNOWN_RUNNERS = ("done", "dropped_coin_cap", "dropped_history", "dropped_fail", "failed_once")   # runners already settled or waiting a retry


class Ledger:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.c = sqlite3.connect(str(path), timeout=30)
        self.c.executescript("""
            CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS coins(key TEXT PRIMARY KEY, day TEXT, status TEXT, t_run REAL, units INT, note TEXT);
            CREATE TABLE IF NOT EXISTS early(mint TEXT, wallet TEXT, sol REAL, buys INT, PRIMARY KEY(mint, wallet));
            CREATE TABLE IF NOT EXISTS devs(wallet TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS hist(address TEXT PRIMARY KEY, day TEXT, status TEXT, n_sigs INT, n_ok INT, newest TEXT, swaps TEXT);
            CREATE TABLE IF NOT EXISTS qualified(address TEXT PRIMARY KEY, first_day TEXT);
        """)
        self.c.commit()

    def meta(self, k, v=None):
        if v is not None:
            self.c.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, json.dumps(v)))
            self.c.commit()
            return v
        r = self.c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else None

    def status(self, key):
        r = self.c.execute("SELECT status FROM coins WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def set_coin(self, key, day, status, t_run=None, units=0, note=""):
        self.c.execute("INSERT OR REPLACE INTO coins VALUES (?,?,?,?,?,?)", (key, day, status, t_run, units, note))
        self.c.commit()

    def commit_coin(self, key, day, t_run, units, early, dev, note):
        """One coin's early buys and its status in one transaction: nothing partial enters the ledger."""
        mint = key.split(":", 1)[1]
        with self.c:
            self.c.execute("DELETE FROM early WHERE mint=?", (mint,))
            self.c.executemany("INSERT INTO early VALUES (?,?,?,?)", [(mint, w, e["sol"], e["buys"]) for w, e in early.items()])
            self.c.executemany("INSERT OR IGNORE INTO devs VALUES (?)", [(x,) for x in dev])
            self.c.execute("INSERT OR REPLACE INTO coins VALUES (?,?,?,?,?,?)", (key, day, "done", t_run, units, note))

    def hist(self, w):
        r = self.c.execute("SELECT address,day,status,n_sigs,n_ok,newest,swaps FROM hist WHERE address=?", (w,)).fetchone()
        if not r:
            return None
        return {"address": r[0], "day": r[1], "status": r[2], "n_sigs": r[3], "n_ok": r[4], "newest": r[5], "swaps": json.loads(r[6])}

    def put_hist(self, h):
        self.c.execute("INSERT OR REPLACE INTO hist VALUES (?,?,?,?,?,?,?)",
                       (h["address"], h["day"], h["status"], h["n_sigs"], h["n_ok"], h["newest"], json.dumps(h["swaps"])))
        self.c.commit()

    def early_table(self):
        """{wallet: {"runners": set(mints), "sol", "buys"}} without dev wallets (exclusion 1, for every runner)."""
        devs = {r[0] for r in self.c.execute("SELECT wallet FROM devs")}
        out = {}
        for mint, w, sol, buys in self.c.execute("SELECT mint,wallet,sol,buys FROM early"):
            if w in devs:
                continue
            e = out.setdefault(w, {"runners": set(), "sol": 0.0, "buys": 0})
            e["runners"].add(mint)
            e["sol"] += sol
            e["buys"] += buys
        return out

    def first_day(self, w, day):
        self.c.execute("INSERT OR IGNORE INTO qualified VALUES (?,?)", (w, day))
        self.c.commit()
        return self.c.execute("SELECT first_day FROM qualified WHERE address=?", (w,)).fetchone()[0]


# ---- the day -------------------------------------------------------------------------------------------------------------------

def sha_order(items, key=lambda x: x):
    return sorted(items, key=lambda x: hashlib.sha256(key(x).encode()).hexdigest())


def first_sightings(raw):
    """({key: first line} for Solana coins, D0 = earliest ts) from the desk file's bytes."""
    first, d0 = {}, None
    for ln in raw.decode("utf-8", "replace").splitlines():
        try:
            d = json.loads(ln)
            ts = float(d["ts"])
        except (ValueError, KeyError, TypeError):
            continue
        d0 = ts if d0 is None else min(d0, ts)
        if d.get("chain") == "solana" and (d["key"] not in first or ts < first[d["key"]]["ts"]):
            first[d["key"]] = d
    return first, d0


def day_bounds(day):
    t = datetime.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).timestamp()
    return t, t + DAY


def day_coins(first, day):
    """26.A item 1: coins whose 24 h window ended on `day` (UTC), with a pool and a price."""
    a, b = day_bounds(day)
    return {k: d for k, d in first.items() if a <= d["ts"] + DAY < b and d.get("pool") and d.get("px")}


def candidate_wallets(early, top_n=D.TOP_VOLUME):
    """Exclusion 5 and the 5-runner bar (26.A): (wallets with at least 5 distinct runners after the top-100 exclusion, top set)."""
    top = D.top_volume({w: e["sol"] for w, e in early.items()}, top_n)
    return sorted(w for w, e in early.items() if w not in top and len(e["runners"]) >= D.MIN_RUNNERS), top


class SFetch(D.Fetch):
    """discover.Fetch for candles and RugCheck only (no Helius); GeckoTerminal at most GT_PER_MIN a minute, short retries."""

    def __init__(self, cache, http=C.http_json, sleep=time.sleep):
        super().__init__(None, cache, t19=10 ** 12, http=http, sleep=sleep)
        self.gt = C.Pacer(GT_PER_MIN, 60.0, sleep=sleep)

    def _http_retry(self, url, pacer, host):
        err = None
        for i in range(3):
            pacer.wait()
            try:
                return self.http(url), None
            except RuntimeError as e:
                err = str(e)
                self.sleep(30 * (i + 1))
        return None, err


def run_day(day, ledger, cs, fx, meter, raw_desk, log=print, now=None):
    """One scan day (26.A to 26.D). Returns the summary dict. Raises nothing for caps or provider trouble: they end the run."""
    now = time.time() if now is None else now
    first, d0 = first_sightings(raw_desk)
    if ledger.meta("d0") is None:
        ledger.meta("d0", d0)
    d0 = ledger.meta("d0")
    uni = day_coins(first, day)
    s = {"day": day, "d0": d0, "coins": len(uni), "no_candles": 0, "candle_failed": 0, "runners": 0, "done": 0,
         "dropped_coin_cap": 0, "dropped_history": 0, "dropped_fail": 0, "skipped_cap": 0, "skipped_provider": 0,
         "provider_stop": False, "tx_missing": 0, "early_buyers_added": 0, "stopped": None}
    order = sha_order(list(uni), key=lambda k: k.split(":", 1)[1])
    # phase 1: candles (GeckoTerminal, no request units)
    meter.phase = "phase1"
    runners, gt_fail = [], 0
    for n, k in enumerate(order):
        st = ledger.status(k)
        if st in FINAL and st not in KNOWN_RUNNERS:
            if st == "no_candles":
                s["no_candles"] += 1
            continue
        if st in KNOWN_RUNNERS:                  # kept in the list so a rerun picks the same 20
            runners.append((k, uni[k], ledger.c.execute("SELECT t_run FROM coins WHERE key=?", (k,)).fetchone()[0]))
            continue
        if gt_fail >= 5:
            s["candle_failed"] += 1
            continue
        d = uni[k]
        c = fx.candles(d["pool"], d["ts"])
        if "error" in c:
            gt_fail += 1
            s["candle_failed"] += 1
            continue
        gt_fail = 0
        if not c.get("bars"):
            ledger.set_coin(k, day, "no_candles")
            s["no_candles"] += 1
            continue
        hit, t_run = D.runner(c["bars"], d["ts"], float(d["px"]), 10 ** 12)
        if not hit:
            ledger.set_coin(k, day, "not_runner")
            continue
        runners.append((k, d, t_run))
        if st is None:
            ledger.set_coin(k, day, "runner", t_run)
    s["runners"] = len(runners)
    s["skipped_runner_limit"] = max(0, len(runners) - MAX_RUNNERS)
    runners = runners[:MAX_RUNNERS]                       # 26.1.C item 3: SHA-256(mint) order, the rest counted
    log("phase 1: %d coins, %d runners (%d processed)" % (len(uni), s["runners"], len(runners)))
    # phase 2: early buyers of the runners
    meter.phase = "phase2"
    stop = None
    todo = [(k, d, t, day, False) for k, d, t in runners if ledger.status(k) == "runner"]
    s["done"] = sum(ledger.status(k) == "done" for k, _, _ in runners)
    # 26.1b.C: runners that failed once on an earlier day are retried once, after today's own, outside the 20
    for k, t, cday in sorted(ledger.c.execute("SELECT key,t_run,day FROM coins WHERE status='failed_once' AND day<?", (day,)).fetchall(),
                             key=lambda r: hashlib.sha256(r[0].split(":", 1)[1].encode()).hexdigest()):
        if k in first:
            todo.append((k, first[k], t, cday, True))
    s.update(failed_once=0, retried=0, retry_recovered=0, retry_dropped=0, dropped_history_list=[])
    for i, (k, d, t_run, cday, retry) in enumerate(todo):
        if stop:
            break
        mint = k.split(":", 1)[1]
        t_c = d["ts"] - 3600.0 * float((d.get("features") or {}).get("age_h") or 0)
        meter.coin_used = 0
        try:
            creator = fx.creator(mint)
            s["creator_missing"] = s.get("creator_missing", 0) + (creator is None)
            early, dev, info = coin_early(cs, mint, d["pool"], t_c, t_run, creator)
        except CoinCap:
            ledger.set_coin(k, cday, "dropped_coin_cap", t_run, meter.coin_used)
            s["dropped_coin_cap"] += 1
            s["retried"] += retry
        except HistoryTooLong:
            ledger.set_coin(k, cday, "dropped_history", t_run, meter.coin_used)
            s["dropped_history"] += 1
            s["dropped_history_list"].append({"mint": mint, "pool": d["pool"]})
            s["retried"] += retry
        except ProviderFail as e:
            s["retried"] += retry
            if retry:                                # second failure: dropped for good
                ledger.set_coin(k, cday, "dropped_fail", t_run, meter.coin_used, str(e)[:120])
                s["dropped_fail"] += 1
                s["retry_dropped"] += 1
            else:
                ledger.set_coin(k, cday, "failed_once", t_run, meter.coin_used, str(e)[:120])
                s["failed_once"] += 1
        except Stop as e:
            stop = e
            what = "skipped_provider" if isinstance(e, ProviderStop) else "skipped_clock" if isinstance(e, ClockStop) else "skipped_cap"
            s[what] = s.get(what, 0) + len(todo) - i
        else:
            ledger.commit_coin(k, cday, t_run, meter.coin_used, early, dev, json.dumps(info))
            s["done"] += 1
            s["retried"] += retry
            s["retry_recovered"] += retry
            s["tx_missing"] += info["tx_missing"]
            s["early_buyers_added"] += len(early)
        finally:
            meter.coin_used = None
        if isinstance(stop, PhaseCap):
            stop = None           # phase 2 is over; phase 3 uses the rest of the day
            s["phase2_capped"] = True
            break
        if i % 5 == 0:
            log("phase 2: %d of %d coins, %d CU" % (i + 1, len(todo), meter.used))
    if isinstance(stop, ProviderStop):
        s["provider_stop"] = True
    s["stopped"] = type(stop).__name__ if stop else None
    # phase 3: candidate histories
    early = ledger.early_table()
    cands, top = candidate_wallets(early)
    s.update(early_wallets=len(early), excluded_top_volume=len(top), wallets_5_runners=len(cands), histories_read=0,
             wallets_skipped_cap=0, excluded=defaultdict(int))
    meter.phase = "phase3"
    rows = []
    ordered = sha_order(cands)
    s["wallets_skipped_limit"] = max(0, len(ordered) - MAX_WALLETS)
    for j, w in enumerate(ordered[:MAX_WALLETS]):
        h = ledger.hist(w)
        if not stop:
            try:
                s["histories_read"] += not (h and h["day"] == day)
                h = update_history(cs, ledger, w, d0, day)
            except Stop as e:
                stop = e
                s["stopped"] = type(e).__name__
                s["provider_stop"] = isinstance(e, ProviderStop)
            except ProviderFail:
                s["excluded"]["history_failed"] += 1
                continue
        if h is None:
            s["wallets_skipped_cap"] += 1
            continue
        if h["status"] in ("exchange", "too_active"):
            why, st = h["status"], None
        else:
            st = D.wallet_stats(h["swaps"], d0, now)
            why = D.bot_reason(st, h["n_sigs"])
        if why:
            s["excluded"][why] += 1
            continue
        e = early[w]
        if st["realized_sol"] <= 0:
            s["excluded"]["not_profitable"] += 1
            continue
        rows.append(dict(st, address=w, runners=len(e["runners"]), early_buys=e["buys"], early_sol=round(e["sol"], 6),
                         runner_mints=sorted(e["runners"]), history_day=h["day"], first_day=ledger.first_day(w, day)))
    rows.sort(key=lambda r: (-r["runners"], -r["realized_sol"], r["address"]))
    s["candidates"] = len(rows)
    s["excluded"] = dict(s["excluded"])
    s["runner_spread"] = dict(sorted(_spread(early).items()))
    s["ledger_runners"] = ledger.c.execute("SELECT COUNT(*) FROM coins WHERE status='done'").fetchone()[0]
    s["meter"] = meter.report()
    s["rpc_errors"] = dict(cs.rpc_errors)
    return s, rows


def _spread(early):
    out = defaultdict(int)
    for e in early.values():
        out[str(len(e["runners"]))] += 1
    return out


def write_outputs(home, day, summary, rows):
    home = Path(home)
    C.atomic_write(home / ("candidates-%s.jsonl" % day), "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    C.atomic_write(home / ("summary-%s.json" % day), C.mask(json.dumps(summary, indent=1, sort_keys=True, default=str)) + "\n")


# ---- lock and main ------------------------------------------------------------------------------------------------------------

class Lock:
    """One run at a time: an OS byte lock on scan.lock, released by the OS if the process dies."""

    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.f = open(path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.f.close()
            raise SystemExit("another scan run holds %s" % path)

    def release(self):
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.f.close()


def proc_start(pid):
    """The start time of a live process as an integer (Windows FILETIME), or None if there is no such live process.
    Stdlib only (ctypes OpenProcess / GetProcessTimes); elsewhere /proc."""
    if os.name != "nt":
        try:
            return int(Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[19])
        except (OSError, ValueError, IndexError):
            return None
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.OpenProcess(0x1000, False, int(pid))            # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        code = wintypes.DWORD()
        t = [wintypes.FILETIME() for _ in range(4)]
        if not k.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:   # 259 = STILL_ACTIVE
            return None
        if not k.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
            return None
        return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
    finally:
        k.CloseHandle(h)


class AlchemyBusy(SystemExit):
    def __init__(self, msg, holder=None):
        super().__init__(msg)
        self.holder = holder


class AlchemyLock:
    """26.1c.E: no call unless this file is ours. Shared format, one JSON object: pid (int), start (the GetProcessTimes creation
    FILETIME of that pid, int), user (str), taken_utc (when the lock was taken). A holder alive with the same start time means
    'busy'; an unreadable or half-written file younger than LOCK_YOUNG s by mtime is also 'busy' (its writer may be mid-write);
    anything else is stale and is replaced (and logged). Only a process that also uses the file is seen."""

    def __init__(self, path, log=print, pid=None, start_of=proc_start, user="S1 scan", clock=time.time):
        self.path, self.log, self.start_of = Path(path), log, start_of
        self.pid = os.getpid() if pid is None else pid
        self.holder = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(3):
            start = start_of(self.pid)
            body = json.dumps({"pid": self.pid, "start": start, "user": user,
                               "taken_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))})
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    rec = json.loads(self.path.read_text(encoding="utf-8"))
                    if not (isinstance(rec, dict) and type(rec.get("pid")) is int and type(rec.get("start")) is int):
                        raise ValueError("not the shared format")
                    live = start_of(rec["pid"]) == rec["start"]
                except FileNotFoundError:
                    continue                                       # released meanwhile: try again
                except (OSError, ValueError):
                    try:
                        age = clock() - self.path.stat().st_mtime
                    except FileNotFoundError:
                        continue
                    rec = {"unreadable": True, "age_s": round(age, 1)}
                    if age < LOCK_YOUNG:
                        self.holder = rec
                        raise AlchemyBusy("alchemy_busy: %s is unreadable and %.1f s old (may be mid-write)" % (self.path, age), rec)
                    live = False
                if live:
                    self.holder = rec
                    raise AlchemyBusy("alchemy_busy: %s is held by pid %s (%s, taken %s)" % (
                        self.path, rec.get("pid"), rec.get("user"), rec.get("taken_utc")), rec)
                self.log("alchemy.lock stale (holder %s), replaced" % json.dumps(rec))
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(body)
            self.body = body
            return
        raise AlchemyBusy("alchemy_busy: could not take %s" % self.path)

    def release(self):
        try:
            if self.path.read_text(encoding="utf-8") == self.body:      # never remove someone else's file
                self.path.unlink()
        except OSError:
            pass


def yesterday(now=None):
    now = time.time() if now is None else now
    return time.strftime("%Y-%m-%d", time.gmtime(now - DAY))


def main(argv=None):
    from desk import memeseasons
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "status"])
    ap.add_argument("--day")
    ap.add_argument("--dry", action="store_true", help="write to dryrun/ with its own ledger (26.E item 2)")
    ap.add_argument("--stop-by", help="UTC time YYYY-MM-DDTHH:MM:SSZ after which no call is sent (the day ends cleanly)")
    a = ap.parse_args(argv)
    home = ROOT / "dryrun" if a.dry else ROOT
    lock = Lock(ROOT / "scan.lock")
    try:
        day = a.day or yesterday()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", day) or day_bounds(day)[1] > time.time():
            raise SystemExit("bad or unfinished day %s" % day)
        led = Ledger(home / "scan.db")
        if a.cmd == "status":
            print(json.dumps(led.c.execute("SELECT status, COUNT(*) FROM coins GROUP BY status").fetchall()))
            return
        logf = home / "scan.log"

        def log(m):
            line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()), C.mask(m))
            print(line, flush=True)
            with open(logf, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        bud = load_budget(dry=a.dry)
        meter = Meter(bud["day_cap"], bud["phase2_cap"], bud["coin_cap"])
        try:
            akey = AlchemyLock(ALCHEMY_LOCK, log)
        except AlchemyBusy as e:
            log(str(e))
            out = home / ("summary-%s.json" % day)
            if not out.exists():                  # never overwrite a real summary with a busy note
                C.atomic_write(out, json.dumps({"day": day, "alchemy_busy": True, "holder": e.holder}, indent=1, default=str) + "\n")
            raise SystemExit(3)
        try:
            stop_by = None
            if a.stop_by:
                stop_by = datetime.datetime.strptime(a.stop_by, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
            cs = Rpc(load_url(), meter, {"getSignaturesForAddress": bud["cu_sig"], "getTransaction": bud["cu_tx"]}, rps=bud["rps"],
                     errors=home / "errors.jsonl", stop_by=stop_by)
            fx = SFetch(home / "cache")
            s, rows = run_day(day, led, cs, fx, meter, memeseasons.read_shared(DESK_FILE), log)
        finally:
            akey.release()
        s["budget"] = bud
        s["attempts"] = cs.attempts
        s["errors_log"] = dict(cs.err_lines)
        s["rate_429"] = cs.rate_report()
        s["stop_by"] = a.stop_by
        write_outputs(home, day, s, rows)
        log("day %s: %d CU, %d coins, %d runners, %d candidates, stopped=%s" % (
            day, meter.used, s["coins"], s["runners"], s["candidates"], s["stopped"]))
    finally:
        lock.release()


if __name__ == "__main__":
    main()
