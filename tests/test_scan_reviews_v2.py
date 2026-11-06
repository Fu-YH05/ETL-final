import gzip
from pathlib import Path
import tempfile
import unittest
from etl.scan_reviews_v2 import scan


class FullScanV2Acceptance(unittest.TestCase):
    def test_blank_line_inside_record_is_not_a_boundary(self):
        content = (b"product/productId: B000000001\nreview/userId: U1\nreview/profileName: Name\n\n"
                   b"review/helpfulness: 0/0\nreview/score: 5.0\nreview/time: 946684800\n"
                   b"review/summary: Summary\nreview/text: Body\n\nparagraph\n"
                   b"product/productId: B000000002\nreview/userId: U2\nreview/profileName: Other\n"
                   b"review/helpfulness: 1/1\nreview/score: 4.0\nreview/time: 946684801\n"
                   b"review/summary: Other\nreview/text: Text\n")
        with tempfile.TemporaryDirectory(dir='F:/ETL/.runtime/test-temp') as directory:
            source = Path(directory) / 'fixture.gz'
            source.write_bytes(gzip.compress(content, mtime=0))
            result = scan(source, Path(directory) / 'out')
            self.assertEqual(result['read_records'], 2)
            self.assertEqual(result['valid_records'], 2)
            self.assertEqual(result['distinct_products'], 2)
            self.assertEqual(result['distinct_nonempty_users'], 2)


if __name__ == '__main__':
    unittest.main()
