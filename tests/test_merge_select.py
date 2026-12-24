"""Unit tests for the v2 merge and selection decision logic (movie-merge-v2,
person-merge-v2, field-select-v2). Pure functions only; DB integration is exercised
by tests/verify_merge_select.py."""
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal

from etl.merge_movies import (AUTO_MERGE_MIN, boxset_like, cluster_check, decide_pair, norm_title,
                              protection_split, protected_link, tentative_movie_id, title_years)
from etl.merge_people import (norm_name, person_id_for_imdb, score_raw_imdb,
                              tentative_person_id)
from etl.select_fields import decide_multi, decide_scalar, is_pre_order


def info(title, top_score=0.65):
    return dict(title=title, top_score=top_score)


class FakeCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, query, params):
        return FakeCursor(self.rows.get(params[0]))


class MovieMergeDecision(unittest.TestCase):
    def test_multiple_shared_candidates_never_auto_merge(self):
        # Dark Star scenario: both products share 22 candidate tconsts; no unique top.
        tops_a = tops_b = {'tt1'}
        tconsts_a = tconsts_b = {'tt1', 'tt2', 'tt3'}
        decision, confidence, conflicts = decide_pair(
            info('Dark Star [DVD]'), info('Dark Star'), tops_a, tops_b, tconsts_a, tconsts_b,
            set(), set())
        self.assertEqual(decision, 'needs_review')
        self.assertIn('multiple_shared_candidates', conflicts)

    def test_tied_top_candidate_never_auto_merges(self):
        tops_a = tops_b = {'tt1', 'tt2'}
        decision, _, conflicts = decide_pair(
            info('X'), info('X'), tops_a, tops_b, {'tt1', 'tt2'}, {'tt1', 'tt2'}, set(), set())
        self.assertEqual(decision, 'needs_review')
        self.assertIn('tied_top_candidate', conflicts)

    def test_unique_top_both_sides_auto_merges(self):
        decision, confidence, conflicts = decide_pair(
            info('Letters From a Killer', 0.65), info('Letters from a Killer', 0.65),
            {'tt0119522'}, {'tt0119522'}, {'tt0119522'}, {'tt0119522'}, set(), set())
        self.assertEqual(decision, 'merge')
        self.assertGreaterEqual(confidence, AUTO_MERGE_MIN)
        self.assertEqual(conflicts, [])

    def test_unique_top_below_threshold_stays_review(self):
        decision, _, _ = decide_pair(
            info('X', 0.55), info('X', 0.55), {'tt1'}, {'tt1'}, {'tt1'}, {'tt1'}, set(), set())
        self.assertEqual(decision, 'needs_review')

    def test_explicit_year_conflict_is_no_merge(self):
        decision, _, conflicts = decide_pair(
            info('The Blob (1958)'), info('The Blob (1988)'), set(), set(), set(), set(), set(), set())
        self.assertEqual(decision, 'no_merge')
        self.assertIn('title_year_conflict', conflicts)

    def test_disjoint_directors_block_auto_merge(self):
        decision, _, conflicts = decide_pair(
            info('X'), info('X'), {'tt1'}, {'tt1'}, {'tt1'}, {'tt1'},
            {'Carpenter'}, {'Spielberg'})
        self.assertEqual(decision, 'needs_review')
        self.assertIn('disjoint_directors', conflicts)

    def test_different_imdb_work_ids_never_auto_merge(self):
        decision, _, conflicts = decide_pair(
            info('X'), info('X'), {'tt1'}, {'tt2'}, {'tt1'}, {'tt2'}, set(), set())
        self.assertEqual(decision, 'needs_review')
        self.assertIn('different_imdb_work_ids', conflicts)

    def test_title_normalization(self):
        self.assertEqual(norm_title('The Matrix [DVD] (Widescreen Edition)'), 'the matrix')
        self.assertEqual(norm_title('The  Matrix  [VHS]'), 'the matrix')
        self.assertEqual(title_years('Jungle Heat (1957)'), {1957})

    def test_gift_pack_is_not_a_boxset_conflict(self):
        self.assertFalse(boxset_like('Tomorrow Never Dies (Limited Edition Gift Pack) [VHS]'))
        decision, confidence, conflicts = decide_pair(
            info('Tomorrow Never Dies [VHS]', 0.97),
            info('Tomorrow Never Dies (Limited Edition Gift Pack) [VHS]', 0.97),
            {'tt0120347'}, {'tt0120347'}, {'tt0120347'}, {'tt0120347'}, set(), set())
        self.assertEqual(decision, 'merge')
        self.assertNotIn('boxset_vs_single', conflicts)
        self.assertGreaterEqual(confidence, AUTO_MERGE_MIN)

    def test_tentative_movie_id_stable_per_asin(self):
        self.assertEqual(tentative_movie_id('B000000001'), tentative_movie_id('B000000001'))
        self.assertNotEqual(tentative_movie_id('B000000001'), tentative_movie_id('B000000002'))

    def test_single_sided_protection_keeps_only_strong_link(self):
        conn = FakeConnection({
            'A': (Decimal('1.0'), 'active'),
            'B': (Decimal('0.65'), 'active'),
        })
        self.assertTrue(protected_link(conn, 'A', 'movie-1'))
        self.assertFalse(protected_link(conn, 'B', 'movie-1'))
        self.assertEqual(protection_split(conn, ('A', 'B'), 'movie-1'), (['A'], ['B']))

    def test_both_sides_protected_and_both_weak(self):
        both = FakeConnection({
            'A': (Decimal('0.97'), 'active'),
            'B': (Decimal('0.97'), 'active'),
        })
        self.assertEqual(protection_split(both, ('A', 'B'), 'movie-1'), (['A', 'B'], []))
        weak = FakeConnection({
            'A': (Decimal('0.65'), 'active'),
            'B': (Decimal('0.30'), 'active'),
        })
        self.assertEqual(protection_split(weak, ('A', 'B'), 'movie-1'), ([], ['A', 'B']))


class ClusterConsistency(unittest.TestCase):
    def test_transitive_conflict_downgrades_merges(self):
        by_pair = {
            ('a', 'b'): dict(pair=('a', 'b'), decision='merge', conflicts=[]),
            ('b', 'c'): dict(pair=('b', 'c'), decision='merge', conflicts=[]),
            ('a', 'c'): dict(pair=('a', 'c'), decision='no_merge', conflicts=[]),
        }
        clusters, downgraded = cluster_check(by_pair)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(set(downgraded), {('a', 'b'), ('b', 'c')})
        self.assertEqual(by_pair[('a', 'b')]['decision'], 'needs_review')
        self.assertIn('cluster_transitivity_conflict', by_pair[('a', 'b')]['conflicts'])
        self.assertEqual(by_pair[('b', 'c')]['decision'], 'needs_review')
        self.assertEqual(by_pair[('a', 'c')]['decision'], 'no_merge')

    def test_consistent_cluster_untouched(self):
        by_pair = {
            ('a', 'b'): dict(pair=('a', 'b'), decision='merge', conflicts=[]),
            ('b', 'c'): dict(pair=('b', 'c'), decision='merge', conflicts=[]),
            ('a', 'c'): dict(pair=('a', 'c'), decision='merge', conflicts=[]),
        }
        clusters, downgraded = cluster_check(by_pair)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(downgraded, [])
        self.assertEqual(by_pair[('a', 'b')]['decision'], 'merge')


class PersonIdentity(unittest.TestCase):
    def test_same_name_different_products_get_distinct_tentative_ids(self):
        a = tentative_person_id('src-1', 'ASIN000001', 'cast', 'John Smith')
        b = tentative_person_id('src-2', 'ASIN000002', 'cast', 'John Smith')
        self.assertNotEqual(a, b)

    def test_same_occurrence_stable_and_role_sensitive(self):
        a = tentative_person_id('src-1', 'ASIN000001', 'cast', 'John Smith')
        self.assertEqual(a, tentative_person_id('src-1', 'ASIN000001', 'cast', 'John Smith'))
        self.assertNotEqual(a, tentative_person_id('src-1', 'ASIN000001', 'director', 'John Smith'))

    def test_same_name_twice_in_one_list_gets_distinct_ids(self):
        # "John Smith, John Smith" in one cast list: ordinal disambiguates.
        a = tentative_person_id('src-1', 'ASIN000001', 'cast', 'John Smith', 0)
        b = tentative_person_id('src-1', 'ASIN000001', 'cast', 'John Smith', 1)
        self.assertNotEqual(a, b)
        self.assertEqual(a, tentative_person_id('src-1', 'ASIN000001', 'cast', 'John Smith', 0))

    def test_exact_name_alone_never_reaches_auto_merge(self):
        self.assertLess(score_raw_imdb('cast', set(), ['actor']), 0.8)
        self.assertLess(score_raw_imdb('director', set(), ['director']), 0.8)

    def test_context_and_profession_reach_auto_merge(self):
        self.assertGreaterEqual(score_raw_imdb('director', {'tt1'}, ['director', 'writer']), 0.8)

    def test_name_normalization(self):
        self.assertEqual(norm_name('  José  García '), 'jose garcia')
        self.assertEqual(norm_name('A.B.  Smith'), 'a b smith')
        self.assertNotEqual(norm_name('John Smith'), norm_name('John Smyth'))

    def test_imdb_person_id_stable(self):
        self.assertEqual(person_id_for_imdb('nm0000001'), person_id_for_imdb('nm0000001'))


class FieldSelection(unittest.TestCase):
    def test_single_candidate_selected(self):
        rows = [('a1', {'year': 1999}, 'src-1')]
        chosen, members, rationale = decide_scalar(rows)
        self.assertEqual(chosen, {'year': 1999})
        self.assertEqual(members, [('a1', 'selected', 'only_candidate')])

    def test_majority_of_distinct_sources_wins(self):
        rows = [('a1', 1999, 'src-1'), ('a2', 1999, 'src-2'), ('a3', 2001, 'src-3')]
        chosen, members, rationale = decide_scalar(rows)
        self.assertEqual(chosen, 1999)
        self.assertEqual([m[1] for m in members if m[0] == 'a3'], ['rejected'])

    def test_source_tie_stays_pending_without_fabrication(self):
        rows = [('a1', 1999, 'src-1'), ('a2', 2001, 'src-2')]
        chosen, members, rationale = decide_scalar(rows)
        self.assertIsNone(chosen)
        self.assertTrue(all(m[1] == 'pending' for m in members))

    def test_multi_value_union_keeps_sources(self):
        rows = [('a1', ['Crime', 'Drama'], 'src-1'), ('a2', ['Drama', 'Mystery'], 'src-2')]
        chosen, members, _ = decide_multi(rows)
        self.assertEqual(chosen, ['Crime', 'Drama', 'Mystery'])
        self.assertEqual(len(members), 2)

    def test_pre_order_review_blocks_inference(self):
        earliest = datetime(2005, 6, 1, tzinfo=timezone.utc)
        self.assertTrue(is_pre_order(earliest, [date(2005, 9, 1)]))
        self.assertFalse(is_pre_order(earliest, [date(2005, 1, 1), None]))
        self.assertFalse(is_pre_order(earliest, []))


if __name__ == '__main__':
    unittest.main()
