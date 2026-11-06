r"""任务 8：逻辑评论去重与 ReviewMapping 重建（可重入）。

规则（review-dedup-v2，保守，作业口径）：
  仅当 asin + reviewer_id（非空）+ 规范化文本 + review_time_unix + score 全部一致
  时折叠为同一逻辑评论；组内最早的（source_file_id, record_no）为主记录，其余
  映射到同一 logical_review_id（reason='exact_duplicate'）。
  reviewer_id 为空的记录缺身份证据，一律保留为独立逻辑评论（reason='unique'）。
  其余每条 raw_review 自成逻辑评论。

logical_review_id 确定性生成：md5('review-logical:' || 'sfid:recno'（组内最小键）)
的十六进制转 uuid。全量重建：TRUNCATE review_mapping 后重算，幂等。
"""
import json
import os
from datetime import datetime, timezone
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from .local_db import dsn

RULE = 'review-dedup-v2'

BUILD_SQL = '''
INSERT INTO review_mapping(logical_review_id, source_file_id, record_no,
                           is_primary, reason, rule_version, confidence)
SELECT md5('review-logical:' || g.min_key)::uuid,
       r.source_file_id, r.record_no,
       (r.source_file_id::text || ':' || r.record_no::text) = g.min_key,
       CASE WHEN g.n = 1 THEN 'unique'
            WHEN (r.source_file_id::text || ':' || r.record_no::text) = g.min_key THEN 'primary'
            ELSE 'exact_duplicate' END,
       %(rule)s,
       CASE WHEN g.n = 1 THEN 1.00 ELSE 0.90 END
FROM raw_review r
JOIN (SELECT COALESCE(asin, '') AS asin_key,
             NULLIF(reviewer_id, '') AS reviewer_key,
             text_norm_hash, review_time_unix, score,
             count(*) AS n,
             (array_agg(source_file_id::text || ':' || record_no::text
                        ORDER BY source_file_id, record_no))[1] AS min_key
      FROM raw_review
      WHERE text_norm_hash IS NOT NULL AND NULLIF(reviewer_id, '') IS NOT NULL
      GROUP BY 1, 2, 3, 4, 5) g
  ON COALESCE(r.asin, '') = g.asin_key
 AND NULLIF(r.reviewer_id, '') = g.reviewer_key
 AND r.text_norm_hash = g.text_norm_hash
 AND r.review_time_unix IS NOT DISTINCT FROM g.review_time_unix
 AND r.score IS NOT DISTINCT FROM g.score
'''


def run(database='etl'):
    run_id = uuid4()
    started = datetime.now(timezone.utc)
    with psycopg.connect(dsn(database), autocommit=True) as conn:
        with conn.transaction():
            conn.execute('''INSERT INTO etl_run(run_id,job_name,rule_version,status,started_at)
                VALUES (%s,'dedupe_reviews',%s,'running',%s)''', (run_id, RULE, started))
            conn.execute('TRUNCATE review_mapping')
            conn.execute(BUILD_SQL, {'rule': RULE})
            raw = conn.execute('SELECT count(*) FROM raw_review').fetchone()[0]
            mapped = conn.execute('SELECT count(*) FROM review_mapping').fetchone()[0]
            logical = conn.execute('SELECT count(DISTINCT logical_review_id) FROM review_mapping').fetchone()[0]
            by_reason = dict(conn.execute('''SELECT reason, count(*) FROM review_mapping
                GROUP BY reason ORDER BY reason''').fetchall())
            examples = conn.execute('''SELECT rm.logical_review_id::text, count(*),
                (SELECT r.asin FROM raw_review r
                 JOIN review_mapping m2 ON m2.source_file_id=r.source_file_id
                   AND m2.record_no=r.record_no
                 WHERE m2.logical_review_id=rm.logical_review_id AND m2.is_primary LIMIT 1)
                FROM review_mapping rm WHERE rm.reason='exact_duplicate'
                GROUP BY rm.logical_review_id HAVING count(*)>1
                ORDER BY count(*) DESC LIMIT 3''').fetchall()
            counters = dict(raw=raw, mapped=mapped, logical=logical,
                            duplicates=raw - logical, dup_rate=round((raw - logical) / raw, 6) if raw else 0,
                            by_reason=by_reason,
                            implementation_version=RULE,
                            orchestrator_run_id=os.environ.get('ETL_ORCHESTRATOR_RUN_ID'))
            conn.execute('''UPDATE etl_run SET status='success',finished_at=%s,counters=%s
                WHERE run_id=%s''', (datetime.now(timezone.utc), Jsonb(counters), run_id))
    out_dir = os.environ.get('ETL_REPORT_SUBDIR')
    report = dict(run_id=str(run_id), database=database, status='success',
                  started_at=started.isoformat(),
                  finished_at=datetime.now(timezone.utc).isoformat(),
                  example_duplicate_groups=examples, **counters)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, default=str))
    return 0


if __name__ == '__main__':
    import argparse
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    args = parser.parse_args()
    sys.exit(run(args.database))
