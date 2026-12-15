import datetime as dt
import json
import unittest

import numpy as np

from research.alt import weather as w

N = (w.DAY1 - w.DAY0).days + 1


def point(seed=0):
    r = np.random.default_rng(seed)
    return {"PRECTOTCORR": r.gamma(2, 2, N), "T2M_MAX": r.normal(28, 3, N), "GWETROOT": r.uniform(0.2, 0.8, N)}


def idx(d):
    return (d - w.DAY0).days


def bars(dates):
    n = len(dates)
    o = np.arange(100, 100 + n, dtype=float)
    return {"date": dates, "open": o, "close": o + 0.5}


DAY = dt.date(2010, 7, 16)          # a Friday
END = DAY - dt.timedelta(7)


class Weather(unittest.TestCase):
    def test_later_weather_cannot_change_stress(self):
        p = point()
        base = w.stress({"IA": p}, DAY, "US")
        q = {v: a.copy() for v, a in p.items()}
        for a in q.values():
            a[idx(END) + 1:] = 1e6                       # everything after decision - 7 days
        self.assertEqual(w.stress({"IA": q}, DAY, "US"), base)

    def test_baseline_uses_only_earlier_years(self):
        p = point()
        base = w.stress({"IA": p}, DAY, "US")
        later, earlier = {v: a.copy() for v, a in p.items()}, {v: a.copy() for v, a in p.items()}
        for v in w.VARS:
            later[v][idx(w.shift_year(END, -3)) - 40:idx(w.shift_year(END, -3)) + 1] = 1e6   # year 2013, same window
            earlier[v][idx(w.shift_year(END, 3)) - 40:idx(w.shift_year(END, 3)) + 1] = 1e6   # year 2007
        self.assertEqual(w.stress({"IA": later}, DAY, "US"), base)
        self.assertNotEqual(w.stress({"IA": earlier}, DAY, "US"), base)

    def test_hot_dry_is_positive(self):
        p = point()
        s, e = idx(END) - 29, idx(END) + 1
        p["T2M_MAX"][s:e] += 10
        p["PRECTOTCORR"][s:e] = 0.0
        p["GWETROOT"][s:e] = 0.05
        self.assertGreater(w.stress({"IA": p}, DAY, "US"), 1)

    def test_minus_999_ignored(self):
        par = {v: {"20000101": -999, "20000102": 5.0} for v in w.VARS}
        out = w.parse_point(json.dumps({"properties": {"parameter": par}}))
        self.assertTrue(np.isnan(out["T2M_MAX"][idx(dt.date(2000, 1, 1))]))
        self.assertEqual(out["T2M_MAX"][idx(dt.date(2000, 1, 2))], 5.0)
        p = point()
        p["T2M_MAX"][idx(END) - 5] = np.nan              # one missing day in the window: not usable, no -999 maths
        self.assertIsNone(w.stress({"IA": p}, DAY, "US"))

    def test_too_few_years(self):
        self.assertIsNone(w.stress({"IA": point()}, dt.date(1995, 7, 14), "US"))   # 14 earlier years
        self.assertIsNotNone(w.stress({"IA": point()}, dt.date(1996, 7, 12), "US"))  # 15 earlier years

    def test_entry_exit_sessions(self):
        dates = [(dt.date(2020, 7, 6) + dt.timedelta(d)).isoformat() for d in range(10)]
        b = bars(dates)
        self.assertEqual(w.trade(b, 2, 1), (dates[3], dates[7], 107.5 / 103 - 1))
        self.assertEqual(w.trade(b, 2, -1)[2], -(107.5 / 103 - 1))
        self.assertIsNone(w.trade(b, 5, 1))               # exit session 10 not in data

    def test_thursday_decision_in_holiday_week(self):
        # 2020-07-03 (Fri) holiday: week of Jun 29 ends Thu Jul 2; next week ends Fri Jul 10
        days = ["2020-06-29", "2020-06-30", "2020-07-01", "2020-07-02", "2020-07-06", "2020-07-07", "2020-07-08",
                "2020-07-09", "2020-07-10"]
        self.assertEqual([days[i] for i in w.decisions(days)], ["2020-07-02", "2020-07-10"])

    def test_countries_do_not_mix(self):
        us, br = point(1), point(2)
        pts = {"IA": us, "MT": br}
        brd = dt.date(2010, 1, 15)
        us0, br0 = w.stress(pts, DAY, "US"), w.stress(pts, brd, "BR")
        self.assertEqual(us0, w.stress({"IA": us}, DAY, "US"))
        self.assertEqual(br0, w.stress({"MT": br}, brd, "BR"))
        pts = {"IA": us, "MT": point(3)}                  # change Brazil: US unchanged
        self.assertEqual(w.stress(pts, DAY, "US"), us0)
        pts = {"IA": point(4), "MT": br}                  # change US: Brazil unchanged
        self.assertEqual(w.stress(pts, brd, "BR"), br0)

    def test_brazil_season_label(self):
        self.assertEqual(w.country_season(dt.date(2019, 12, 27)), ("BR", "2020"))
        self.assertEqual(w.country_season(dt.date(2020, 1, 3)), ("BR", "2020"))
        self.assertEqual(w.country_season(dt.date(2020, 7, 10)), ("US", "2020"))
        self.assertIsNone(w.country_season(dt.date(2020, 4, 10)))


if __name__ == "__main__":
    unittest.main()
