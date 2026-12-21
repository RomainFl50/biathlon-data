import gzip
import hashlib
import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from check_data import check


ROOT = Path(__file__).resolve().parent.parent


def race(race_id, status="Final", discipline="IN", start="2026-12-01T10:00:00Z"):
    return {"RaceId": race_id, "StatusText": status, "DisciplineId": discipline, "StartTime": start}


class CheckDataTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "data").mkdir()
        (self.root / "README.md").write_text("[x](data/2627.json.gz)\n")
        rows = [{"IBUId": f"athlete{n}", "Rank": str(n)} for n in range(12)]
        self.snapshot = {
            "schema_version": 1, "season_id": "2627", "level": 1, "fetched_at": "now",
            "events": [{"EventId": "BT2627SWRLCP01"}],
            "calendar": [{"event_id": "BT2627SWRLCP01", "race": race("BT2627SWRLCP01SMIN")},
                         {"event_id": "BT2627SWRLCP01", "race": race("BT2627SWRLCP01SMSP", "Coming up")}],
            "races": [{"race": race("BT2627SWRLCP01SMIN"), "results": rows}],
            "cups": [], "sync": {"final_races": 1, "reused_races": 0, "downloaded_races": 1},
        }

    def write(self, snapshot=None, **meta):
        raw = gzip.compress(json.dumps(snapshot or self.snapshot).encode())
        (self.root / "data" / "2627.json.gz").write_bytes(raw)
        payload = {"season_id": "2627", "sha256": hashlib.sha256(raw).hexdigest(),
                   "completed_races": 1, "fetched_at": "now"} | meta
        (self.root / "data" / "2627.meta.json").write_text(json.dumps(payload))

    def test_consistent_season_passes(self):
        self.write()
        self.assertEqual(check(self.root)[:2], ([], []))

    def test_wrong_hash_count_or_readme_fails(self):
        self.write(sha256="0" * 64, completed_races=2)
        (self.root / "README.md").write_text("")
        errors = check(self.root)[0]
        self.assertEqual(len(errors), 3)

    def test_final_race_needs_a_result_or_an_annotation(self):
        self.snapshot["calendar"][1]["race"]["StatusText"] = "Final"
        self.snapshot["sync"]["final_races"] = 2
        self.write()
        self.assertIn("sans résultat ni explication", check(self.root)[0][0])
        self.snapshot["sync"]["finals_without_results"] = ["BT2627SWRLCP01SMSP"]
        self.write()
        self.assertIn("absent alors que", check(self.root)[0][0])
        (self.root / "annotations").mkdir()
        (self.root / "annotations" / "finals_without_results.json").write_text('{"races": []}')
        self.assertIn("non annotée", check(self.root)[0][0])
        annotation = {"race_id": "BT2627SWRLCP01SMSP", "season_id": "2627", "status": "held",
                      "source": "https://example.test"}
        (self.root / "annotations" / "finals_without_results.json").write_text(json.dumps({"races": [annotation]}))
        self.assertIn("sans podium", check(self.root)[0][0])
        annotation["status"] = "cancelled"
        (self.root / "annotations" / "finals_without_results.json").write_text(json.dumps({"races": [annotation]}))
        self.assertEqual(check(self.root)[0], [])

    def test_upstream_anomalies_are_warnings(self):
        self.snapshot["races"][0]["results"] = [{"IBUId": "a"}, {"IBUId": "a"}]
        self.snapshot["calendar"][1]["race"]["StartTime"] = "2028-01-01"
        self.write()
        errors, warnings, _ = check(self.root)
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 3)

    def test_published_archives_are_consistent(self):
        errors, _, seasons = check(ROOT)
        self.assertEqual(errors, [])
        self.assertGreater(seasons, 60)


if __name__ == "__main__":
    unittest.main()
