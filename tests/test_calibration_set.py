"""Lock the calibration-set isolation and blinding contract.

These files are hand-filled by an annotator, so the test guards the artefacts
themselves: a rebuild that accidentally leaks a hint column or reuses a formal
evaluation product must fail here instead of silently poisoning the labels.
"""
import csv
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / 'data/evaluation'
MOVIE_CAL = EVAL / 'calibration_movie_v1.csv'
PERSON_CAL = EVAL / 'calibration_person_v1.csv'
MANIFEST = EVAL / 'calibration_manifest_v1.json'
FORMAL = (EVAL / 'movie_pairs_v1.csv', EVAL / 'person_pairs_v1.csv')
TARGET = 10
# Anything that reveals the system's opinion or the sampling intent breaks blinding.
FORBIDDEN = {'system_score', 'candidate_rank', 'features', 'calibration_stratum'}


def read(path):
    with path.open(encoding='utf-8-sig') as stream:
        return list(csv.DictReader(stream))


class CalibrationSetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.movie = read(MOVIE_CAL)
        cls.person = read(PERSON_CAL)
        cls.formal_rows = [row for path in FORMAL for row in read(path)]

    def test_no_hint_columns(self):
        for name, rows in (('movie', self.movie), ('person', self.person)):
            self.assertTrue(rows, f'{name} sheet is empty')
            leaked = FORBIDDEN & set(rows[0].keys())
            self.assertEqual(leaked, set(), f'{name} sheet leaks hint columns: {sorted(leaked)}')
            self.assertIn('annotator', rows[0], f'{name} sheet must carry an annotator column')

    def test_person_sheet_carries_source_evidence(self):
        """Without the product title and IMDb context a person pair cannot be
        judged: same name alone never proves identity."""
        row = self.person[0]
        for column in ('amazon_title', 'candidate_profession', 'candidate_birth_year'):
            self.assertIn(column, row, f'person sheet missing evidence column {column}')
        self.assertTrue(row['amazon_title'], 'amazon_title must be populated')

    def test_formal_person_sheet_carries_source_evidence(self):
        formal_person = read(EVAL / 'person_pairs_v1.csv')
        row = formal_person[0]
        for column in ('amazon_title', 'candidate_profession', 'candidate_birth_year'):
            self.assertIn(column, row, f'formal person sheet missing {column}')

    def test_exact_row_count_and_unique_ids(self):
        for name, rows in (('movie', self.movie), ('person', self.person)):
            self.assertEqual(len(rows), TARGET, f'{name} sheet must hold {TARGET} rows')
            ids = [row['evaluation_id'] for row in rows]
            self.assertEqual(len(ids), len(set(ids)), f'{name} evaluation_id must be unique')

    def test_asin_disjoint_from_formal_evaluation(self):
        formal_asins = {row['asin'] for row in self.formal_rows}
        cal_asins = {row['asin'] for row in self.movie + self.person}
        overlap = cal_asins & formal_asins
        self.assertEqual(overlap, set(),
            f'calibration reuses formal evaluation products: {sorted(overlap)}')

    def test_pair_ids_disjoint_from_formal_evaluation(self):
        formal_ids = {row['evaluation_id'] for row in self.formal_rows}
        cal_ids = {row['evaluation_id'] for row in self.movie + self.person}
        overlap = cal_ids & formal_ids
        self.assertEqual(overlap, set(),
            f'calibration reuses formal evaluation pairs: {sorted(overlap)}')

    def test_evidence_columns_have_no_imdb_null_marker(self):
        """IMDb's '\\N' looks like a real value in a spreadsheet and would be
        mistaken for evidence; every visible evidence cell must be blank instead."""
        formal_person = read(EVAL / 'person_pairs_v1.csv')
        evidence = ('candidate_profession', 'candidate_birth_year', 'amazon_title')
        for name, rows in (('calibration_person', self.person),
                           ('formal_person', formal_person)):
            for column in evidence:
                bad = [row['evaluation_id'] for row in rows if row[column] == '\\N']
                self.assertEqual(bad, [], f'{name}.{column} still holds \\N: {bad[:3]}')

    def test_manifest_records_formal_person_evidence_status(self):
        """Guards the manifest schema: the status field describes the sheet itself
        and is separate from whether this particular run modified anything."""
        manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
        self.assertTrue(manifest['formal_person_sheet_has_source_evidence'])
        self.assertIn('formal_person_sheet_changed_this_run', manifest)

    def test_manifest_strata_sum_to_target(self):
        manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
        for name in ('movie_strata', 'person_strata'):
            self.assertEqual(sum(manifest[name].values()), TARGET,
                f'{name} must account for all {TARGET} rows including spillover')
        self.assertEqual(manifest['isolation']['asin_overlap'], 0)
        self.assertEqual(manifest['isolation']['pair_id_overlap'], 0)
        for column in FORBIDDEN:
            self.assertIn(column, manifest['withheld_columns'])


if __name__ == '__main__':
    unittest.main()
