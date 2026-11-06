import base64
import json
from pathlib import Path
import tempfile
import unittest
from etl.parse_reviews import run, records, parse_record, sha256
from tests.fixtures.build_fixture import build


class ParserAcceptance(unittest.TestCase):
    def setUp(self):
        # F: scratch keeps the 8 GiB free-space guard from tripping on C: temp.
        scratch = Path('F:/ETL/.runtime/test-temp')
        scratch.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.root = Path(self.tmp.name)
        build(self.root/'fixture')
        self.source = self.root/'fixture/reviews.txt.gz'
        self.out = self.root/'output'

    def tearDown(self):
        self.tmp.cleanup()

    def test_exact_counts_raw_bytes_and_fields(self):
        result = run(self.source,self.out,4)
        self.assertEqual((result['read_records'],result['valid_records'],result['quarantined_records']),(12,9,3))
        self.assertTrue(result['complete'])
        items = []
        for path in sorted(self.out.glob('batch-*/*.jsonl')):
            items.extend(json.loads(line) for line in path.read_text(encoding='utf-8').splitlines())
        original = {n:raw for n,_,_,raw in records(self.source)}
        for item in items:
            self.assertEqual(base64.b64decode(item['raw_base64']),original[item['record_no']])
        first = next(i for i in items if i['record_no']==1)
        self.assertEqual(first['normalized']['review_time_utc'],'2000-01-01T00:00:00+00:00')
        self.assertIsNone(first['normalized']['helpfulness_ratio'])
        self.assertEqual(first['fields']['review/text'],'A: good movie.\nContinuation: retain this line.')
        self.assertEqual(len({i['source_review_id'] for i in items}),12)
        self.assertEqual(len({i['normalized']['asin'] for i in items}),11)
        self.assertEqual(len({i['normalized']['reviewer_id'] for i in items if i['normalized']['reviewer_id']}),6)
        for n, reason in ((10,'invalid_score'),(11,'invalid_helpfulness'),(12,'invalid_utf8')):
            self.assertIn(reason,next(i for i in items if i['record_no']==n)['errors'])

    def test_resume_idempotence_and_uncommitted_batch(self):
        part = run(self.source,self.out,4,max_batches=1)
        self.assertFalse(part['complete'])
        pending = self.out/'.pending-batch'
        pending.mkdir()
        (pending/'partial').write_text('interrupted')
        resumed = run(self.source,self.out,4)
        hashes = {str(p.relative_to(self.out)):sha256(p) for p in self.out.glob('batch-*/*')}
        self.assertEqual(resumed,run(self.source,self.out,4))
        self.assertEqual(hashes,{str(p.relative_to(self.out)):sha256(p) for p in self.out.glob('batch-*/*')})
        fresh = run(self.source,self.root/'fresh',4)
        self.assertEqual(fresh,resumed)

    def test_corrupt_batch_rejected(self):
        run(self.source,self.out,4)
        (self.out/'batch-00000001/valid.jsonl').write_text('corrupt')
        with self.assertRaisesRegex(ValueError,'Corrupted'):
            run(self.source,self.out,4)

    def test_changed_input_or_batch_size_rejected(self):
        run(self.source,self.out,4)
        with self.assertRaises(ValueError):
            run(self.source,self.out,5)
        build(self.root/'other')
        other = self.root/'other/reviews.txt'
        other.write_bytes(other.read_bytes()+b'\n\nunknown: x')
        with self.assertRaises(ValueError):
            run(other,self.out,4)

    def test_missing_duplicate_fields_and_empty_file(self):
        item = parse_record('0'*64,1,1,2,b'product/productId: B000000001\nproduct/productId: B000000002')
        self.assertEqual(item['status'],'quarantined')
        self.assertIn('duplicate_field:product/productId',item['errors'])
        empty = self.root/'empty.txt'
        empty.write_bytes(b'\n\n')
        self.assertEqual(run(empty,self.out)['read_records'],0)


if __name__ == '__main__':
    unittest.main()
