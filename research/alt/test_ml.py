import datetime as dt
import unittest

import numpy as np

from research.alt import ml


def made_up(T=620, N=14, seed=3):
    """A panel with 620 business days from 2004-01-05, 14 random-walk stocks, SPY, and a few events."""
    rng = np.random.default_rng(seed)
    days = [(dt.date(2004, 1, 5) + dt.timedelta(d)).isoformat() for d in range(int(T * 1.5))]
    days = [d for d in days if dt.date.fromisoformat(d).weekday() < 5][:T]
    c = 50 * np.exp(np.cumsum(rng.normal(0, 0.02, (T, N)), 0))
    o = c * np.exp(rng.normal(0, 0.005, (T, N)))
    P = {"c": c, "o": o, "h": np.maximum(c, o) * 1.01, "l": np.minimum(c, o) * 0.99, "pc": c.copy(),
         "v": rng.uniform(1e5, 2e5, (T, N)), "spy": 100 * np.exp(np.cumsum(rng.normal(0, 0.01, T))),
         "days": np.array(days), "names": [f"S{j}" for j in range(N)], "sector": ["A", "B"] * (N // 2),
         "since": np.array(["1900-01-01"] * N)}
    events = [("E1", f"S{j % N}", days[d]) for j, d in enumerate(rng.integers(260, T, 60))] + [("E2", "S1", days[400])]
    return P, events


class Ml(unittest.TestCase):
    def setUp(self):
        self.P, self.events = made_up()
        self.dec = ml.make_weeks(self.P["days"])
        self.X, self.ok, self.names = ml.features(self.P, self.events, self.dec)

    def test_a_split_changes_no_feature(self):
        Q = {k: v.copy() if isinstance(v, np.ndarray) else v for k, v in self.P.items()}
        for k in ("o", "h", "l", "c", "pc"):
            Q[k][:, 4] *= 7
        Q["v"][:, 4] /= 7
        X, ok, _ = ml.features(Q, self.events, self.dec)
        self.assertTrue((ok == self.ok).all())
        np.testing.assert_allclose(X, self.X, atol=1e-6)

    def test_nothing_after_the_decision_day_changes_a_feature(self):
        w = len(self.dec) // 2
        i, rng = self.dec[w], np.random.default_rng(9)
        Q = {k: v.copy() if isinstance(v, np.ndarray) else v for k, v in self.P.items()}
        for k in ("o", "h", "l", "c", "pc", "v"):
            Q[k][i + 1:] = rng.uniform(1, 500, Q[k][i + 1:].shape)
        Q["spy"][i + 1:] = 1.0
        ev = [e for e in self.events if e[2] <= self.P["days"][i]] + [("E1", "S3", self.P["days"][i + 2]), ("E3", "S5", self.P["days"][i + 5])]
        X, ok, _ = ml.features(Q, ev, self.dec[:w + 1])
        self.assertTrue((ok == self.ok[:w + 1]).all())
        keep = [j for j, n in enumerate(self.names) if not n.startswith("ev_E3")]
        np.testing.assert_array_equal(X[:, :, :len(ml.PRICE)], self.X[:w + 1, :, :len(ml.PRICE)])
        self.assertGreater(len(keep), 0)
        j = self.names.index("ev_E1_20")
        np.testing.assert_array_equal(X[:, :, j], self.X[:w + 1, :, j])

    def test_target_starts_at_the_open_after_the_decision(self):
        P, dec = self.P, self.dec
        R = ml.week_returns(P, dec)
        w = 5
        np.testing.assert_allclose(R[w], P["o"][dec[w + 1] + 1] / P["o"][dec[w] + 1] - 1)
        Q = {k: v.copy() if isinstance(v, np.ndarray) else v for k, v in P.items()}
        Q["o"][dec[w]] *= 3
        Q["c"][dec[w]] *= 3                                       # the decision day itself
        np.testing.assert_array_equal(ml.week_returns(Q, dec)[w], R[w])
        Q["o"][dec[w] + 1] *= 2                                   # the open after it
        self.assertFalse(np.allclose(ml.week_returns(Q, dec)[w], R[w]))

    def test_a_week_sold_inside_the_gap_is_never_trained_on(self):
        sale = np.array([95, 100, 101, 110, 120, -1])
        self.assertEqual(ml.trainable(sale, 110).tolist(), [True, True, False, False, False, False])
        # end to end: weeks sold inside the gap or later, with their returns reversed, must not move a 2006 model
        W, N = 60, 40
        rng = np.random.default_rng(0)
        X = rng.uniform(-.5, .5, (W, N, 3)).astype(np.float32)
        R, ok, year = rng.normal(0, .02, (W, N)), np.ones((W, N), bool), np.array([2005] * 50 + [2006] * 10)
        sale, start = np.arange(W) + 3, {2006: 50}              # trainable: sale <= 40, so weeks 0..37
        run = lambda r: ml.walk_forward(X, ok, r, year, sale, start, [2006], FAST)[0]["ridge"]
        late, early = R.copy(), R.copy()
        late[38:50] = -R[38:50]
        early[30:38] = -R[30:38]
        np.testing.assert_array_equal(run(R), run(late))
        self.assertFalse(np.allclose(run(R)[50:][~np.isnan(run(R)[50:])], run(early)[50:][~np.isnan(run(early)[50:])]))

    def test_no_row_before_the_date_added(self):
        P = dict(self.P, since=self.P["since"].copy())
        P["since"][2] = self.P["days"][self.dec[10]]
        X, ok, _ = ml.features(P, self.events, self.dec)
        self.assertFalse(ok[:10, 2].any())
        self.assertTrue(ok[10:, 2].all())
        self.assertTrue(ok[:, 3].all())

    def test_cost_arithmetic(self):
        W = np.array([[.5, .5, 0], [0, .5, .5], [0, .5, .5]])
        gross, turn = ml.run_book(W, np.zeros((3, 3)))
        self.assertEqual(turn.tolist(), [1.0, 1.0, 0.0])           # from cash: buy 1; swap half: sell .5 + buy .5; no change
        a = {"gross": np.array([.01, .01, .01]), "turn": turn, "rel": np.zeros(3)}
        np.testing.assert_allclose(ml.net(a, 1), [.01 - .0005, .01 - .0005, .01])
        np.testing.assert_allclose(ml.net(a, 2), [.01 - .001, .01 - .001, .01])
        np.testing.assert_allclose(ml.net(a, 0), [.01] * 3)
        g, t = ml.run_book(np.array([[1., 0], [0, 1.]]), np.array([[1., 0], [0, 0]]))   # drift: doubled stock sold whole
        self.assertEqual(t.tolist(), [1.0, 2.0])

    def planted(self, plant, shuffle):
        W, N = 520, 80
        days = [(dt.date(2005, 1, 3) + dt.timedelta(7 * k)).isoformat() for k in range(W)]
        year = np.array([int(d[:4]) for d in days])
        rng = np.random.default_rng(1)
        X = rng.uniform(-.5, .5, (W, N, 2)).astype(np.float32)
        R = rng.normal(0, .03, (W, N)) + plant * X[:, :, 0]
        ok, sale = np.ones((W, N), bool), np.arange(W) + 1
        start = {y: int(np.flatnonzero(year == y)[0]) for y in (2010, 2011, 2012)}
        S, _ = ml.walk_forward(X, ok, R, year, sale, start, [2010, 2011, 2012], FAST, np.random.default_rng(5) if shuffle else None)
        a = ml.arm(S["m1"], ok, R)
        m = year >= 2010
        return ml.stats(ml.net(a, 0)[m], np.array(days)[m]), ml.stats(ml.net(a, 1)[m], np.array(days)[m])

    def test_a_planted_signal_is_found(self):
        gross, _ = self.planted(0.02, False)
        self.assertGreater(gross["mean"], 0.002)
        self.assertGreater(gross["ci95"][0], 0)

    def test_shuffled_targets_give_about_nothing(self):
        found, _ = self.planted(0.02, False)
        gross, _ = self.planted(0.0, True)         # nothing planted: only a model fitted to noise could pick anything
        self.assertLess(abs(gross["mean"]), 0.2 * found["mean"])


GAP = ml.GAP
FAST = dict(max_iter=30, min_samples_leaf=20, learning_rate=0.1)

if __name__ == "__main__":
    unittest.main()
