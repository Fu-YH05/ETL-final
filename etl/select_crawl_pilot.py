"""Select a deterministic, auditable 40-product pilot from the complete manifest."""
import argparse
import csv
import json
from pathlib import Path
from .local_db import dsn

EXPECTED_RECORDS=7_911_684
STRATA=(
    ('validation_error',"has_validation_error",'review_count DESC, stable_key'),
    ('encoding_fallback',"has_fallback",'review_count DESC, stable_key'),
    ('missing_user',"has_missing_user",'review_count DESC, stable_key'),
    ('high_review_volume',"TRUE",'review_count DESC, stable_key'),
    ('single_review',"review_count=1",'stable_key'),
    ('early_reviews',"first_review < 978307200",'first_review, stable_key'),
    ('late_reviews',"last_review >= 1325376000",'last_review DESC, stable_key'),
    ('deterministic_general',"TRUE",'stable_key'),
)


def select(output_dir='data/pilot',target=40):
    if not 30<=target<=50:
        raise ValueError('pilot target must be between 30 and 50')
    import psycopg
    output=Path(output_dir)
    output.mkdir(parents=True,exist_ok=True)
    per_stratum=max(1,target//len(STRATA))
    selected=[]
    selected_asins=set()
    with psycopg.connect(dsn()) as conn:
        checkpoint=conn.execute('SELECT max(last_record) FROM load_checkpoint').fetchone()[0]
        row_count=conn.execute('SELECT count(*) FROM raw_review').fetchone()[0]
        if checkpoint!=EXPECTED_RECORDS or row_count!=EXPECTED_RECORDS:
            raise RuntimeError(f'full load incomplete: checkpoint={checkpoint}, rows={row_count}')
        conn.execute('''CREATE TEMP TABLE pilot_stats AS
            SELECT asin::text AS asin,count(*)::integer AS review_count,
              min(review_time_unix) AS first_review,max(review_time_unix) AS last_review,
              bool_or(text_encoding='latin-1-fallback') AS has_fallback,
              bool_or(cardinality(validation_errors)>0) AS has_validation_error,
              bool_or(reviewer_id IS NULL OR reviewer_id='') AS has_missing_user,
              md5(asin::text || ':pilot-v1') AS stable_key
            FROM raw_review WHERE asin IS NOT NULL GROUP BY asin''')
        columns=('asin','review_count','first_review','last_review','has_fallback',
                 'has_validation_error','has_missing_user')
        for name,predicate,order_by in STRATA:
            need=min(per_stratum,target-len(selected))
            if need<=0:
                break
            rows=conn.execute(f'''SELECT {','.join(columns)} FROM pilot_stats
                WHERE {predicate} AND NOT (asin=ANY(%s::text[])) ORDER BY {order_by} LIMIT %s''',
                (list(selected_asins),need)).fetchall()
            for row in rows:
                item=dict(zip(columns,row))
                item['stratum']=name
                selected.append(item)
                selected_asins.add(item['asin'])
        if len(selected)<target:
            rows=conn.execute(f'''SELECT {','.join(columns)} FROM pilot_stats
                WHERE NOT (asin=ANY(%s::text[])) ORDER BY stable_key LIMIT %s''',
                (list(selected_asins),target-len(selected))).fetchall()
            for row in rows:
                item=dict(zip(columns,row))
                item['stratum']='deterministic_fill'
                selected.append(item)
    fields=('asin','stratum','review_count','first_review','last_review','has_fallback',
            'has_validation_error','has_missing_user')
    with (output/'pilot_selection.csv').open('w',newline='',encoding='utf-8') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields)
        writer.writeheader()
        writer.writerows(selected)
    (output/'pilot_asins.txt').write_text('\n'.join(item['asin'] for item in selected)+'\n',encoding='utf-8')
    report=dict(rule_version='pilot-v1',target=target,selected=len(selected),
        rationale='Eight deterministic source-data strata; reserve up to ten adaptive additions if page outcomes lack movie/non-movie/box-set/template coverage.',
        strata={name:sum(item['stratum']==name for item in selected)
                for name in [*(value[0] for value in STRATA),'deterministic_fill']},
        source_rows=EXPECTED_RECORDS,output_csv=str((output/'pilot_selection.csv').resolve()))
    (output/'pilot_selection.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir',default='data/pilot')
    parser.add_argument('--target',type=int,default=40)
    args=parser.parse_args()
    select(args.output_dir,args.target)
