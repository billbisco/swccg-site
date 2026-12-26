from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from operations.contracts import AdapterResult, Metric
from operations.dashboard import render_dashboard
from operations.deploy.network_metrics import parse_wiki_accounts, usable
from operations.launch import COLUMNS, DAY, launch_days, snapshot
from operations.live_metrics import DAILY_SPECS, PLAYER_SPECS, project_network
from operations.store import Store

TODAY = int(datetime(2026, 12, 26, tzinfo=timezone.utc).timestamp())
NOW = TODAY + 9 * 3600


class LaunchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.store = Store(self.path / "metrics.sqlite")
        self.store.init()

    def record(self, at, **values):
        self.store.record(AdapterResult("player", at, tuple(Metric("player." + k, v, "count", "all") for k, v in values.items()), status="ok"))

    def test_a_finished_day_uses_the_count_made_after_it(self):
        self.record(TODAY - DAY + 23 * 3600, today_accounts=4, yesterday_accounts=2)
        self.record(TODAY + 3600, today_accounts=0, yesterday_accounts=5)
        self.record(NOW, today_accounts=1, yesterday_accounts=5)
        days = launch_days(self.store, NOW)
        self.assertEqual(14, len(days))
        self.assertEqual([1, 5, 2, None], [d["values"]["accounts"] for d in days[:4]])
        self.assertEqual([False, True, True], [d["complete"] for d in days[:3]])
        self.assertEqual(TODAY - DAY, days[1]["day"])

    def test_a_day_without_a_later_count_keeps_its_own_last_one(self):
        self.record(TODAY - 2 * DAY + 20 * 3600, today_games_started=7, yesterday_games_started=None)
        self.assertEqual(7, launch_days(self.store, NOW)[2]["values"]["games_started"])

    def test_the_page_shows_the_days_and_never_adds_up_visitors(self):
        self.record(NOW, today_accounts=1, yesterday_accounts=3, today_games_started=0, yesterday_games_started=None)
        page = render_dashboard(snapshot(self.store, NOW))
        section = page[page.index('<section id="launch"'):]
        section = section[:section.index("</section>")]
        self.assertIn("Sat 26 Dec 2026 (so far)", section)
        self.assertLess(page.index('id="launch"'), page.index("Preservation progress"))
        cells = [re.findall(r"<td[^>]*>([^<]*)</td>", line) for line in section.split("<tr>")[2:]]
        self.assertEqual(["—"] * 4 + ["at least 3", "—", "—", "—"], cells[0])
        self.assertEqual(["—"] * 4 + ["1", "—", "0", "—"], cells[1])
        self.assertEqual(["—"] * 4 + ["3", "—", "—", "—"], cells[2])

    def test_only_fixed_columns_and_counts_reach_the_page(self):
        page = render_dashboard(dict(schema_version=1, generated_at=NOW, sources=[], launch=[
            dict(day=TODAY, complete=True, values=dict(accounts="<b>Leia</b>", player_name="Leia", games_started=2)), "x", dict(day="y", values={})]))
        self.assertNotIn("Leia", page)
        self.assertEqual(1, page.count("26 Dec 2026</th>"))
        self.assertIn("No days have been counted yet", render_dashboard(dict(schema_version=1, generated_at=NOW, sources=[])))

    def receipt(self, day=TODAY):
        window = dict(games=3, partial_ids=1, participants=4, local_accounts=2)
        counts = lambda n: dict(accounts=n, games_started=n + 1, games_finished=None, name="Leia")
        return dict(schema=1, player=dict(observed_at=NOW, windows={str(i): dict(window) for i in (1, 7, 30)},
                                          daily=dict(day=day, today=counts(1), yesterday=counts(5))),
                    player_status=dict(observed_at=NOW, metrics=dict.fromkeys(("active_1d", "active_7d", "active_all", "played_1d", "played_7d", "played_all", "tables", "hall"), 1)),
                    wiki=dict(observed_at=NOW, day=day, today=1, yesterday=0))

    def project(self, receipt):
        path = self.path / "net.json"
        path.write_text(json.dumps(receipt))
        result = project_network(path, "player", NOW)
        self.assertNotIn("Leia", str(result))
        self.assertEqual({s[0] for s in PLAYER_SPECS}, {m.metric_id for m in result.samples})
        return result, {m.metric_id: m.value for m in result.samples}

    def test_counts_pass_the_receipt_check_and_a_missing_one_is_no_fault(self):
        result, values = self.project(self.receipt())
        self.assertEqual("ok", result.status)
        self.assertEqual((1, 5, 2, 6), tuple(values["player." + k] for k in ("today_accounts", "yesterday_accounts", "today_games_started", "yesterday_games_started")))
        self.assertIsNone(values["player.today_games_finished"])
        self.assertEqual((1, 0), (values["player.today_wiki_accounts"], values["player.yesterday_wiki_accounts"]))

    def test_a_receipt_of_another_day_or_an_older_one_counts_nothing(self):
        old = self.receipt()
        del old["player"]["daily"], old["wiki"]
        for receipt in (self.receipt(TODAY - DAY), old):
            _, values = self.project(receipt)
            self.assertEqual({None}, {values[mid] for mid, _, _ in DAILY_SPECS})

    def test_wiki_counts(self):
        self.assertEqual(dict(day=TODAY, today=0, yesterday=3), parse_wiki_accounts([dict(d="20261225", n="3")], TODAY))
        for bad in ([dict(d="20261225", n="x")], [dict(d="20261225", n="3", user_name="Leia")]):
            with self.assertRaises(ValueError):
                parse_wiki_accounts(bad, TODAY)

    def test_a_kept_result_never_crosses_midnight(self):
        self.assertTrue(usable(dict(observed_at=NOW - 600), NOW))
        self.assertFalse(usable(dict(observed_at=NOW - 1800), NOW))
        self.assertFalse(usable(dict(observed_at=TODAY - 60), TODAY + 60))

    @unittest.skipUnless(shutil.which("javac"), "javac not installed")
    def test_the_play_query_compiles(self):
        source = Path(__file__).parents[1] / "deploy" / "PlayAggregate.java"
        subprocess.run(["javac", "-d", str(self.path), str(source)], check=True, capture_output=True)


if __name__ == "__main__":
    unittest.main()
