"""The 23-hour trading day: which session it is, and news outside regular hours counting for the next regular session."""
from unittest import mock

from desk import breaking as BN
from desk import notify
from desk import settings as S
from desk import watchlist as W
from desk.source import entry_day, session
from tests.test_desk import DemoCase


class Sessions(DemoCase):
    def test_sessions_and_entry_days_on_the_real_clock(self):
        d = self.desk()
        for now, name, day in (
                ("2026-12-06 20:59", "closed", "2026-12-07"),       # Sunday
                ("2026-12-06 21:00", "night", "2026-12-07"),
                ("2026-12-07 03:59", "night", "2026-12-07"),
                ("2026-12-07 04:00", "pre", "2026-12-07"),
                ("2026-12-07 09:30", "regular", "2026-12-07"),
                ("2026-12-07 16:00", "after", "2026-12-08"),
                ("2026-12-07 20:00", "closed", "2026-12-08"),       # the nightly pause
                ("2026-12-07 21:00", "night", "2026-12-08"),
                ("2026-12-11 21:00", "closed", "2026-12-14"),       # Friday
                ("2026-11-25 21:00", "closed", "2026-11-27"),       # the evening before Thanksgiving
                ("2026-11-26 21:00", "night", "2026-11-27"),        # Thanksgiving evening
                ("2026-11-27 16:59", "after", "2026-11-30"),        # a 1:00 PM close
                ("2026-11-27 17:00", "closed", "2026-11-30")):
            c = d.clock(now)
            self.assertEqual((session(c, now), entry_day(c, now)), (name, day), now)

    def test_a_clock_that_did_not_answer_is_closed(self):
        self.assertEqual(session({"open": False, "reason": "x", "date": "2026-12-07"}, "2026-12-07 22:00"), "closed")

    def test_night_news_survives_midnight_and_the_morning_research_and_never_opens_entries(self):
        d = self.desk()
        d.src.demo = False
        S.update({"watchlist": ["TSLA", "AMD", "OLD"], "watchlist_agent": False})
        calls = [{"symbol": s, "action": a, "why": "w", "title": "t", "source": "Yahoo", "link": "", "item_id": s}
                 for s, a in (("NVDA", "buy"), ("AMD", "avoid"))]
        d.src.set_now("2026-12-07 22:00")
        with mock.patch.object(BN, "check", return_value={"calls": calls, "heavy": 2, "errors": []}), \
                mock.patch.object(notify, "send_news") as sent:
            self.assertEqual(d.breaking_news()["added"], ["NVDA"])
        self.assertTrue(sent.call_args.kwargs["quiet"])
        self.assertIn("closed", d.halt_reason(S.load(), "2026-12-07 22:00"))
        d.src.set_now("2026-12-08 09:00")
        self.assertEqual(d.news_avoid(), ["AMD"])
        found = {"picks": [], "core": ["TSLA", "AMD"], "watchlist": ["TSLA", "AMD"], "errors": []}
        with mock.patch.object(W, "research", return_value=found):
            d.research_watchlist()
        self.assertEqual(S.load()["watchlist"], ["TSLA", "NVDA"])
        self.assertEqual(d.news_avoid("2026-12-09 10:00"), [])
