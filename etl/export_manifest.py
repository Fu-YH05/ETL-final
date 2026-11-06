"""Export actual full-source counts and the complete product collection manifest."""
import csv
import json
from datetime import datetime,timezone
from pathlib import Path
from .local_db import dsn


def export():
    import psycopg
    root=Path(__file__).resolve().parents[1]/'data'
    with psycopg.connect(dsn()) as conn:
        with conn.cursor(name='manifest_export') as cursor:
            cursor.execute('''SELECT c.asin,c.original_url,a.final_url,c.status,a.http_status,
                coalesce(a.attempt_no,0),a.fetched_at,s.snapshot_path,s.raw_sha256,a.mode,c.reason,c.updated_at
                FROM crawl_manifest c LEFT JOIN LATERAL
                (SELECT * FROM crawl_attempt WHERE asin=c.asin ORDER BY attempt_no DESC LIMIT 1) a ON true
                LEFT JOIN source_record s ON s.source_record_id=a.source_record_id ORDER BY c.asin''')
            with (root/'product_manifest.csv').open('w',encoding='utf-8-sig',newline='') as stream:
                writer=csv.writer(stream)
                writer.writerow(['asin','original_url','final_url','status','http_status','attempts',
                    'fetched_at','snapshot_path','content_hash','crawl_mode','reason','updated_at'])
                writer.writerows(cursor)
        values=conn.execute('''SELECT count(*),count(*) FILTER(WHERE parse_status='valid'),
            count(*) FILTER(WHERE parse_status='quarantined'),
            count(DISTINCT nullif(fields->>'review/userId','')) FROM raw_review''').fetchone()
        products=conn.execute('SELECT count(*) FROM crawl_manifest').fetchone()[0]
        statuses=dict(conn.execute('SELECT status,count(*) FROM crawl_manifest GROUP BY status').fetchall())
        report=dict(read_records=values[0],valid_records=values[1],quarantined_records=values[2],
                    distinct_nonempty_users=values[3],distinct_products=products,collection_statuses=statuses,
                    reference_counts=dict(reviews=7911684,products=253059,users=889176))
        report['reference_differences']=dict(reviews=values[0]-7911684,products=products-253059,users=values[3]-889176)
        report['quarantine_reasons']=dict(conn.execute('''SELECT e.reason,count(*) FROM quarantine_record q
            CROSS JOIN LATERAL jsonb_array_elements_text(q.reasons) e(reason) GROUP BY e.reason''').fetchall())
        report['generated_at']=datetime.now(timezone.utc).isoformat()
        assert values[0] == values[1]+values[2]
        assert products == sum(statuses.values())
        (root/'full_statistics.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        print(json.dumps(report))


if __name__=='__main__':
    export()
