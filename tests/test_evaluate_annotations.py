"""Targeted tests locking the evaluation-script review-flag semantics."""
import unittest
from uuid import NAMESPACE_URL, uuid5

from tests.evaluate_annotations import human_review_flag, person_decision, score


class StubCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class StubConn:
    """execute(sql, params) -> cursor whose fetchone returns the canned row for
    the params key (or None)."""

    def __init__(self, key_to_row):
        self.key_to_row = key_to_row
        self.calls = []

    def execute(self, sql, params=None):
        key = tuple(params) if params else ()
        self.calls.append((sql, key))
        return StubCursor(self.key_to_row.get(key))


class ReviewFlagTests(unittest.TestCase):
    def test_same_asin_two_persons_only_one_flagged(self):
        """One flagged person on a multi-person product must not mark the other."""
        conn = StubConn({('X', 'Alice', 'cast', 'nm1'): (1,)})
        alice = dict(asin='X', amazon_raw_name='Alice', role='cast', candidate_nconst='nm1')
        bob = dict(asin='X', amazon_raw_name='Bob', role='director', candidate_nconst='nm2')
        self.assertTrue(human_review_flag(conn, alice, 'person'))
        self.assertFalse(human_review_flag(conn, bob, 'person'))

    def test_same_credit_two_candidates_only_one_matches(self):
        """Same 署名 with two candidate nconsts: only the merged one is 'match'."""
        target = uuid5(NAMESPACE_URL, 'imdb:nm1')
        conn = StubConn({('X', 'John Smith', 'cast', target): (1,)})
        self.assertEqual(person_decision(conn, 'X', 'John Smith', 'cast', 'nm1'), 'match')
        self.assertEqual(person_decision(conn, 'X', 'John Smith', 'cast', 'nm2'), 'not_match')

    def test_movie_multi_candidate_product_counted_once_for_items(self):
        """Three candidate rows of one ASIN are one work item; candidate-level rate
        stays row-based."""
        rows = []
        for system, label in (('match', 'match'), ('match', 'match'), ('not_match', 'not_match')):
            rows.append(dict(asin='X', _system=system, gold_label=label, _reviewed=True))
        rows.append(dict(asin='Y', _system='match', gold_label='match', _reviewed=False))
        metrics = score(rows, 'movie')
        self.assertEqual(metrics['work_items'], 2)
        self.assertEqual(metrics['work_items_flagged'], 1)
        self.assertEqual(metrics['work_item_human_review_rate'], 0.5)
        self.assertEqual(metrics['human_reviewed'], 3)  # candidate rows flagged
        self.assertEqual(metrics['precision'], 1.0)
        self.assertEqual(metrics['recall'], 1.0)
        self.assertEqual(metrics['f1'], 1.0)

    def test_uncertain_reviewed_still_counted(self):
        """The review queue must not shrink because the annotator could not decide:
        uncertain and pending rows still count toward the candidate-level review
        rate, whose denominator is all rows. P/R/F1 still ignore uncertain."""
        rows = [
            dict(asin='X', _system='match', gold_label='match', _reviewed=True),
            dict(asin='X', _system='not_match', gold_label='uncertain', _reviewed=True),
            dict(asin='Y', _system='match', gold_label='', _reviewed=True),  # pending
            dict(asin='Z', _system='not_match', gold_label='not_match', _reviewed=False),
        ]
        metrics = score(rows, 'movie')
        self.assertEqual(metrics['human_reviewed'], 3)          # all flagged rows
        self.assertEqual(metrics['human_review_rate'], 3 / 4)   # denominator: len(rows)
        self.assertEqual(metrics['uncertain'], 1)
        self.assertEqual(metrics['pending'], 1)
        self.assertEqual(metrics['labeled'], 2)
        self.assertEqual(metrics['tp'], 1)
        self.assertEqual(metrics['tn'], 1)
        self.assertEqual(metrics['precision'], 1.0)
        self.assertEqual(metrics['recall'], 1.0)


if __name__ == '__main__':
    unittest.main()
