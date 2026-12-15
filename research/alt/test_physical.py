"""No network. Run: python -m unittest research.alt.test_physical"""
import gzip
import json
import unittest

from research.alt import physical as p


def day(date, **v):
    return {"DATE": date, "STATION": "X", **{k: str(x) for k, x in v.items()}}


class Physical(unittest.TestCase):
    def test_units(self):
        d = p.parse_daily(json.dumps([day("2022-12-23", SNOW="   89", TMAX="   61", TMIN=" -138")]))["2022-12-23"]
        self.assertEqual(d, {"SNOW": 89.0, "TMAX": 6.1, "TMIN": -13.8})

    def test_missing_is_not_zero(self):
        days = p.parse_daily(json.dumps([day("2022-12-23", TMAX=" 61"), day("2022-12-24", SNOW="")]))
        self.assertNotIn("SNOW", days["2022-12-23"])
        self.assertEqual(days["2022-12-24"], {})
        self.assertEqual(p.weather_days("COLD-SITE", days), [])            # no TMIN is not 0 C, nor a cold day

    def test_snow_and_cold_thresholds(self):
        days = {"2020-01-01": {"SNOW": 152.0}, "2020-01-02": {"SNOW": 151.0}, "2020-01-03": {"TMIN": -20.0}}
        self.assertEqual(p.weather_days("SNOW-SITE", days), [("2020-01-01", 152.0)])
        self.assertEqual(p.weather_days("COLD-SITE", days), [("2020-01-03", -20.0)])

    def test_heat_third_day_in_a_row(self):
        hot = {f"2020-07-0{i}": {"TMAX": 39.0} for i in (1, 2, 3, 4)}
        self.assertEqual([d for d, _ in p.weather_days("HEAT-SITE", hot)], ["2020-07-03", "2020-07-04"])
        gap = {"2020-07-01": {"TMAX": 39.0}, "2020-07-03": {"TMAX": 39.0}, "2020-07-04": {"TMAX": 39.0}}
        self.assertEqual(p.weather_days("HEAT-SITE", gap), [])             # a missing day breaks the run
        cool = {"2020-07-01": {"TMAX": 39.0}, "2020-07-02": {"TMAX": 37.9}, "2020-07-03": {"TMAX": 39.0}}
        self.assertEqual(p.weather_days("HEAT-SITE", cool), [])

    def test_quiet_period(self):
        ev = [("2020-01-01", "a", 1), ("2020-01-31", "a", 1), ("2020-02-01", "a", 1), ("2020-02-15", "a", 1)]
        self.assertEqual([e[0] for e in p.quiet(ev)], ["2020-01-01", "2020-02-01"])

    def test_distance(self):
        self.assertAlmostEqual(float(p.distance_km(40.0, -75.0, [40.0], [-75.0])[0]), 0.0)
        self.assertAlmostEqual(float(p.distance_km(0.0, 0.0, [1.0], [0.0])[0]), 111.19, places=1)
        self.assertAlmostEqual(float(p.distance_km(40.7128, -74.0060, [34.0522], [-118.2437])[0]), 3936, delta=15)

    def test_damage(self):
        for text, want in (("10.00K", 1e4), ("1.5M", 1.5e6), ("2B", 2e9), ("0", 0), ("", 0), (None, 0), ("0.00K", 0), ("junk", 0)):
            self.assertEqual(p.damage_usd(text), want)

    def test_storm_file(self):
        head = "EVENT_ID,EVENT_TYPE,END_YEARMONTH,END_DAY,DAMAGE_PROPERTY,BEGIN_LAT,BEGIN_LON,END_LAT,END_LON\n"
        body = "1,Hail,201505,07,12M,35.1,-97.2,,\n2,Hurricane,201710,30,5B,,,,\n3,Hail,201505,07,2M,35.1,-97.2,,\n"
        rows, nocoord = p.parse_storms(gzip.compress((head + body).encode()))
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["date"], rows[0]["pts"], nocoord), ("2015-05-07", [(35.1, -97.2)], 1))

    def test_fema_statewide(self):
        rows = [("2020-03-22", "36", "000", "Biological", 4480), ("2020-04-01", "36", "061", "Flood", 4500),
                ("2020-04-02", "36", "005", "Flood", 4501), ("2020-04-03", "34", "000", "Flood", 4502)]
        self.assertEqual([r[4] for r in p.fema_hits("36061", rows)], [4480, 4500])

    def test_eastern_date(self):
        self.assertEqual(p.eastern_date("2020-03-18T02:00:00.000Z"), "2020-03-17")      # EDT, UTC-4
        self.assertEqual(p.eastern_date("2020-01-18T04:59:00.000Z"), "2020-01-17")      # EST, UTC-5
        self.assertEqual(p.eastern_date("2020-01-18T05:00:00.000Z"), "2020-01-18")

    def test_nearest_station(self):
        line = "{:<11} {:>8} {:>9} {} {} {}\n".format
        inv = p.parse_inventory(line("A0000000001", 40.0, -75.0, "SNOW", 2010, 2026)
                                + line("B0000000002", 40.1, -75.0, "SNOW", 2013, 2026)      # starts after 2012: out
                                + line("C0000000003", 40.09, -75.0, "SNOW", 2010, 2020))    # ends before 2026: out
        self.assertEqual(p.nearest(inv, "SNOW", 40.09, -75.0)[0], "A0000000001")
        self.assertIsNone(p.nearest(inv, "SNOW", 42.0, -75.0))


if __name__ == "__main__":
    unittest.main()
