import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from etl import incoming_evidence, raw_hash_verify
from etl.local_db import dsn


class IncomingEvidenceValidation(unittest.TestCase):
    def test_json_batch_and_verified_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / 'data'
            data.mkdir()
            body = (b'<input id="ASIN" value="0123456789">'
                    b'<span id="productTitle">Verified Movie</span>')
            snapshot = data / 'page.html'
            snapshot.write_bytes(body)
            batch = data / 'batch.json'
            record = {
                'asin': '0123456789',
                'original_url': 'https://www.amazon.com/dp/0123456789',
                'http_status': 200,
                'fetched_at': '2026-11-06T10:00:00+08:00',
                'snapshot_path': 'data/page.html',
                'content_sha256': hashlib.sha256(body).hexdigest(),
            }
            batch.write_text(json.dumps({'records': [record]}), encoding='utf-8')
            with patch.object(incoming_evidence, 'ROOT', root):
                rows = incoming_evidence.read_batch(batch)
                item = incoming_evidence.validate_record(rows[0], batch)
            self.assertEqual(item['derived_status'], 'success')
            self.assertEqual(item['derived_detail']['title'], 'Verified Movie')

    def test_hash_mismatch_and_path_escape_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / 'data'
            data.mkdir()
            snapshot = data / 'page.html'
            snapshot.write_bytes(b'body')
            batch = data / 'batch.json'
            batch.write_text('{}', encoding='utf-8')
            base = {
                'asin': '0123456789', 'original_url': 'https://example.invalid',
                'http_status': 200, 'fetched_at': '2026-11-06T10:00:00+08:00',
            }
            with patch.object(incoming_evidence, 'ROOT', root):
                with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                    incoming_evidence.validate_record(
                        {**base, 'snapshot_path': 'data/page.html', 'content_sha256': '0' * 64}, batch)
                outside = root / 'outside.html'
                outside.write_bytes(b'body')
                with self.assertRaisesRegex(ValueError, 'under data'):
                    incoming_evidence.validate_record(
                        {**base, 'snapshot_path': str(outside)}, batch)


class RawManifestVerification(unittest.TestCase):
    def test_missing_manifest_fails_and_matching_manifest_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'movies.txt.gz'
            source.write_bytes(b'fixture')
            manifest = root / 'manifest.json'
            with patch.object(raw_hash_verify, 'ROOT', root), \
                 patch.object(raw_hash_verify, 'RAW_FILE', source), \
                 patch.object(raw_hash_verify, 'MANIFEST', manifest):
                with self.assertRaises(FileNotFoundError):
                    raw_hash_verify.run()
                raw_hash_verify.run(record=True)
                raw_hash_verify.run()


class DatabaseOverride(unittest.TestCase):
    def test_airflow_replay_database_override(self):
        with patch.dict(os.environ, {
            'ETL_DSN': 'postgresql://etl:secret@host.docker.internal:55432/etl',
            'ETL_DATABASE_OVERRIDE': 'etl_airflow_replay',
        }):
            self.assertIn('dbname=etl_airflow_replay', dsn('etl'))


if __name__ == '__main__':
    unittest.main()
