"""S1 daily wallet-candidate scan on Chainstack (docs/MEME.md section 26). Research only: candidates, no order path, no Helius.

    python research/scan/scan.py run [--day YYYY-MM-DD] [--dry]     scan one UTC day (default: yesterday); --dry writes to dryrun/
    python research/scan/scan.py status

The rules are section 19.A's (research/copy/discover.py is reused). Chainstack: getSignaturesForAddress and getTransaction only,
at most 4 requests a second and 60,000 request units a day. The endpoint comes from C:\\Trading\\secrets\\chainstack.url and is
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
URL_FILE = C.SECRETS / "chainstack.url"
DESK_FILE = Path(os.environ.get("SCAN_DESK_FILE", r"C:\Users\Willr\trading-desk\data\accounts\meme\discoveries.jsonl"))

DAILY_CAP = 60_000          # 26.C request units a day
PHASE2_CAP = 45_000         # early buyers of runners; phase 3 (candidate histories) gets the rest
COIN_CAP = 6_000            # one coin in phase 2
RPS = 4
GT_PER_MIN = 6
WIN_TX_CAP = 2_000          # 26.A item 4
MAX_PAGES = 300
RETRY_WAIT = (1, 2, 4, 8)
FAIL_STOP = 3
ARCHIVE_SLOTS = 5000
RU = {"getSignaturesForAddress": 2, "getFirstAvailableBlock": 2, "getTransaction": 2}   # getTransaction: upper bound, see _book
DAY = 86400


class Stop(RuntimeError):
    """Base: the run or the current item ends."""


class DayCap(Stop):
    pass


class PhaseCap(Stop):
    pass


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


# ---- secrets and the Chainstack client -------------------------------------------------------------------------------------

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
        raise RuntimeError("HTTP %d" % e.code) from None
    except Exception as e:
        raise RuntimeError(type(e).__name__) from None


class Meter:
    """Request units by the docs' rules (26.C): calls and units per method (getTransaction at 1 and at 2 RU) and per phase."""

    def __init__(self, day_cap=DAILY_CAP, phase2_cap=PHASE2_CAP, coin_cap=COIN_CAP):
        self.day_cap, self.phase2_cap, self.coin_cap = day_cap, phase2_cap, coin_cap
        self.used = 0
        self.phase = "setup"
        self.by_phase = defaultdict(int)
        self.calls = defaultdict(int)
        self.units = defaultdict(int)
        self.tx_ru1 = 0
        self.tx_ru2 = 0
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

    def refund(self, method, n):
        self.used -= n
        self.by_phase[self.phase] -= n
        self.units[method] -= n
        if self.coin_used is not None:
            self.coin_used -= n

    def report(self):
        return {"units_total": self.used, "units_by_phase": dict(self.by_phase), "calls_by_method": dict(self.calls),
                "units_by_method": dict(self.units), "getTransaction_at_1_RU": self.tx_ru1, "getTransaction_at_2_RU": self.tx_ru2}


class Chainstack:
    """JSON-RPC reads at most RPS a second. Every request sent is booked; the URL is never raised or logged."""

    def __init__(self, url, meter, post=_post, rps=RPS, sleep=time.sleep, pace=None):
        self.url, self.m, self.post, self.sleep = url, meter, post, sleep
        self.pace = pace or C.Pacer(rps, 1.0, sleep=sleep)
        self.boundary = None          # firstAvailable + ARCHIVE_SLOTS; None = unknown, every getTransaction counts 2 RU
        self.fails = 0
        self.rpc_errors = defaultdict(int)   # definite node errors by text, for the report

    def rpc(self, method, params):
        cost = RU[method]
        err = None
        for i in range(len(RETRY_WAIT) + 1):
            self.m.check(cost)
            self.pace.wait()
            self.m.book(method, cost)
            try:
                r = self.post(self.url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            except RuntimeError as e:
                err = C.mask(e)
                self.rpc_errors["%s: %s" % (method, err)[:100]] += 1
            else:
                e = r.get("error") if isinstance(r, dict) else {"code": 0, "message": "bad reply"}
                if not e:
                    self.fails = 0
                    return self._settle(method, r.get("result"))
                code = e.get("code")
                err = C.mask("%s error %s: %s" % (method, code, e.get("message")))
                if code not in (429, -32429, -32005, -32603, -32000, 0):
                    self.fails = 0
                    raise RpcError(err)               # a definite answer (missing, unsupported): the caller decides
            if i < len(RETRY_WAIT):
                self.sleep(RETRY_WAIT[i])
        self.fails += 1
        if self.fails >= FAIL_STOP:
            raise ProviderStop("%d failed calls in a row (%s)" % (self.fails, err))
        raise ProviderFail(err)

    def _settle(self, method, res):
        if method == "getTransaction":
            slot = (res or {}).get("slot")
            if self.boundary is not None and slot is not None and slot >= self.boundary:
                self.m.refund(method, 1)
                self.m.tx_ru1 += 1
            else:
                self.m.tx_ru2 += 1
        return res

    def first_available(self):
        n = self.rpc("getFirstAvailableBlock", [])
        if isinstance(n, int):
            self.boundary = n + ARCHIVE_SLOTS
        return n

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

def sigs_back(cs, address, stop_time, to_end=False, until=None, max_pages=MAX_PAGES, stop_n=None):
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


def coin_early(cs, mint, pool, ws, creator):
    """Early buys of one runner (26.A): {wallet: {"sol", "buys"}}, dev wallets, counts. Raises HistoryTooLong, Stop, ProviderFail."""
    first_ws = min(a for a, _ in ws)
    seen, trunc, hist = {}, 0, {}
    for addr in (mint, pool):
        sg, reached = sigs_back(cs, addr, first_ws, to_end=(addr == mint))
        if not reached:
            raise HistoryTooLong(addr[:6])
        hist[addr] = sg
        for a, b in ws:
            w = in_window(sg, a, b)
            if len(w) > WIN_TX_CAP:
                trunc += 1
                w = w[:WIN_TX_CAP]
            for s in w:
                seen[s["signature"]] = s
    dev = {creator} if creator else set()
    ok = [s for s in hist[mint] if s.get("err") is None]
    if ok:
        oldest = min(ok, key=lambda s: (s.get("blockTime") or 0, s["signature"]))
        t0 = cs.tx(oldest["signature"])
        if t0:
            dev.add(C.fee_payer(t0))
    early, missing = {}, 0
    for sig in sorted(seen, key=lambda g: (seen[g]["blockTime"], g)):
        t = cs.tx(sig)
        if not t:
            missing += 1
            continue
        for s in C.parse_swaps(t):
            if s["mint"] == mint and s["side"] == "buy" and D.in_windows(s["ts"], ws) and s["wallet"] not in dev:
                e = early.setdefault(s["wallet"], {"sol": 0.0, "buys": 0})
                e["sol"] += s["sol"]
                e["buys"] += 1
    return early, {x for x in dev if x}, {"truncated_windows": trunc, "tx_missing": missing, "txs": len(seen)}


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
        if row["n_sigs"] + len(page_sigs) >= D.EXCHANGE_SIGS or pages >= MAX_PAGES:
            reached = False
            break
        before = pg[-1]["signature"]
    n_sigs = row["n_sigs"] + len(page_sigs)
    ok = sorted((s for s in page_sigs if s.get("err") is None), key=lambda s: (s.get("blockTime") or 0, s["signature"]))
    if n_sigs >= D.EXCHANGE_SIGS:
        row.update(status="exchange", n_sigs=n_sigs, day=today)
    elif not reached or row["n_ok"] + len(ok) > D.HIST_CAP:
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
         "provider_stop": False, "truncated_windows": 0, "tx_missing": 0, "early_buyers_added": 0, "stopped": None}
    order = sha_order(list(uni), key=lambda k: k.split(":", 1)[1])
    # phase 1: candles (GeckoTerminal, no request units)
    meter.phase = "phase1"
    runners, gt_fail = [], 0
    for n, k in enumerate(order):
        st = ledger.status(k)
        if st in FINAL and st != "done":
            if st == "no_candles":
                s["no_candles"] += 1
            continue
        if st == "done":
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
    log("phase 1: %d coins, %d runners" % (len(uni), len(runners)))
    # phase 2: early buyers of the runners
    meter.phase = "phase2"
    stop = None
    try:
        cs.first_available()
    except ProviderFail:
        pass                      # boundary unknown: every getTransaction is counted at 2 RU
    except Stop as e:
        stop = e
    todo = [(k, d, t) for k, d, t in runners if ledger.status(k) != "done"]
    s["done"] = len(runners) - len(todo)
    for i, (k, d, t_run) in enumerate(todo):
        if stop:
            break
        mint = k.split(":", 1)[1]
        ws = D.early_windows(d["ts"], (d.get("features") or {}).get("age_h"), t_run, 10 ** 12)
        meter.coin_used = 0
        try:
            creator = fx.creator(mint)
            s["creator_missing"] = s.get("creator_missing", 0) + (creator is None)
            early, dev, info = coin_early(cs, mint, d["pool"], ws, creator)
        except CoinCap:
            ledger.set_coin(k, day, "dropped_coin_cap", t_run, meter.coin_used)
            s["dropped_coin_cap"] += 1
        except HistoryTooLong:
            ledger.set_coin(k, day, "dropped_history", t_run, meter.coin_used)
            s["dropped_history"] += 1
        except ProviderFail as e:
            ledger.set_coin(k, day, "dropped_fail", t_run, meter.coin_used, str(e)[:120])
            s["dropped_fail"] += 1
        except Stop as e:
            stop = e
            s["skipped_cap" if not isinstance(e, ProviderStop) else "skipped_provider"] += len(todo) - i
        else:
            ledger.commit_coin(k, day, t_run, meter.coin_used, early, dev, json.dumps(info))
            s["done"] += 1
            s["truncated_windows"] += info["truncated_windows"]
            s["tx_missing"] += info["tx_missing"]
            s["early_buyers_added"] += len(early)
        finally:
            meter.coin_used = None
        if isinstance(stop, PhaseCap):
            stop = None           # phase 2 is over; phase 3 uses the rest of the day
            s["phase2_capped"] = True
            break
        if i % 5 == 0:
            log("phase 2: %d of %d coins, %d RU" % (i + 1, len(todo), meter.used))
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
    for j, w in enumerate(sha_order(cands)):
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


def yesterday(now=None):
    now = time.time() if now is None else now
    return time.strftime("%Y-%m-%d", time.gmtime(now - DAY))


def main(argv=None):
    from desk import memeseasons
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "status"])
    ap.add_argument("--day")
    ap.add_argument("--dry", action="store_true", help="write to dryrun/ with its own ledger (26.E item 2)")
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
        meter = Meter()
        cs = Chainstack(load_url(), meter)
        fx = SFetch(home / "cache")
        s, rows = run_day(day, led, cs, fx, meter, memeseasons.read_shared(DESK_FILE), log)
        write_outputs(home, day, s, rows)
        log("day %s: %d RU, %d coins, %d runners, %d candidates, stopped=%s" % (
            day, meter.used, s["coins"], s["runners"], s["candidates"], s["stopped"]))
    finally:
        lock.release()


if __name__ == "__main__":
    main()
