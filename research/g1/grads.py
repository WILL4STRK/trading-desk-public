"""G1 step 0: a 24-hour, read-only count of pump.fun graduations and how late the desk's DexScreener feed first lists each.

No Helius key (not the C1 key, not the research key): the PUBLIC Solana RPC only. No wallet, no order path, no desk write.

  watch   Poll getSignaturesForAddress on pump.fun's migration account (MIGRATOR, present in every Migrate / MigrateV2
          transaction) every POLL_S, read each new successful transaction once (getTransaction), and append one line per
          graduation to <out>/grads.jsonl: {sig, slot, t_chain (block time), t_seen, mint, ix}. Stops after --hours.
          A pump.fun program log "Instruction: Migrate" or "Instruction: MigrateV2" makes it a graduation; the mint is the
          non-WSOL mint in the transaction's token balances. One line per mint (a failed retry has err set and is never
          read; a second success for one mint is not written again).
  report  Join grads.jsonl with the desk's discoveries.jsonl (read only): graduations per UTC hour, and per graduation the
          desk's first listing of that mint (any feed) relative to the graduation: before it (seen on the curve), after it
          (the lag), or not within the window.

Gaps: every poll that fails is logged in <out>/watch.log; a page of 1000 signatures with no `until` hit means some may be
missed, and that is logged too ("overflow").
"""
import argparse
import json
import statistics
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

RPC = "https://api.mainnet-beta.solana.com"
PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
MIGRATOR = "39azUYFWPz3VHgKCf3VChUwbpURdCHRxjWVowf5jUJjg"
WSOL = "So11111111111111111111111111111111111111112"
POLL_S = 30
PACE_S = 1.2                   # at most ~0.8 public RPC calls a second
OUT = Path(r"C:\Trading\research\g1")
DISCOVERIES = Path(r"C:\Users\Willr\trading-desk\data\accounts\meme\discoveries.jsonl")


class Rpc:
    def __init__(self, url=RPC, post=None, sleep=time.sleep, clock=time.time):
        self.url, self.sleep, self.clock, self.last = url, sleep, clock, 0.0
        self.post = post or self._post

    def _post(self, body):
        req = urllib.request.Request(self.url, json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "User-Agent": "research-client"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)

    def __call__(self, method, params, tries=6):
        err = None
        for i in range(tries):
            wait = PACE_S - (self.clock() - self.last)
            if wait > 0:
                self.sleep(wait)
            self.last = self.clock()
            try:
                r = self.post({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                if "error" in r:
                    raise RuntimeError(r["error"])
                return r["result"]
            except Exception as e:             # 429, a timeout, a node error: back off and try again
                err = e
                self.sleep(min(60, 3 * 2 ** i))
        raise RuntimeError("%s failed: %s" % (method, err))


def graduation(tx):
    """(mint, which instruction) when tx is a successful pump.fun Migrate / MigrateV2, else None."""
    if not tx or (tx.get("meta") or {}).get("err") is not None:
        return None
    logs = tx["meta"].get("logMessages") or []
    ix, depth_pump = None, False
    for ln in logs:
        if ln.startswith("Program %s invoke" % PUMP):
            depth_pump = True
        elif ln.startswith("Program ") and " invoke " in ln:
            depth_pump = False
        elif depth_pump and ln in ("Program log: Instruction: Migrate", "Program log: Instruction: MigrateV2"):
            ix = ln.rsplit(" ", 1)[1]
    if not ix:
        return None
    mints = {b.get("mint") for k in ("preTokenBalances", "postTokenBalances") for b in tx["meta"].get(k) or []} - {WSOL, None}
    if len(mints) != 1:
        return None
    return mints.pop(), ix


def watch(out, hours, rpc=None, clock=time.time, sleep=time.sleep):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    rpc = rpc or Rpc()
    gpath, lpath = out / "grads.jsonl", out / "watch.log"

    def log(msg):
        with open(lpath, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"), msg))
    known = set()
    if gpath.exists():
        known = {json.loads(l)["mint"] for l in gpath.read_text(encoding="utf-8").splitlines() if l.strip()}
    end, until = clock() + hours * 3600, None
    log("watch start: %g h, %d mints already known" % (hours, len(known)))
    while clock() < end:
        try:
            page = rpc("getSignaturesForAddress", [MIGRATOR, dict({"limit": 1000}, **({"until": until} if until else {}))])
        except RuntimeError as e:
            log("poll failed: %s" % e)
            sleep(POLL_S)
            continue
        if page:
            if until is None:
                log("first poll: starting after %s (block %s)" % (page[0]["signature"][:8], page[0].get("blockTime")))
                until = page[0]["signature"]               # count only what lands after the start
                sleep(POLL_S)
                continue
            if len(page) == 1000:
                log("overflow: 1000 new signatures in one poll, older ones may be missed")
            until = page[0]["signature"]
            for s in reversed(page):                       # oldest first
                if s.get("err") is not None:
                    continue
                try:
                    tx = rpc("getTransaction", [s["signature"], {"encoding": "json", "maxSupportedTransactionVersion": 1,
                                                                 "commitment": "confirmed"}])
                except RuntimeError as e:
                    log("read failed %s: %s" % (s["signature"][:8], e))
                    continue
                g = graduation(tx)
                if g and g[0] not in known:
                    known.add(g[0])
                    row = {"sig": s["signature"], "slot": s.get("slot"), "t_chain": tx.get("blockTime"),
                           "t_seen": round(clock(), 3), "mint": g[0], "ix": g[1]}
                    with open(gpath, "a", encoding="utf-8") as f:
                        f.write(json.dumps(row) + "\n")
        sleep(POLL_S)
    log("watch end: %d mints" % len(known))


def first_listed(discoveries_path):
    """mint -> the desk's first discoveries.jsonl time (any feed), Solana only. Read only, through the desk's share-safe
    reader (a handle that shares delete, closed at once), never open() on the live file."""
    from desk.memeseasons import read_shared
    first = {}
    for ln in read_shared(discoveries_path).decode("utf-8", errors="replace").splitlines():
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict):
            k = r.get("key") or ""
            if k.startswith("solana:") and isinstance(r.get("ts"), (int, float)):
                m = k.split(":", 1)[1]
                first[m] = min(first.get(m, r["ts"]), r["ts"])
    return first


def report(grads, first, t_end):
    hrs = {}
    for g in grads:
        h = datetime.fromtimestamp(g["t_chain"], timezone.utc).strftime("%m-%d %H:00")
        hrs[h] = hrs.get(h, 0) + 1
    before = [g for g in grads if g["mint"] in first and first[g["mint"]] <= g["t_chain"]]
    after = [first[g["mint"]] - g["t_chain"] for g in grads if g["mint"] in first and first[g["mint"]] > g["t_chain"]]
    never = [g for g in grads if g["mint"] not in first]
    n = len(grads)
    span_h = (max(g["t_chain"] for g in grads) - min(g["t_chain"] for g in grads)) / 3600 if n > 1 else 0
    L = ["# G1 step 0: pump.fun graduations and the desk's DexScreener feed", "",
         "Read-only. Graduations from the public Solana RPC (pump.fun Migrate / MigrateV2), desk listings from "
         "discoveries.jsonl (first row for the mint, any feed). Report made %s UTC." % datetime.fromtimestamp(
             t_end, timezone.utc).strftime("%Y-%m-%d %H:%M"), "",
         "- Graduations: **%d** over %.1f h (%.1f an hour)" % (n, span_h, n / span_h if span_h else 0),
         "- Listed by the desk **before** graduating (on the curve): %d (%.0f%%)" % (len(before), 100 * len(before) / n if n else 0),
         "- Listed **after** graduating: %d (%.0f%%)%s" % (len(after), 100 * len(after) / n if n else 0, (
             ": lag median %.1f min, p90 %.1f min, max %.1f min" % (
                 statistics.median(after) / 60, sorted(after)[int(0.9 * (len(after) - 1))] / 60, max(after) / 60)) if after else ""),
         "- **Never** listed by the report time: %d (%.0f%%)" % (len(never), 100 * len(never) / n if n else 0), "",
         "## Graduations per UTC hour", "", "| hour | graduations |", "|---|---|"]
    L += ["| %s | %d |" % (h, c) for h, c in sorted(hrs.items())]
    if after:
        bins = ((0, 60), (60, 300), (300, 900), (900, 3600), (3600, float("inf")))
        L += ["", "## Lag after graduation, for those listed after", "", "| lag | count |", "|---|---|"]
        for lo, hi in bins:
            L.append("| %s to %s | %d |" % ("%d s" % lo, "∞" if hi == float("inf") else "%d s" % hi,
                                           sum(lo <= x < hi for x in after)))
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("watch")
    w.add_argument("--hours", type=float, default=24.0)
    w.add_argument("--out", default=str(OUT))
    r = sub.add_parser("report")
    r.add_argument("--out", default=str(OUT))
    r.add_argument("--discoveries", default=str(DISCOVERIES))
    a = ap.parse_args(argv)
    if a.cmd == "watch":
        watch(a.out, a.hours)
    else:
        g = [json.loads(l) for l in (Path(a.out) / "grads.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        text = report(g, first_listed(a.discoveries), time.time())
        (Path(a.out) / "REPORT.md").write_text(text, encoding="utf-8")
        print(text)


if __name__ == "__main__":
    main()
