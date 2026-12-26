import json
from pathlib import Path
import re
import tempfile
import unittest

from operations.compare import DAY, comparison
from operations.contracts import AdapterResult, Metric
from operations.dashboard import render_dashboard
from operations.deploy.network_metrics import response
from operations.launch import snapshot
from operations.live_metrics import RESPONSE_SPECS, project_response
from operations.store import Store

TODAY = 1798243200 // DAY * DAY
NOW = TODAY + 9 * 3600


class CompareTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.store = Store(self.path / "metrics.sqlite")
        self.store.init()

    def record(self, source, at, *samples):
        self.store.record(AdapterResult(source, at, tuple(Metric(*s) for s in samples), status="ok"))

    def periods(self, key):
        return next(row["periods"] for row in comparison(self.store, NOW) if row["key"] == key)

    def test_a_day_is_compared_with_the_day_before_and_today_is_left_out(self):
        for back, games in ((2, 4), (1, 6), (0, 99)):
            self.record("player", TODAY - back * DAY + 3600, ("player.today_games_started", games, "count", "all"))
        day, week, month = self.periods("games_started")
        self.assertEqual((6, 1, 4, 50), (day["value"], day["known"], day["before"], day["change"]))
        self.assertEqual((5, 2, None, None), (week["value"], week["known"], week["before"], week["change"]))
        self.assertEqual(2, month["known"])

    def test_the_count_made_the_day_after_wins(self):
        self.record("player", TODAY - DAY + 3600, ("player.today_accounts", 1, "count", "all"), ("player.yesterday_accounts", None, "count", "all"))
        self.record("player", TODAY + 3600, ("player.today_accounts", 0, "count", "all"), ("player.yesterday_accounts", 5, "count", "all"))
        self.assertEqual(5, self.periods("accounts")[0]["value"])

    def test_a_gap_is_missing_and_not_zero(self):
        for back in range(14, 0, -1):
            self.record("host", TODAY - back * DAY + 3600, ("host.memory_available", None if back in (2, 9, 10) else 100, "bytes", "all"))
        week = self.periods("memory")[1]
        self.assertEqual((100, 6, None, None), (week["value"], week["known"], week["before"], week["change"]))
        self.assertIsNone(self.periods("disk_root")[0]["value"])

    def test_a_running_total_counts_its_growth(self):
        for back, total in ((3, 10), (2, 15), (1, 35)):
            self.record("archive", TODAY - back * DAY + 3600, ("archive.verified", total, "count", "all"))
        self.assertEqual((20, 5, 300), tuple(self.periods("archived")[0][k] for k in ("value", "before", "change")))

    def test_response_times_are_averaged_over_the_day(self):
        for hour, ms in ((1, 40), (2, None), (3, 80)):
            self.record("response", TODAY - DAY + hour * 3600, ("response.time", ms, "milliseconds", "wiki"))
        self.assertEqual(60, self.periods("response_wiki")[0]["value"])

    def test_the_page_shows_known_rows_only(self):
        for back, games in ((2, 4), (1, 6)):
            self.record("player", TODAY - back * DAY + 3600, ("player.today_games_started", games, "count", "all"))
        page = render_dashboard(snapshot(self.store, NOW))
        section = page[page.index('<section id="comparison"'):]
        section = section[:section.index("</section>")]
        self.assertIn("4 (+50%)", section)
        self.assertIn("2 of 7 days", section)
        self.assertNotIn("Free memory", section)
        self.assertEqual(7, len(re.findall(r"<th scope=\"col\"", section)))

    def test_the_page_survives_unknown_or_hostile_rows(self):
        page = render_dashboard(dict(schema_version=1, generated_at=NOW, sources=[], comparison=[
            "x", dict(key="Leia", periods=[]), dict(key="accounts", periods=["y", dict(days=1, value="<b>Leia</b>", known=1)])]))
        self.assertNotIn("Leia", page)
        self.assertIn("No full day has been measured yet", page)


class ResponseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)

    def write(self, name, **values):
        (self.path / f"{name}.time").write_text(json.dumps(values))

    def project(self):
        receipt = self.path / "receipt.json"
        receipt.write_text(json.dumps(dict(schema=1, response=response(self.path, NOW))))
        result = project_response(receipt, NOW)
        self.assertEqual(len(RESPONSE_SPECS), len(result.samples))
        return result, {(m.metric_id, m.dimension): m.value for m in result.samples}

    def test_times_of_all_sites(self):
        for name in ("site", "wiki", "play", "forum"):
            self.write(name, at=NOW - 60, ms=45, ok=1)
        result, values = self.project()
        self.assertEqual("ok", result.status)
        self.assertEqual({45, 1}, set(values.values()))

    def test_no_good_answer_has_no_time_and_old_or_odd_files_are_ignored(self):
        self.write("wiki", at=NOW - 60, ms=10000, ok=0)
        self.write("play", at=NOW - 3600, ms=45, ok=1)
        self.write("forum", at=NOW - 60, ms=45, ok=1, player="Leia")
        result, values = self.project()
        self.assertEqual("degraded", result.status)
        self.assertEqual((None, 0), (values["response.time", "wiki"], values["response.answered", "wiki"]))
        self.assertEqual({None}, {values["response.time", s] for s in ("site", "play", "forum")})
        self.assertNotIn("Leia", str(result))

    def test_nothing_measured(self):
        with self.assertRaises(ValueError):
            response(self.path, NOW)
        receipt = self.path / "receipt.json"
        receipt.write_text(json.dumps(dict(schema=1, response=None)))
        self.assertEqual("unavailable", project_response(receipt, NOW).status)
