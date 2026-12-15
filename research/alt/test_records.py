"""No network. Run: python -m unittest research.alt.test_records"""
import unittest
from unittest import mock

from research.alt import news, records


class Names(unittest.TestCase):
    def test_key_strips_corporate_words_and_symbols(self):
        self.assertEqual(records.key("The Boeing Company"), ("boeing",))
        self.assertEqual(records.key("Merck & Co."), ("merck",))
        self.assertEqual(records.key("Hartford (The)"), ("hartford",))
        self.assertEqual(records.key("Polaris Industries Inc., of Medina, Minn."), ("polaris", "industries"))
        self.assertEqual(records.key("Johnson & Johnson"), ("johnson", "and", "johnson"))

    def test_candidates_by_key_joined_words_and_suffix(self):
        comps = [("XOM", ("exxonmobil",)), ("PFE", ("pfizer",)), ("TGT", ("target",)), ("GM", ("general", "motors"))]
        texts = ["Exxon Mobil Corporation", "Pfizer Laboratories Div Pfizer Inc", "Target Corp", "Bullseye Target Plaza",
                 "General Motors, LLC", "Acme"]
        got = records.candidates(texts, comps)
        self.assertEqual(got, {0: {"XOM"}, 1: {"PFE"}, 2: {"TGT"}, 3: {"TGT"}, 4: {"GM"}})
        got = records.candidates(texts, comps, corp_after={"TGT"})        # Target is an ordinary word: needs Corp, Inc...
        self.assertEqual(got[2], {"TGT"})
        self.assertNotIn(3, got)

    def test_first_word_only_when_rare_and_long(self):
        comps = [("ABT", ("abbott", "laboratories")), ("GM", ("general", "motors")), ("GE", ("general", "electric"))]
        got = records.candidates(["Abbott Vascular", "General Dynamics"], comps, first=True)
        self.assertEqual(got, {0: {"ABT"}})


class Votes(unittest.TestCase):
    def test_two_of_three_and_failed_model(self):
        items = [("a", "A"), ("b", "B"), ("c", "C")]
        yes = lambda *ids: {"answers": [{"id": i, "match": i in ids} for i in range(3)]}
        with mock.patch.object(records.nv, "many", return_value=[yes(0, 1), yes(0), "HTTP 500"]):
            count, bad, jobs = records.votes(items, "ask")
        self.assertEqual(count, [2, 1, 0])
        self.assertEqual((bad, jobs), (1, 3))
        kept = [c >= 2 for c in count]
        self.assertEqual(kept, [True, False, False])

    def test_ids_outside_the_batch_are_ignored(self):
        with mock.patch.object(records.nv, "many", return_value=[{"answers": [{"id": 9, "match": True}]}] * 3):
            count, _, _ = records.votes([("a", "A")], "ask")
        self.assertEqual(count, [0])


class Sources(unittest.TestCase):
    def test_shop_is_not_a_manufacturer(self):
        r = {"RecallNumber": 1, "RecallDate": "2020-01-30T00:00:00", "Title": "Bobcat Company Recalls Vehicles",
             "Manufacturers": [{"Name": "Polaris Industries Inc., of Medina, Minn."}],
             "Importers": [], "Retailers": [{"Name": "Walmart"}],
             "Distributors": [{"Name": "Bobcat Company, of West Fargo, N.D."}, {"Name": "Costco Wholesale"}]}
        got = {(x["name"].split(",")[0], x["role"]) for x in records.cpsc_parse([r])}
        self.assertEqual(got, {("Polaris Industries Inc.", "Manufacturers"), ("Bobcat Company", "Distributors")})

    def test_unit_threshold_and_type(self):
        rows = [{"nhtsa_id": "a", "report_received_date": "2020-01-02T00:00:00.000", "manufacturer": "X",
                 "potentially_affected": n, "recall_type": t}
                for n, t in (("99999", "Vehicle"), ("100000", "Vehicle"), ("500000", "Tire"), ("", "Vehicle"))]
        got = records.nhtsa_parse(rows)
        self.assertEqual([r["date"] for r in got], ["2020-01-02"])
        self.assertEqual(len(got), 1)

    def test_fda_paging_and_date_windows(self):
        self.assertEqual(records.skips(0), [])
        self.assertEqual(records.skips(1000), [0])
        self.assertEqual(records.skips(13052)[-1], 13000)
        with self.assertRaises(ValueError):
            records.skips(26001)
        w = records.month_windows(2020, 2020)
        self.assertEqual((len(w), w[0], w[1], w[-1]), (12, ("2020-01-01", "2020-01-31"), ("2020-02-01", "2020-02-29"),
                                                       ("2020-12-01", "2020-12-31")))

    def test_wiki_table(self):
        text = ("x\n|-\n|| {{NyseSymbol|MMM}}\n|| [[3M]]\n|| Industrials\n|-\n|| {{NyseSymbol|BRK.B}}\n"
                "|| [[Berkshire Hathaway|Berkshire]]\n|| Financials")
        self.assertEqual(records.wiki_table(text), {"MMM": "3M", "BRK-B": "Berkshire Hathaway"})


class Spikes(unittest.TestCase):
    def test_day_is_not_in_its_own_median(self):
        days = list("abcd")
        views = [10, 10, 500, 500]
        # previous 3 days of d: 10, 10, 500 -> median 10, so 500 >= 5 x 10. With d inside, the median would be 255.
        self.assertEqual(records.spikes(days, views, window=3), ["d"])
        self.assertEqual(news.spikes(days, [10, 10, 500, 500], window=3), ["d"])

    def test_threshold_is_five_times_and_needs_a_median(self):
        self.assertEqual(records.spikes(list("abc"), [10, 10, 49], window=2), [])
        self.assertEqual(records.spikes(list("abc"), [10, 10, 50], window=2), ["c"])
        self.assertEqual(records.spikes(list("abc"), [0, 0, 50], window=2), [])

    def test_news_floor_of_ten_articles(self):
        self.assertEqual(news.spikes(list("abc"), [1, 1, 9], window=2), [])
        self.assertEqual(news.spikes(list("abc"), [1, 1, 10], window=2), ["c"])

    def test_news_name_and_parse(self):
        self.assertEqual(news.query_name("Coca-Cola Company (The)"), "Coca-Cola")
        self.assertEqual(news.query_name("Adobe Inc."), "Adobe")
        raw = b'{"timeline":[{"series":"x","data":[{"date":"20170101T000000Z","value":3}]}]}'
        self.assertEqual(news.parse(raw), (["2017-01-01"], [3]))
        self.assertEqual(news.parse(b"{}"), ([], []))


if __name__ == "__main__":
    unittest.main()
