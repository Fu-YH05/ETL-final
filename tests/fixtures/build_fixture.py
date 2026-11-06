"""Build fictional, deterministic offline data. Never count it as acquired data."""
import gzip
import json
from pathlib import Path


def build(root=None):
    root = Path(root) if root else Path(__file__).parent
    root.mkdir(parents=True, exist_ok=True)
    def record(asin, user='U001', score='5.0', helpful='0/0', text='A: good movie.', stamp='946684800'):
        values = [asin,user,'同名显示名',helpful,score,stamp,'标题: 冒号保留',text]
        return ('\n'.join(f'{key}: {value}' for key,value in zip(
            ('product/productId','review/userId','review/profileName','review/helpfulness',
             'review/score','review/time','review/summary','review/text'),values))).encode('utf-8')
    first = record('B000000001', text='A: good movie.\nContinuation: retain this line.')
    entries = [first,first,record('B000000002'),record('B000000003','U002'),
               record('B000000004','U003'),record('B000000005','U004'),
               record('B000000006',''),record('B000000007','U005'),
               record('B000000008','U006'),record('B000000009',score='6'),
               record('B000000010',helpful='3/2'),
               record('B000000011',text='bad bytes') + b'\xff']
    payload = b'\r\n\r\n'.join(x.replace(b'\n',b'\r\n') for x in entries)  # Last record has no newline.
    (root/'reviews.txt').write_bytes(payload)
    (root/'reviews.txt.gz').write_bytes(gzip.compress(payload, mtime=0))
    expected = dict(synthetic=True,read_records=12,valid_records=9,quarantined_records=3,
                    distinct_products=11,distinct_nonempty_users=6,
                    same_raw_content_records=[[1,2]], invalid_records={'10':'invalid_score','11':'invalid_helpfulness','12':'invalid_utf8'})
    (root/'expected.json').write_text(json.dumps(expected,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    scenarios = dict(synthetic=True, notice='教学假设，非真实页面或外部数据；只定义集成验收输入和预期，不代表匹配程序已实现。',
        products=[
            dict(asin='B000000001',title='Harbor Light',year=1999,format='DVD',work='W1',director='N1'),
            dict(asin='B000000002',title='Harbor Light',year=1999,format='Blu-ray',work='W1',director='N1'),
            dict(asin='B000000003',title='Harbor Light',year=2010,work='W2',director='N2',case='remake_do_not_merge'),
            dict(asin='B000000004',classification='non_movie',case='DVD_cleaning_disc'),
            dict(asin='B000000005',classification='boxset',works=['W1','W2'],case='do_not_duplicate_review'),
            dict(asin='B000000006',work='W3',release_year=None,case='missing_date_keep_null'),
            dict(asin='B000000007',work='W4',year_candidates=[2001,2002],case='unresolved_conflict'),
            dict(asin='B000000008',classification='pending',crawl_status='access_denied',http_status=200,case='verification_page'),
            dict(asin='B000000009',crawl_status='not_found',http_status=404),
            dict(asin='B000000010',crawl_status='timeout'),dict(asin='B000000011',crawl_status='pending')],
        persons=[dict(raw_names=['Alex Chen','A. Chen'],external_id='synthetic:N1',expected='merge_with_shared_identity'),
                 dict(raw_names=['Alex Chen','Alex Chen'],external_ids=['synthetic:N1','synthetic:N2'],expected='do_not_merge')])
    (root/'integration_cases.json').write_text(json.dumps(scenarios,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


if __name__ == '__main__':
    build()
