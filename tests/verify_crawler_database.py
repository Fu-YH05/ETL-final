"""Exercise crawler writes against the isolated compact acceptance database."""
import json
from pathlib import Path
import psycopg
import etl.crawl_products as collector
from etl.local_db import dsn


class AllowPolicy:
    def crawl_delay(self,_agent):
        return 0
    def can_fetch(self,_agent,_url):
        return True


def verify():
    asin='B000000001'
    database='etl_compact_acceptance'
    with psycopg.connect(dsn(database),autocommit=True) as conn:
        conn.execute('TRUNCATE crawl_attempt,source_record,crawl_manifest,product_edition,etl_run CASCADE')
        conn.execute('INSERT INTO product_edition(product_id) VALUES (%s)',(asin,))
        conn.execute("INSERT INTO crawl_manifest(asin,original_url) VALUES (%s,%s)",
                     (asin,f'https://www.amazon.com/dp/{asin}'))
    old_policy,old_fetch,old_snapshot,old_sleep=(collector.policy,collector.fetch,collector.snapshot,collector.time.sleep)
    try:
        collector.policy=lambda:(AllowPolicy(),{'evidence':'fixture-robots'})
        collector.fetch=lambda _url:(200,
            b'<span id="productTitle">Pilot Movie DVD</span><input id="ASIN" value="B000000001"><script type="application/ld+json">{"@type":"Movie"}</script>',
            f'https://www.amazon.com/dp/{asin}',{})
        collector.snapshot=lambda _body,_metadata:('a'*64,Path('fixture.html.gz'),Path('fixture.json'))
        collector.time.sleep=lambda _seconds:None
        collector.crawl(limit=1,delay=3,asins=[asin],database=database)
    finally:
        collector.policy,collector.fetch,collector.snapshot,collector.time.sleep=(old_policy,old_fetch,old_snapshot,old_sleep)
    with psycopg.connect(dsn(database)) as conn:
        row=conn.execute('''SELECT m.status,m.attempts,p.title_raw,p.classification,
            (SELECT count(*) FROM crawl_attempt),(SELECT count(*) FROM source_record)
            FROM crawl_manifest m JOIN product_edition p ON p.product_id=m.asin WHERE m.asin=%s''',(asin,)).fetchone()
    expected=('success',1,'Pilot Movie DVD','movie',1,1)
    if row!=expected:
        raise AssertionError((row,expected))
    result=dict(status='passed',database=database,asin=asin,crawl_attempts=1,source_records=1,
                compact_schema_write='passed')
    Path('data/audit/crawler_compact_acceptance.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))


if __name__=='__main__':
    verify()
