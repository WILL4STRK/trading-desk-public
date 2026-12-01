"""Retired lines (docs/MEME.md section 23): no new shadow and no new practice buy; P0, P10 and the main account on yellow
keep going. No network."""
from unittest import mock

from desk import meme
from desk import settings as S

from .test_meme import FakeAPI, SOL, T0
from .test_meme_yellow import rug
from .base import DeskCase

LIVE = {"hype", "breakout", "calm_aged", "dip_aged", "aged_liquid", "news", "careful", "migration", "migration_base",
        "moonshot", "moonshot_base", "quick"}
SHIPPED = dict(meme.RETIRED)          # read at import, before tests/base.py turns retirement off for the older tests


class Retired(DeskCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(meme, "RETIRED", dict.fromkeys(LIVE, "2026-12-01"))   # the shipped table, not the test base's {}
        p.start()
        self.addCleanup(p.stop)
        self.api = FakeAPI()

    def test_the_shipped_table_is_exactly_the_owner_list_and_keeps_every_control(self):
        self.assertEqual(set(SHIPPED), LIVE)
        self.assertEqual(set(SHIPPED.values()), {"2026-12-01"})
        for keep in ("all", "yellow", "yellow_clean", "yellow_heavy", "yellow_danger", "attention", "attention_count",
                     "attention_crowd"):
            self.assertNotIn(keep, SHIPPED)

    def test_no_retired_shadow_or_book_buy_and_p0_p10_main_go_on(self):
        S.save({"meme_policy": "yellow"})
        self.api.rug = rug([("Mutable metadata", "warn")])              # P10 line and a plain-check pass: P9 would fire
        meme.run(now=T0, fetch=self.api)
        s = meme.load()
        lines = {x["policy"] for x in s["shadows"]}
        self.assertIn("all", lines)
        self.assertIn("yellow", lines)
        self.assertFalse(lines & LIVE)
        for name in LIVE - {"migration_base", "moonshot_base"}:
            book = s["books"].get(name) or {"positions": []}
            self.assertEqual(book["positions"], [], name)
        self.assertEqual(len(s["books"]["yellow"]["positions"]), 1)
        self.assertEqual([p["policy"] for p in s["account"]["positions"]], ["yellow"])   # the main account trades P10
        self.assertEqual(meme.view()["retired"]["quick"], "2026-12-01")

    def test_yellow_is_an_allowed_policy_and_the_default(self):
        self.assertEqual(S.DEFAULTS["meme_policy"], "yellow")
        S.save({"meme_policy": "yellow"})
        self.assertEqual(meme.policy(S.load())[0], "yellow")

    def test_the_same_coin_opens_quick_when_nothing_is_retired(self):    # so the test above is not passing by accident
        S.save({"meme_policy": "yellow"})
        self.api.rug = rug([("Mutable metadata", "warn")])
        with mock.patch.object(meme, "RETIRED", {}):
            meme.run(now=T0, fetch=self.api)
        self.assertIn("quick", {x["policy"] for x in meme.load()["shadows"]})
