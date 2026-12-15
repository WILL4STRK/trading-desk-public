"""Section I: insider cluster buying from the SEC Insider Transactions Data Sets. Rules: PREREG.md.
  python -m research.alt.insiders download   needs env SEC_USER_AGENT (your contact); fetches the quarterly zips
  python -m research.alt.insiders            reads DATA/sec/insiders/*.zip and writes DATA/out/i.json, i_trades.csv
Zip layout (SUBMISSION, REPORTINGOWNER, NONDERIV_TRANS as TSV) and column names are from memory, unverified."""
import csv
import datetime as dt
import io
import os
import sys
import zipfile
from collections import defaultdict

from research.alt import common
from research.alt.events8k import Book

SPLIT = "2018-12-31"
# URL pattern from memory, unverified; www.sec.gov refuses clients without a declared contact.
URL = "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/{year}q{q}_form345.zip"


def download(first=2006, last=2026):
    agent = os.environ.get("SEC_USER_AGENT")
    if not agent:
        sys.exit("SEC_USER_AGENT is not set. Set it to your own contact (name and email) before downloading from sec.gov.")
    for y in range(first, last + 1):
        for q in range(1, 5):
            common.fetch(URL.format(year=y, q=q), f"sec/insiders/{y}q{q}_form345.zip", agent=agent, gap=0.2, missing_ok=True)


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


def signals(filings):
    """Filing dates, for one issuer, that lift distinct purchasing owners filed in the last 30 days from under 3 to 3+.
    filings: [(date, accession, owners)]. A day counts if 0 <= days back < 30."""
    filings, out = sorted(filings, key=lambda f: f[:2]), []
    for i, (d, _, owners) in enumerate(filings):
        t = dt.date.fromisoformat(d)
        before = set().union(*(o for f, _, o in filings[:i] if (t - dt.date.fromisoformat(f)).days < 30), set())
        if len(before) < 3 <= len(before | owners):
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
        sym = ticker_of[cik].replace(".", "-")
        sym = None if sym in ("", "NONE", "N/A") else sym
        b = common.bars(sym) if sym else None
        for d in signals(fs):
            book.add("I", cik, sym, d, b, d, 1, spy, iwm)
        if n % 500 == 499:
            print(n + 1, "issuers", len(book.trades), "trades", file=sys.stderr, flush=True)
    book.write("i", SPLIT)


if __name__ == "__main__":
    download() if sys.argv[1:] == ["download"] else main()
