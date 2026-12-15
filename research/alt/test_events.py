import datetime as dt
import io
import os
import unittest
import zipfile
from unittest import mock

import numpy as np

from research.alt import events8k, insiders


def weekdays(n, first="2016-05-02", jump_on=None):
    """Weekday bars from `first`; close 100, or 110 from date `jump_on` on. Open equals close."""
    d, days = dt.date.fromisoformat(first), []
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d.isoformat())
        d += dt.timedelta(1)
    c = np.array([110.0 if jump_on and x >= jump_on else 100.0 for x in days])
    return {"date": days, "open": c.copy(), "close": c.copy(), "raw_close": c.copy(), "dollars": np.full(n, 5e6)}


def entry(utc, b=None):
    """Entry date of an 8-K accepted at the UTC text, as event_return would find it."""
    b = b or weekdays(150)
    return events8k.common.event_return(b, b, events8k.entry_after(events8k.et(utc)), 20)["entry"]


class Timing(unittest.TestCase):
    def test_entry_around_the_open(self):
        # 2016-07-01 is a Friday, EDT: 09:30 ET = 13:30Z. Next weekday bar is Monday 07-04 in these synthetic bars.
        self.assertEqual(entry("2016-07-01T12:59:59Z"), "2016-07-01")      # 08:59 pre-open: that day's open
        self.assertEqual(entry("2016-07-01T13:29:59Z"), "2016-07-01")      # 09:29:59
        self.assertEqual(entry("2016-07-01T13:30:00Z"), "2016-07-04")      # 09:30:00 exactly: open already gone
        self.assertEqual(entry("2016-07-01T15:00:00Z"), "2016-07-04")      # in session
        self.assertEqual(entry("2016-07-01T21:00:00Z"), "2016-07-04")      # after close
        self.assertEqual(entry("2016-07-02T10:00:00Z"), "2016-07-04")      # Saturday morning
        self.assertEqual(entry("2016-07-02T20:00:00Z"), "2016-07-04")      # Saturday evening
        self.assertEqual(entry("2016-07-04T11:00:00Z"), "2016-07-04")      # Monday 07:00: that day's open
        self.assertEqual(entry("2016-01-04T14:30:00Z", weekdays(150, "2015-11-02")), "2016-01-05")   # EST 09:30

    def test_reaction_close_and_entry_never_look_ahead(self):
        b, spy = weekdays(150, jump_on="2016-07-07"), weekdays(150)         # stock +10% at Thursday 07-07 close
        for utc, react in (("2016-07-07T11:00:00Z", "2016-07-07"),          # 07:00 Thu, pre-open
                           ("2016-07-07T15:00:00Z", "2016-07-07"),          # in session
                           ("2016-07-07T19:59:59Z", "2016-07-07"),          # 15:59:59
                           ("2016-07-07T20:00:00Z", "2016-07-08"),          # 16:00:00: that close is not after
                           ("2016-07-07T22:00:00Z", "2016-07-08"),          # after close
                           ("2016-07-09T15:00:00Z", "2016-07-11")):         # Saturday
            r = events8k.reaction(b, spy, events8k.et(utc))
            self.assertEqual(r[0], react, utc)
            e = events8k.common.event_return(b, spy, r[0], 20)["entry"]
            self.assertGreater(e, r[0])                                      # entry is after the reaction close
            self.assertEqual(e, weekdays(150)["date"][weekdays(150)["date"].index(r[0]) + 1])
        self.assertAlmostEqual(events8k.reaction(b, spy, events8k.et("2016-07-07T22:00:00Z"))[1], 0.0)
        self.assertAlmostEqual(events8k.reaction(b, spy, events8k.et("2016-07-07T15:00:00Z"))[1], 0.10)   # base Wed close
        self.assertAlmostEqual(events8k.reaction(b, spy, events8k.et("2016-07-09T15:00:00Z"))[1], 0.0)    # base Fri close

    def test_no_bars_near_means_no_reaction(self):
        self.assertIsNone(events8k.reaction(weekdays(150), weekdays(150), events8k.et("2017-07-07T15:00:00Z")))


class Trades(unittest.TestCase):
    def setUp(self):
        self.b = weekdays(250)

    def test_overlap_is_skipped_and_later_event_taken(self):
        book = events8k.Book()
        for after in ("2016-07-06", "2016-07-11", "2016-07-14", "2016-08-30"):   # 2nd, 3rd inside the 20-day window
            book.add("K-bad", 1, "X", after, self.b, after, -1, self.b, self.b)
        self.assertEqual([t["entry"] for t in book.trades if t["hold"] == 20], ["2016-07-07", "2016-08-31"])
        self.assertEqual(book.drops[("K-bad", 20)]["overlap"], 2)
        self.assertEqual([t["entry"] for t in book.trades if t["hold"] == 60], ["2016-07-07"])   # 60-day window also blocks 08-31

    def test_no_price_and_small_reaction_are_counted(self):
        book = events8k.Book()
        book.add("K-bad", 1, None, "t", None, None, -1, self.b, self.b)
        book.add("K-earn", 1, "X", "t", self.b, "2016-07-06", None, self.b, self.b)
        self.assertEqual(book.drops[("K-bad", 20)]["no price"], 1)
        self.assertEqual(book.drops[("K-bad", 20)]["of which no ticker"], 1)
        self.assertEqual(book.drops[("K-earn", 60)]["small reaction"], 1)
        self.assertEqual(book.report("2021-12-31")["K-bad-20"]["no_price_share"], 1.0)
        self.assertTrue(book.report("2021-12-31")["K-bad-20"]["void"])

    def test_short_sign_and_cost(self):
        self.assertAlmostEqual(events8k.excess(-1, -0.10, 0.02, 0), 0.12)       # stock down 10, market up 2: short wins
        self.assertAlmostEqual(events8k.excess(1, 0.10, 0.02, 0), 0.08)
        self.assertAlmostEqual(events8k.excess(-1, -0.10, 0.02, 1), 0.12 - 0.005)   # 0.25% a side, both sides
        self.assertAlmostEqual(events8k.excess(1, 0.10, 0.02, 2), 0.08 - 0.01)
        down = dict(self.b, close=self.b["close"] * np.linspace(1, 0.5, 250), open=self.b["open"] * np.linspace(1, 0.5, 250))
        book = events8k.Book()
        book.add("K-bad", 1, "X", "t", down, "2016-07-06", -1, self.b, self.b)
        t = book.trades[0]
        self.assertLess(t["ret"], 0)
        self.assertGreater(events8k.excess(t["direction"], t["ret"], t["bench"], 1), 0)


class Insiders(unittest.TestCase):
    def test_cluster_counts_distinct_owners_only(self):
        f = lambda *rows: [(d, f"a{i}", set(o)) for i, (d, o) in enumerate(rows)]
        self.assertEqual(insiders.signals(f(("2020-01-01", "A"), ("2020-01-05", "A"), ("2020-01-09", "A"))), [])
        self.assertEqual(insiders.signals(f(("2020-01-01", "A"), ("2020-01-05", "A"), ("2020-01-09", "B"),
                                            ("2020-01-10", "C"), ("2020-01-12", "D"))), ["2020-01-10"])
        self.assertEqual(insiders.signals(f(("2020-01-01", "A"), ("2020-01-15", "B"), ("2020-01-30", "C"))), ["2020-01-30"])
        self.assertEqual(insiders.signals(f(("2020-01-01", "A"), ("2020-01-15", "B"), ("2020-01-31", "C"))), [])  # A is 30 days back
        self.assertEqual(insiders.signals(f(("2020-01-01", "A"), ("2020-01-02", "ABC"))), [])  # joint filers are one buyer
        self.assertEqual(insiders.signals(f(("2020-01-01", "ABC"), ("2020-01-02", "D"), ("2020-01-03", "E"))), ["2020-01-03"])

    def test_parser_on_a_synthetic_zip(self):
        def tsv(head, *rows):
            return "\n".join("\t".join(r) for r in (head,) + rows) + "\n"
        sub = tsv(("ACCESSION_NUMBER", "FILING_DATE", "DOCUMENT_TYPE", "ISSUERCIK", "ISSUERTRADINGSYMBOL"),
                  ("a1", "05-JAN-2020", "4", "10", "xyz"), ("a2", "06-JAN-2020", "4/A", "10", "xyz"),
                  ("a3", "07-JAN-2020", "4", "10", "xyz"), ("a4", "08-JAN-2020", "4", "10", "xyz"),
                  ("a5", "09-JAN-2020", "4", "10", "xyz"))
        own = tsv(("ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNERNAME"), ("a1", "1", "x"), ("a1", "2", "y"),
                  ("a2", "3", "z"), ("a3", "4", "w"), ("a4", "5", "v"), ("a5", "6", "u"))
        head = ("ACCESSION_NUMBER", "SECURITY_TITLE", "TRANS_CODE", "TRANS_ACQUIRED_DISP_CD", "TRANS_PRICEPERSHARE")
        tr = tsv(head, ("a1", "Common Stock", "P", "A", "12.5"), ("a2", "Common Stock", "P", "A", "12.5"),
                 ("a3", "Common Stock", "S", "D", "12.5"), ("a4", "Common Stock", "P", "A", "0"),
                 ("a5", "Warrant", "P", "A", "1.0"))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, text in (("SUBMISSION.tsv", sub), ("REPORTINGOWNER.tsv", own), ("NONDERIV_TRANS.tsv", tr)):
                z.writestr(name, text)
        with zipfile.ZipFile(buf) as z:
            self.assertEqual(insiders.purchases(z), [("10", "XYZ", "2020-01-05", "a1", {"1", "2"})])

    def test_download_refuses_without_contact(self):
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop("SEC_USER_AGENT", None)
            with mock.patch.object(insiders.common, "fetch") as fetch, self.assertRaises(SystemExit):
                insiders.download()
            fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
