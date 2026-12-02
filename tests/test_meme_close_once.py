"""A shadow closes once (docs/MEME.md 4.2). A close that reached shadows.jsonl before a failed save or a killed desk
is not written again on the next pass. No network: the fake API from test_meme."""
import json
from unittest import mock

from desk import meme
from desk import settings as S

from .base import DeskCase
from .test_meme import T0, FakeAPI, SOL


def _lines():
    f = meme.folder() / "shadows.jsonl"
    return f.read_bytes().splitlines(keepends=True) if f.exists() else []


class CloseOnce(DeskCase):
    def setUp(self):
        super().setUp()
        S.save({"meme_policy": "calm_aged"})
        self.api = FakeAPI()
        meme.run(now=T0, fetch=self.api)
        self.api.pairs[SOL] = FakeAPI.pair(SOL, "POOL1", 0.80, 100000.0)      # the stop hits at the next pass

    def _entry_ids(self):
        return sorted((r["policy"], r["ts"]) for r in map(json.loads, _lines()))

    def _recover(self, fail):
        before = b"".join(_lines())
        with mock.patch.object(meme, "_save", side_effect=fail):
            with self.assertRaises(BaseException):
                meme.run(now=T0 + 60, fetch=self.api)
        closed = b"".join(_lines())
        self.assertEqual(len(closed.splitlines()), 3)                            # all, calm_aged, quick
        self.assertTrue(closed.startswith(before))
        self.assertEqual({sh["ts"] for sh in meme.load()["shadows"]}, {T0})      # the save never happened: still open
        meme._closed_seen.clear()                                                 # a restarted desk has an empty cache
        meme.run(now=T0 + 120, fetch=self.api)
        after = b"".join(_lines())
        self.assertTrue(after.startswith(closed))                                 # earlier lines byte for byte
        return after

    def _check(self, after):
        ids = [(r["key"], r["policy"], r["ts"]) for r in map(json.loads, after.splitlines())
               if r.get("exit_ts") and r["ts"] == T0]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 3)
        self.assertNotIn(T0, {sh["ts"] for sh in meme.load()["shadows"]})

    def test_a_failed_save_after_a_close_gives_one_row_and_no_open_shadow(self):
        self._check(self._recover(OSError("[WinError 5] Access is denied")))

    def test_a_kill_mid_scan_then_a_restart_gives_one_row_and_no_open_shadow(self):
        self._check(self._recover(SystemExit(1)))

    def test_a_normal_close_is_unchanged(self):
        out = meme.run(now=T0 + 60, fetch=self.api)
        self.assertEqual(out["shadows_closed"], 3)
        self.assertEqual(len(_lines()), 3)
        self.assertEqual(meme.run(now=T0 + 120, fetch=self.api)["shadows_closed"], 0)
        self.assertEqual(len([r for r in map(json.loads, _lines()) if r["ts"] == T0]), 3)

    def test_close_shadow_skips_the_append_for_a_closed_id(self):
        meme.run(now=T0 + 60, fetch=self.api)
        s = meme.load()
        s["shadows"] = [dict(json.loads(_lines()[0]), exit_ts=None)]              # an old state that still lists it open
        meme._save(s)
        meme.run(now=T0 + 120, fetch=self.api)
        self.assertEqual(len([r for r in map(json.loads, _lines()) if r["ts"] == T0]), 3)
        self.assertFalse([sh for sh in meme.load()["shadows"] if sh["ts"] == T0])


class Reading(DeskCase):
    def _row(self, policy, ts, exit_ts, net):
        return {"key": "solana:X", "policy": policy, "ts": ts, "exit_ts": exit_ts, "net_pct": net}

    def test_closed_ids_extend_by_offset_and_wait_for_a_half_line(self):
        meme._append("shadows.jsonl", self._row("all", 1.0, 2.0, -1))
        self.assertEqual(meme._closed_ids(), {("solana:X", "all", 1.0)})
        path = meme.folder() / "shadows.jsonl"
        with path.open("ab") as fh:
            fh.write(json.dumps(self._row("quick", 1.0, 2.0, -1)).encode()[:20])  # a write in progress
        self.assertEqual(len(meme._closed_ids()), 1)
        with path.open("ab") as fh:
            fh.write(json.dumps(self._row("quick", 1.0, 2.0, -1)).encode()[20:] + b"\n")
        self.assertEqual(len(meme._closed_ids()), 2)

    def test_forward_keeps_the_first_close_of_an_entry(self):
        for net in (-17.985, -26.216):
            meme._append("shadows.jsonl", self._row("all", 1.0, 2.0 + net, net))
        rows = meme._jsonl("shadows.jsonl")
        self.assertEqual([r["net_pct"] for r in meme.first_closes(rows)], [-17.985])
        self.assertEqual(meme.forward()["all"]["n"], 1)
        self.assertEqual(len(rows), 2)                                             # the file is not edited
