import datetime as dt
import unittest

from research.alt import round2


def ms(day):
    return int(dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


class EightK(unittest.TestCase):
    def test_502_with_202_excluded(self):
        got = round2.eightk([("8-K", "2020-03-02T21:00:00.000Z", "2.02,5.02,9.01")])
        self.assertEqual(got, [])
        got = round2.eightk([("8-K", "2020-03-02T21:00:00.000Z", "5.02")])
        self.assertEqual([g[0] for g in got], ["8K-EXEC"])

    def test_202_does_not_block_other_items(self):
        got = round2.eightk([("8-K", "2020-03-02T21:00:00.000Z", "2.02,2.05")])
        self.assertEqual([g[0] for g in got], ["8K-LAYOFF"])

    def test_amendment_excluded(self):
        self.assertEqual(round2.eightk([("8-K/A", "2020-03-02T21:00:00.000Z", "5.02,2.06")]), [])

    def test_acceptance_time(self):
        # 14:00Z in March 2020 is 10:00 EDT: after the open, public that day. 12:00Z is 08:00 EDT: day before.
        late = round2.eightk([("8-K", "2020-03-10T14:00:00.000Z", "2.06")])[0][1]
        early = round2.eightk([("8-K", "2020-03-10T12:00:00.000Z", "2.06")])[0][1]
        self.assertEqual((late, early), ("2020-03-10", "2020-03-09"))


class Rail(unittest.TestCase):
    def row(self, code="UP", key="A", dmg="1500000", date="2020-01-05T00:00:00.000"):
        return {"reportingrailroadcode": code, "incidentkey": key, "accidentnumber": key, "date": date, "totaldamagecost": dmg}

    def test_duplicate_rows_one_event(self):
        self.assertEqual(round2.rail_events([self.row(), self.row(), self.row(key="B")]),
                         [("UNP", "2020-01-05", "A"), ("UNP", "2020-01-05", "B")])

    def test_damage_threshold(self):
        got = round2.rail_events([self.row(dmg="999999"), self.row(key="B", dmg="1000000"), self.row(key="C", dmg="")])
        self.assertEqual([g[2] for g in got], ["B"])

    def test_railroad_map(self):
        got = round2.rail_events([self.row("CSX"), self.row("NS", key="N"), self.row("UPME", key="M")])
        self.assertEqual([g[0] for g in got], ["CSX", "NSC"])


class Fire(unittest.TestCase):
    sites = {"AAA": [{"city": "X", "state": "CA", "lat": 39.0, "lon": -121.0}],
             "BBB": [{"city": "Y", "state": "CA", "lat": 39.0, "lon": -119.0}]}

    def fire(self, day, lat=39.1, lon=-121.0, i="F1"):
        return {"UniqueFireIdentifier": i, "IncidentSize": 12000, "FireDiscoveryDateTime": ms(day),
                "InitialLatitude": lat, "InitialLongitude": lon}

    def test_date_shift_and_distance(self):
        got = round2.fire_events([self.fire("2020-08-01")], self.sites)
        self.assertEqual(list(got), ["AAA"])
        self.assertEqual(got["AAA"][0][0], "2020-08-04")

    def test_quiet_period(self):
        fires = [self.fire("2020-08-01"), self.fire("2020-08-20", i="F2"), self.fire("2020-09-15", i="F3")]
        days = [e[0] for e in round2.fire_events(fires, self.sites)["AAA"]]
        self.assertEqual(days, ["2020-08-04", "2020-09-18"])

    def test_missing_coordinates_skipped(self):
        self.assertEqual(round2.fire_events([self.fire("2020-08-01", lat=None)], self.sites), {})


class Union(unittest.TestCase):
    def test_dates(self):
        raw = b'Case Name,Tally Date,Case Number,Tally Type\n"Acme, Inc.",3/9/2019,01-RC-1,Initial\nBad,,02-RC-2,Initial\n'
        self.assertEqual(round2.union_rows(raw), [{"name": "Acme, Inc.", "date": "2019-03-09", "id": "01-RC-1/Initial"}])


if __name__ == "__main__":
    unittest.main()
