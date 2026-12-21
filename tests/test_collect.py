import copy
import gzip
import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from collect import publish


class Fixture:
    event_id = "BT2627SWRLCP01"
    race_id = event_id + "SMIN"
    cup_id = "BT2627SWRLCP__SMTS"

    def __init__(self):
        self.calls = []
        self.responses = {
            "Events": [{"EventId": self.event_id, "Level": 1, "SeasonId": "2627"}],
            "Competitions": [{"RaceId": self.race_id, "DisciplineId": "IN", "StatusText": "Final"}],
            "Results": {"RaceId": self.race_id, "IsResult": True,
                        "Results": [{"IBUId": "athlete", "Rank": "1", "Email": "private@example.test"}]},
            "AnalyticResults": {"RaceId": self.race_id, "IsResult": True, "Results": [{"Rank": "1"}]},
            "Cups": [{"CupId": self.cup_id, "Level": 1, "SeasonId": "2627"}],
            "CupResults": {"CupId": self.cup_id, "Rows": [{"Name": "Athlete", "Score": "90",
                           "Bibs": [{"Code": "Y", "Color": "yellow", "Extra": "private"}]}]},
        }

    def __call__(self, resource, **params):
        self.calls.append((resource, params))
        return copy.deepcopy(self.responses[resource])


class PublicationTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.api = Fixture()
        self.gzip = self.directory / "2627.json.gz"
        self.meta = self.directory / "2627.meta.json"

    def run_collect(self, refresh=False):
        return publish("2627", self.directory, refresh, request=self.api)

    def test_first_publication_matches_hash_and_limits_fields(self):
        updated, meta = self.run_collect()
        self.assertTrue(updated)
        self.assertEqual(meta["completed_races"], 1)
        self.assertEqual(meta["sha256"], hashlib.sha256(self.gzip.read_bytes()).hexdigest())
        payload = gzip.decompress(self.gzip.read_bytes())
        self.assertNotIn(b"private", payload)
        snapshot = json.loads(payload)
        self.assertEqual(snapshot["cups"][0]["standings"]["Rows"][0]["Bibs"], [{"Code": "Y", "Color": "yellow"}])
        self.assertTrue(snapshot["changes"]["baseline"])

    def test_repeated_full_or_cached_fetch_keeps_both_files(self):
        self.run_collect()
        snapshot, meta = self.gzip.read_bytes(), self.meta.read_bytes()
        self.api.calls.clear()
        self.assertFalse(self.run_collect()[0])
        self.assertNotIn("Results", [name for name, _ in self.api.calls])
        self.assertFalse(self.run_collect(refresh=True)[0])
        self.assertIn("Results", [name for name, _ in self.api.calls])
        self.assertEqual((self.gzip.read_bytes(), self.meta.read_bytes()), (snapshot, meta))

    def test_rereads_corrections_and_tracks_standings(self):
        self.run_collect()
        self.api.responses["Results"]["Results"][0]["Rank"] = "2"
        self.api.responses["CupResults"]["Rows"][0]["Name"] = "New leader"
        self.assertTrue(self.run_collect(refresh=True)[0])
        change_log = json.loads(gzip.decompress(self.gzip.read_bytes()))["changes"]
        self.assertEqual(change_log["summary"]["corrected_results"], 1)
        self.assertEqual(change_log["summary"]["leader_changes"], 1)

    def test_missing_final_or_partial_upstream_does_not_replace_published_files(self):
        self.run_collect()
        snapshot, meta = self.gzip.read_bytes(), self.meta.read_bytes()
        for resource, key, incomplete in [
            ("Competitions", None, []),
            ("CupResults", "Rows", []),
            ("Results", "IsResult", False),
            ("Results", "RaceId", "another race"),
            ("Results", "Results", []),
            ("AnalyticResults", "Results", []),
        ]:
            with self.subTest(resource=resource, key=key):
                self.api = Fixture()
                if key:
                    self.api.responses[resource][key] = incomplete
                else:
                    self.api.responses[resource] = incomplete
                with self.assertRaises(ValueError):
                    self.run_collect(refresh=True)
                self.assertEqual((self.gzip.read_bytes(), self.meta.read_bytes()), (snapshot, meta))

    def test_empty_cup_clock_does_not_publish_until_there_are_points(self):
        table = self.api.responses["CupResults"]
        table.update(Rows=[], AsOf="2026-12-07T18:00:00Z")
        _, first = self.run_collect()
        table["AsOf"] = "2026-12-07T18:20:00Z"
        self.assertEqual(self.run_collect(), (False, first))
        table["Rows"] = [{"Name": "Athlete", "Score": "90"}]
        self.assertTrue(self.run_collect()[0])

    def test_upcoming_course_does_not_fetch_results(self):
        self.api.responses["Competitions"][0]["StatusText"] = "Coming up"
        self.assertEqual(self.run_collect()[1]["completed_races"], 0)
        self.assertNotIn("Results", [name for name, _ in self.api.calls])
        self.api.responses["Competitions"][0]["StatusText"] = "Final"
        self.assertEqual(self.run_collect()[1]["completed_races"], 1)
        self.assertEqual(json.loads(gzip.decompress(self.gzip.read_bytes()))["changes"]["summary"]["new_results"], 1)

    def test_archive_lists_finals_that_never_got_a_ranking(self):
        self.api.responses["Results"]["Results"] = []
        updated, meta = publish("2627", self.directory, request=self.api, archive=True)
        self.assertTrue(updated)
        self.assertEqual(meta["completed_races"], 0)
        snapshot = json.loads(gzip.decompress(self.gzip.read_bytes()))
        self.assertEqual(snapshot["sync"]["finals_without_results"], [self.api.race_id])
        self.assertEqual(len(snapshot["calendar"]), 1)

    def test_archive_keeps_cup_standings_of_a_season_without_events(self):
        self.api.responses["Events"] = []
        with self.assertRaises(ValueError):
            self.run_collect()
        updated, meta = publish("2627", self.directory, request=self.api, archive=True)
        self.assertTrue(updated)
        self.assertEqual(meta["completed_races"], 0)
        snapshot = json.loads(gzip.decompress(self.gzip.read_bytes()))
        self.assertEqual((snapshot["events"], snapshot["calendar"]), ([], []))
        self.assertEqual(len(snapshot["cups"][0]["standings"]["Rows"]), 1)
        self.api.responses["Cups"] = []
        with self.assertRaises(ValueError):
            publish("2627", self.directory, request=self.api, archive=True)

    def test_archive_accepts_historical_cup_ids_without_prefix(self):
        self.api.responses["Cups"][0]["CupId"] = "2627SMNCRL"
        self.api.responses["CupResults"]["CupId"] = "2627SMNCRL"
        with self.assertRaises(ValueError):
            self.run_collect()
        self.assertTrue(publish("2627", self.directory, request=self.api, archive=True)[0])

    def test_rebuilds_an_interrupted_metadata_write(self):
        self.run_collect()
        data = self.gzip.read_bytes()
        self.meta.unlink()
        _, meta = self.run_collect()
        self.assertEqual(self.gzip.read_bytes(), data)
        self.assertEqual(json.loads(self.meta.read_bytes()), meta)


if __name__ == "__main__":
    unittest.main()
