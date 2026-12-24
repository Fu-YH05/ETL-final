"""Semantic tests for product classification rules (作业口径)."""
import unittest

from etl.classify_products import classify_title, confirmed_by_link, confirmed_class


class ClassifyTitleTests(unittest.TestCase):
    def test_media_carrier_words_never_imply_movie(self):
        """载体词（DVD/VHS/Blu-ray/video）不能产生 movie 判定。"""
        for title in ('The Matrix [VHS]', 'Die Hard (DVD)', 'Jaws - Blu-ray Edition',
                      'Star Wars Video'):
            cls, signals = classify_title(title)
            self.assertNotEqual(cls, 'movie', f'{title!r} classified as movie via carrier word')
            self.assertIn('video_format', signals)

    def test_series_markers_classify_as_series(self):
        for title in ('Friends: The Complete Series', 'Game of Thrones Season 1'):
            cls, signals = classify_title(title)
            self.assertEqual(cls, 'series')
            self.assertIn('series_marker', signals)

    def test_music_and_book_markers_classify_non_movie(self):
        for title in ('Greatest Hits (CD)', 'The Da Vinci Code (Hardcover)'):
            cls, _ = classify_title(title)
            self.assertEqual(cls, 'non_movie')

    def test_no_signal_stays_pending(self):
        cls, signals = classify_title('The Unshakable Truth Experience')
        self.assertEqual(cls, 'pending')
        self.assertEqual(signals, [])


class ConfirmedClassTests(unittest.TestCase):
    def test_video_game_is_not_a_movie(self):
        self.assertEqual(confirmed_class('videoGame'), 'non_movie')

    def test_movie_type_set(self):
        for title_type in ('movie', 'video', 'tvMovie', 'short', 'tvSpecial'):
            self.assertEqual(confirmed_class(title_type), 'movie')

    def test_series_type_set(self):
        for title_type in ('tvSeries', 'tvMiniSeries', 'tvEpisode'):
            self.assertEqual(confirmed_class(title_type), 'series')

    def test_entity_merge_v2_link_does_not_confirm_product_classification(self):
        self.assertTrue(confirmed_by_link(('movie-1', 'active', 'imdb-candidate-v1')))
        self.assertFalse(confirmed_by_link(('movie-1', 'active', 'movie-merge-v2')))
        self.assertFalse(confirmed_by_link(('movie-1', 'needs_review', 'movie-merge-v1')))


if __name__ == '__main__':
    unittest.main()
