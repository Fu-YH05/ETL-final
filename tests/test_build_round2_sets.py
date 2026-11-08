import csv
import tempfile
import unittest
from pathlib import Path

from tools.build_round2_sets import ANNOTATION_FIELDS, build


class Round2SetTests(unittest.TestCase):
    def test_outputs_are_blind_complete_and_disjoint_by_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            manifest = build(output)
            self.assertEqual(manifest["counts"]["calibration_movie_v1.csv"], 10)
            self.assertEqual(manifest["counts"]["calibration_person_v1.csv"], 10)
            self.assertEqual(manifest["counts"]["formal_movie_v1.csv"], 10)
            self.assertEqual(manifest["counts"]["formal_person_v1.csv"], 10)
            formal_ids = []
            for path in output.glob("*.csv"):
                with path.open("r", encoding="utf-8", newline="") as handle:
                    rows = list(csv.DictReader(handle))
                self.assertTrue(rows)
                for row in rows:
                    self.assertTrue(all(row[field] == "" for field in ANNOTATION_FIELDS))
                    self.assertNotIn("system_score", row)
                    self.assertNotIn("candidate_rank", row)
                    self.assertNotIn("features", row)
                if path.name.startswith("formal_"):
                    formal_ids.extend(row["evaluation_id"] for row in rows)
            self.assertEqual(len(formal_ids), len(set(formal_ids)))

    def test_sampling_is_deterministic(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            one = build(Path(first))
            two = build(Path(second))
            self.assertEqual(
                one["formal_sample_evaluation_ids"], two["formal_sample_evaluation_ids"]
            )


if __name__ == "__main__":
    unittest.main()
