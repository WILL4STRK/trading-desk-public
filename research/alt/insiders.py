"""Section I: insider cluster buying from the SEC Insider Transactions Data Sets. Rules: PREREG.md.
  python -m research.alt.insiders download   needs env SEC_USER_AGENT (your contact); fetches the quarterly zips
  python -m research.alt.insiders            reads DATA/sec/insiders/*.zip and writes DATA/out/i.json, i_trades.csv
Tables used: SUBMISSION, REPORTINGOWNER, NONDERIV_TRANS."""
import csv
import datetime as dt
import io
import os
import re
import sys
import zipfile
from collections import defaultdict

from research.alt import common
from research.alt.events8k import Book

SPLIT = "2018-12-31"
PAGE = "https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets"


def download():
    agent = os.environ.get("SEC_USER_AGENT")
    if not agent:
        sys.exit("SEC_USER_AGENT is not set. Set it to your own contact (name and email) before downloading from sec.gov.")
    page = common.fetch(PAGE, "sec/insiders/page.html", agent=agent).decode("utf-8", "replace")
    for link in sorted(set(re.findall(r'href="(/files/[^"]*_form345\.zip)"', page))):
        common.fetch("https://www.sec.gov" + link, "sec/insiders/" + link.rsplit("/", 1)[1], agent=agent)


def table(z, name):
    member = next(n for n in z.namelist() if n.upper() == name + ".TSV")
    return csv.DictReader(io.TextIOWrapper(z.open(member), encoding="utf-8", errors="replace", newline=""),
                          delimiter="\t", quoting=csv.QUOTE_NONE)


def day(text):
    for fmt in ("%d-%b-%Y", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(text.strip().title(), fmt).date().isoformat()
        except ValueError:
            pass


def is_buy(r):
    """Open-market purchase: code P, acquired, price > 0, common stock (non-derivative table)."""
    try:
        price = float(r["TRANS_PRICEPERSHARE"])
    except (KeyError, ValueError):
        return False
    return (r["TRANS_CODE"] == "P" and r["TRANS_ACQUIRED_DISP_CD"] == "A" and price > 0
            and "COMMON" in r["SECURITY_TITLE"].upper())


def purchases(z):
    """[(issuer cik, ticker, filing date, accession, owner ids)] for original Form 4 filings with a qualifying purchase."""
    sub = {r["ACCESSION_NUMBER"]: r for r in table(z, "SUBMISSION") if r["DOCUMENT_TYPE"] == "4"}
    bought = {r["ACCESSION_NUMBER"] for r in table(z, "NONDERIV_TRANS") if is_buy(r)} & sub.keys()
    owners = defaultdict(set)
    for r in table(z, "REPORTINGOWNER"):
        if r["ACCESSION_NUMBER"] in bought:
            owners[r["ACCESSION_NUMBER"]].add(r["RPTOWNERCIK"] or r["RPTOWNERNAME"])
    out = []
    for a in bought:
        d = day(sub[a]["FILING_DATE"])
        if d and owners[a]:
            out.append((sub[a]["ISSUERCIK"], sub[a]["ISSUERTRADINGSYMBOL"].strip().upper(), d, a, owners[a]))
    return out


def buyers(owner_sets):
    """Number of separate buyers: filings that share an owner, or were signed jointly, are one buyer."""
    parent = {}

    def root(x):
        while parent.setdefault(x, x) != x:
            x = parent[x]
        return x

    for owners in owner_sets:
        first, *rest = owners
        top = root(first)
        for o in rest:
            parent[root(o)] = top
    return sum(x == p for x, p in parent.items())


def signals(filings):
    """Filing dates, for one issuer, that lift separate buyers filed in the last 30 days from under 3 to 3 or more.
    filings: [(date, accession, owners)]. A day counts if 0 <= days back < 30."""
    filings, out, start = sorted(filings, key=lambda f: f[:2]), [], 0
    for i, (d, _, owners) in enumerate(filings):
        oldest = (dt.date.fromisoformat(d) - dt.timedelta(29)).isoformat()
        while filings[start][0] < oldest:
            start += 1
        before = {frozenset(f[2]) for f in filings[start:i]}
        if owners not in before and buyers(before) < 3 <= buyers(before | {frozenset(owners)}):
            out.append(d)
    return out


def main():
    zips = sorted(p for p in (common.DATA / "sec" / "insiders").glob("*.zip") if p.stat().st_size)
    if not zips:
        sys.exit("no zips in DATA/sec/insiders; run: python -m research.alt.insiders download")
    by_issuer, ticker_of = defaultdict(list), {}
    for p in zips:
        with zipfile.ZipFile(p) as z:
            for cik, sym, d, acc, owners in purchases(z):
                by_issuer[cik].append((d, acc, owners))
                ticker_of[cik] = sym                  # last seen symbol for the issuer
    spy, iwm, book = common.bars("SPY"), common.bars("IWM"), Book()
    for n, (cik, fs) in enumerate(sorted(by_issuer.items())):
        days = signals(fs)
        if not days:
            continue
        sym = ticker_of[cik].replace(".", "-")
        sym = None if sym in ("", "NONE", "N/A") else sym
        b = common.bars(sym) if sym else None
        for d in days:
            book.add("I", cik, sym, d, b, d, 1, spy, iwm)
        if n % 500 == 499:
            print(n + 1, "issuers", len(book.trades), "trades", file=sys.stderr, flush=True)
    book.write("i", SPLIT)


if __name__ == "__main__":
    download() if sys.argv[1:] == ["download"] else main()
