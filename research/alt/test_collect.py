import datetime as dt
import io
import json
import tempfile
import sys
import subprocess
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from research.alt import collect

NOW = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)


class Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def opener(bad="greenhouse.io/v1/boards/airbnb"):
    calls = []

    def f(req, timeout=0):
        calls.append(req.full_url)
        if bad in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 503, "x", {}, None)
        return Resp(b'{"jobs": []}')
    f.calls = calls
    return f


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        for p in (mock.patch.object(collect, "DATA", Path(self.tmp.name)), mock.patch.object(collect, "GAP", 0)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def log(self):
        return [json.loads(x) for x in (collect.DATA / "snapshots/log.jsonl").read_text().splitlines()]

    def test_runs_without_numpy(self):
        code = "import sys; sys.modules['numpy'] = None; import research.alt.collect"
        subprocess.run([sys.executable, "-c", code], check=True)

    def test_isolation_and_log(self):
        with mock.patch.object(collect, "urlopen", opener()):
            self.assertEqual(collect.run(NOW), 1)
        lines = self.log()
        self.assertEqual(len(lines), len(list(collect.pulls())))
        bad = [x for x in lines if x["name"] == "ABNB"][0]
        self.assertEqual(bad["status"], 503)
        self.assertFalse((collect.DATA / "snapshots/2026-12-15/jobs/ABNB.json").exists())
        ok = [x for x in lines if x["name"] == "COIN"][0]
        self.assertEqual((ok["status"], ok["bytes"], ok["utc"]), (200, 12, "2026-12-15T12:00:00+00:00"))
        self.assertEqual(len(ok["sha256"]), 64)
        self.assertTrue(ok["url"].startswith("https://"))
        self.assertEqual((collect.DATA / "snapshots/2026-12-15/jobs/COIN.json").read_bytes(), b'{"jobs": []}')

    def test_exit_code_clean(self):
        with mock.patch.object(collect, "urlopen", opener(bad="never")):
            self.assertEqual(collect.run(NOW), 0)

    def test_no_overwrite(self):
        with mock.patch.object(collect, "urlopen", opener(bad="never")):
            collect.run(NOW)
        p = collect.DATA / "snapshots/2026-12-15/apps/top-free.json"
        p.write_bytes(b"keep")
        second = opener(bad="never")
        with mock.patch.object(collect, "urlopen", second):
            self.assertEqual(collect.run(NOW), 0)
        self.assertEqual(second.calls, [])
        self.assertEqual(p.read_bytes(), b"keep")

    def test_summary(self):
        d = collect.DATA / "snapshots/2026-12-15"
        for src, name, body in [
            ("jobs", "ABNB", {"jobs": [1, 2, 3]}), ("jobs", "PLTR", [1, 2]),
            ("apps", "top-free", {"feed": {"results": [{"name": f"App{i}"} for i in range(20)]}}),
            ("weather", "us_IA", {"daily": {"precipitation_sum": [1.0, None, 2.0], "temperature_2m_max": [20, 30, 25]}}),
            ("opensky", "TEB", {"states": [[1], [2]]})]:
            (d / src).mkdir(parents=True, exist_ok=True)
            (d / src / (name + ".json")).write_text(json.dumps(body))
        (d / "fred").mkdir()
        (d / "fred/DGS10.json").write_text("DATE,DGS10\n2026-12-10,4.1\n2026-12-11,.\n")
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            collect.summary()
        s = buf.getvalue()
        for want in ("ABNB   3", "PLTR   2", "App9", "rain total mean 3.0 mm", "mean max temp 25.0 C",
                     "DGS10    4.1 on 2026-12-10", "TEB  2", "2026-12-15"):
            self.assertIn(want, s)
        self.assertNotIn("App10", s)


if __name__ == "__main__":
    unittest.main()
