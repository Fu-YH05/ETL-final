import csv
import tempfile
import unittest
from pathlib import Path

from tools.annotation_server import (
    AnnotationError,
    AnnotationStore,
    DATASETS,
    clean_amazon_search_title,
)


class AnnotationStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.spec = DATASETS["formal_movie"]
        self.path = self.root / self.spec.relative_path
        self.path.parent.mkdir(parents=True)
        self.headers = [
            "evaluation_id", "split", "asin", "amazon_title", "candidate_tconst",
            "candidate_title", "candidate_year", "candidate_type", "candidate_rank",
            "system_score", "features", "gold_label", "annotator", "annotation_rationale",
        ]
        with self.path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=self.headers)
            writer.writeheader()
            writer.writerow({
                "evaluation_id": "e1", "split": "eval", "asin": "A1",
                "amazon_title": "Example [VHS]", "candidate_tconst": "tt1",
                "candidate_title": "Example", "candidate_year": "2000",
                "candidate_type": "movie", "candidate_rank": "2",
                "system_score": "0.999", "features": '{"secret": true}',
            })
        self.store = AnnotationStore(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_public_payload_never_exposes_model_fields(self):
        row = self.store.public_payload("formal_movie")["rows"][0]
        self.assertNotIn("system_score", row)
        self.assertNotIn("candidate_rank", row)
        self.assertNotIn("features", row)
        self.assertNotIn("split", row)
        self.assertEqual(row["candidate_title"], "Example")
        self.assertEqual(row["amazon_search_title"], "Example")

    def test_update_is_persisted_and_backup_is_created(self):
        result = self.store.update("formal_movie", 0, "e1", "MATCH", "LC", "标题与年份一致，VHS 仅为载体")
        self.assertEqual(result["gold_label"], "match")
        _, rows = self.store.read("formal_movie")
        self.assertEqual(rows[0]["gold_label"], "match")
        self.assertEqual(rows[0]["annotator"], "LC")
        backups = list((self.path.parent / ".annotation_backups").rglob(self.path.name))
        self.assertEqual(len(backups), 1)
        with backups[0].open("r", encoding="utf-8", newline="") as handle:
            original = next(csv.DictReader(handle))
        self.assertEqual(original["gold_label"], "")

    def test_rejects_invalid_or_incomplete_annotation(self):
        with self.assertRaises(AnnotationError):
            self.store.update("formal_movie", 0, "e1", "yes", "LC", "足够长的理由")
        with self.assertRaises(AnnotationError):
            self.store.update("formal_movie", 0, "e1", "match", "", "足够长的理由")
        with self.assertRaises(AnnotationError):
            self.store.update("formal_movie", 0, "e1", "match", "LC", "短")

    def test_rejects_stale_row_identity(self):
        with self.assertRaises(AnnotationError):
            self.store.update("formal_movie", 0, "other", "match", "LC", "标题与年份完全一致")

    def test_amazon_search_title_removes_only_carrier_wording(self):
        self.assertEqual(clean_amazon_search_title("The Mothman Prophecies [VHS]"), "The Mothman Prophecies")
        self.assertEqual(clean_amazon_search_title("Example (Blu-ray / DVD)"), "Example")
        self.assertEqual(
            clean_amazon_search_title("The Moon in the Gutter (The Jean-Jacques Beineix Collection)"),
            "The Moon in the Gutter (The Jean-Jacques Beineix Collection)",
        )
        self.assertEqual(
            clean_amazon_search_title("Sarah McLachlan: Video Collection 1989-1998"),
            "Sarah McLachlan: Video Collection 1989-1998",
        )


if __name__ == "__main__":
    unittest.main()
