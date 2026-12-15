import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from research.alt import nv, places

WIKI = """{| class="wikitable"
|-
![[Ticker symbol|Symbol]]
! Security !! Sector
|-
|| {{NyseSymbol|BRK.B}}
|| [[Berkshire Hathaway]]
|| Financials
|| Multi-Sector Holdings
|| [[Omaha, Nebraska]]
|| 2010-02-16
|| 0001067983
|| 1839
|-
|| {{NasdaqSymbol|AMD}}
|| [[AMD|Advanced Micro Devices]]
|| Information Technology
|| Semiconductors
|| [[Santa Clara, California]]
|| 2017-03-20
|| 0000002488
|| 1969
"""
S = {"type": "object"}


class Nv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(nv, "DATA", Path(self.tmp.name))
        self.p.start()
        self.s = mock.patch.object(nv, "_wait", lambda: None)
        self.s.start()
        self.t = mock.patch.object(nv.time, "sleep", lambda s: None)
        self.t.start()

    def tearDown(self):
        mock.patch.stopall()
        self.tmp.cleanup()

    def test_fence(self):
        self.assertEqual(json.loads(nv.strip_fence('```json\n{"a": 1}\n```')), {"a": 1})
        self.assertEqual(nv.strip_fence('{"a": 1}'), '{"a": 1}')

    def test_cache_hit_makes_no_call(self):
        post = mock.Mock(return_value='```json\n{"a": "x"}\n```')
        self.assertEqual(nv.ask("m", "s", "u", S, post), {"a": "x"})
        self.assertEqual(nv.ask("m", "s", "u", S, post), {"a": "x"})
        self.assertEqual(post.call_count, 1)
        nv.ask("m", "s", "other", S, post)
        self.assertEqual(post.call_count, 2)

    def test_retry_then_give_up_without_key(self):
        err = urllib.error.HTTPError("https://x/?key=SECRETKEY", 429, "Bearer SECRETKEY", {}, None)
        post = mock.Mock(side_effect=err)
        with self.assertRaises(RuntimeError) as c:
            nv.ask("m", "s", "u2", S, post)
        self.assertEqual(post.call_count, 4)
        self.assertNotIn("SECRETKEY", str(c.exception))

    def test_many_returns_error_string(self):
        with mock.patch.object(nv, "_post", side_effect=ValueError("bad")):
            out = nv.many([("m", "s", "u3", S)])
        self.assertIsInstance(out[0], str)


class Places(unittest.TestCase):
    def test_vote_two_of_three(self):
        a = {"X": [("Houston", "TX"), ("Austin", "TX")]}
        b = {"X": [("houston", "tx")]}
        c = {"X": [("Dallas", "TX")]}
        got = places.vote([a, b, c])
        self.assertEqual(list(got["X"]), [("houston", "TX")])
        self.assertEqual(got["X"][("houston", "TX")][0], 2)

    def test_norm(self):
        self.assertEqual(places.norm("St. Louis"), "saint louis")

    def test_wiki(self):
        rows = places.parse_wiki(WIKI)
        self.assertEqual([r["ticker"] for r in rows], ["BRK-B", "AMD"])
        self.assertEqual(rows[1]["name"], "Advanced Micro Devices")
        self.assertEqual(rows[0]["cik"], "0001067983")
        self.assertEqual(rows[0]["sector"], "Financials")

    def test_gazetteers(self):
        import io
        import zipfile
        def z(text):
            b = io.BytesIO()
            with zipfile.ZipFile(b, "w") as f:
                f.writestr("g.txt", text)
            return b.getvalue()
        zc = "GEOID\tALAND_SQMI\tINTPTLAT\tINTPTLONG  \n77001\t1.0\t29.7\t-95.3  \n"
        pl = ("USPS\tGEOID\tNAME\tALAND_SQMI\tINTPTLAT\tINTPTLONG\nTX\t1\tHouston city\t600\t29.78\t-95.39\n"
              "TX\t2\tHouston CDP\t1\t10\t10\nMO\t3\tSt. Louis city\t60\t38.6\t-90.2\n")
        with mock.patch.object(places, "fetch", lambda url, path: z(zc if "zcta" in url else pl)):
            self.assertEqual(places.gazetteer("zcta")["77001"], (29.7, -95.3))
            p = places.gazetteer("place")
        self.assertEqual(p[("TX", "houston")], (29.78, -95.39))
        self.assertIn(("MO", "saint louis"), p)


if __name__ == "__main__":
    unittest.main()
