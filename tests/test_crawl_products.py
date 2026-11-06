import unittest
from etl.crawl_products import inspect_page


class PageAcceptance(unittest.TestCase):
    def test_verification_not_success(self):
        self.assertEqual(inspect_page(b'<title>Robot Check</title>','B000000001',200)[0],'access_denied')
    def test_target_asin_and_title_required(self):
        page=b'<span id="productTitle">Some DVD</span><input id="ASIN" value="B000000002">'
        self.assertEqual(inspect_page(page,'B000000001',200)[0],'parse_failed')
        status,detail=inspect_page(page,'B000000002',200)
        self.assertEqual(status,'success')
        self.assertEqual(detail['classification'],'pending')
    def test_structured_movie_evidence(self):
        page=b'<span id="productTitle">Fictional Film</span><input id="ASIN" value="B000000001"><script type="application/ld+json">{"@type":"Movie"}</script>'
        self.assertEqual(inspect_page(page,'B000000001',200)[1]['classification'],'movie')
