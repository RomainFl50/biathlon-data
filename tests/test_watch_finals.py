import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.error import URLError

import watch_finals as watch


NOW = datetime(2026, 12, 10, 14, tzinfo=timezone.utc)
EVENT = {"EventId": "BT2627SWRLCP03", "StartDate": "2026-12-07T12:00:00Z",
         "EndDate": "2026-12-13T12:00:00Z"}
RACE = {"RaceId": EVENT["EventId"] + "SWSP", "StartTime": "2026-12-10T13:15:00Z",
        "StatusText": "Final"}


class FinalWatchTests(unittest.TestCase):
    def setUp(self):
        self.watch = watch.FinalWatch("2627")
        self.events = self.enter_patch("catalog", return_value=[EVENT])
        self.programme = self.enter_patch("fetch", return_value=[dict(RACE)])
        self.studio = self.enter_patch("studio_finals", return_value=set())
        self.dispatch = self.enter_patch("dispatch_collection")
        self.running = self.enter_patch("collection_running", return_value=False)

    def enter_patch(self, name, **kwargs):
        patcher = patch.object(watch, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_provisional_then_final_then_published(self):
        self.programme.return_value[0]["StatusText"] = "Provisional"
        self.assertEqual(self.watch.check(NOW, 0), 30)
        self.studio.assert_not_called()
        self.dispatch.assert_not_called()
        self.programme.return_value[0]["StatusText"] = "Final"
        self.assertEqual(self.watch.check(NOW, 30), 30)
        self.watch.check(NOW, 60)
        self.dispatch.assert_called_once()
        self.studio.return_value = {RACE["RaceId"]}
        self.assertEqual(self.watch.check(NOW, 90), 300)
        self.studio.reset_mock()
        self.watch.check(NOW, 180)
        self.studio.assert_not_called()
        self.dispatch.assert_called_once()

    def test_retry_after_busy_or_failed_publication(self):
        self.watch.check(NOW, 0)
        self.running.return_value = True
        self.watch.check(NOW, 120)
        self.dispatch.assert_called_once()
        self.running.return_value = False
        self.watch.check(NOW, 150)
        self.assertEqual(self.dispatch.call_count, 2)

    def test_second_final_during_previous_deployment_triggers_ingestion(self):
        self.watch.check(NOW, 0)
        self.running.return_value = True
        self.programme.return_value.append(dict(RACE, RaceId=EVENT["EventId"] + "SMSP"))
        self.watch.check(NOW, 30)
        self.assertEqual(self.dispatch.call_count, 2)

    def test_studio_outage_does_not_prevent_collection(self):
        self.studio.side_effect = URLError("unavailable")
        self.assertEqual(self.watch.check(NOW, 0), 30)
        self.dispatch.assert_called_once()

    def test_restart_after_publication_is_idle(self):
        self.studio.return_value = {RACE["RaceId"]}
        self.assertEqual(self.watch.check(NOW, 0), 300)
        self.dispatch.assert_not_called()

    def test_wakes_at_rescheduled_start_and_ignores_cancellation(self):
        start = NOW + timedelta(seconds=82)
        race = dict(RACE, StatusText="Start List", StartTime=start.isoformat())
        self.assertEqual(watch.check_interval([race], NOW), 82)
        self.assertEqual(watch.check_interval([race], start), 30)
        self.assertEqual(watch.check_interval([dict(race, StatusText="Cancelled")], start), 300)

    def test_no_race_requests_between_stages_and_catalog_is_refreshed(self):
        between = NOW + timedelta(days=8)
        for clock in (0, 300, 3600):
            self.assertEqual(self.watch.check(between, clock), 300)
        self.assertEqual(self.events.call_count, 2)
        self.programme.assert_not_called()
        self.dispatch.assert_not_called()


class GitHubTests(unittest.TestCase):
    def test_workflow_activity(self):
        for status in ("queued", "in_progress", "completed"):
            with self.subTest(status=status), patch.object(watch, "run_gh") as gh:
                gh.return_value = '[{"status":"' + status + '"}]'
                self.assertEqual(watch.collection_running(), status != "completed")

    def test_dispatch_targets_the_production_collector(self):
        with patch.object(watch, "run_gh") as gh:
            watch.dispatch_collection()
            gh.assert_called_once_with("workflow", "run", "collect.yml", "--ref", "main")


class PlanTests(unittest.TestCase):
    def plan(self, races, published=()):
        with patch.object(watch, "catalog", return_value=[EVENT]), \
                patch.object(watch, "fetch", return_value=races), \
                patch.object(watch, "studio_finals", return_value=set(published)):
            return watch.plan("2627", NOW)

    def test_selects_github_timer_or_runner_from_official_start(self):
        for minutes, expected in ((3000, "ibu-wait-24h"), (80, "ibu-wait-1h"), (60, "watch")):
            with self.subTest(minutes=minutes):
                race = dict(RACE, StatusText="Start List", StartTime=(NOW + timedelta(minutes=minutes)).isoformat())
                self.assertEqual(self.plan([race])[:2], (expected, race["RaceId"]))

    def test_reconciles_missing_final_and_stops_after_publication(self):
        self.assertEqual(self.plan([RACE])[:2], ("watch", RACE["RaceId"]))
        self.assertEqual(self.plan([RACE], [RACE["RaceId"]]), ("done", "", ""))

    def test_skips_cancelled_race_in_favour_of_next_start(self):
        next_race = dict(RACE, RaceId=EVENT["EventId"] + "SMSP", StatusText="Start List",
                         StartTime=(NOW + timedelta(hours=12)).isoformat())
        self.assertEqual(self.plan([dict(RACE, StatusText="Cancelled"), next_race])[:2],
                         ("ibu-wait-1h", next_race["RaceId"]))
