"""Evaluate public reference-repository HTML without treating it as live crawl evidence."""
import argparse
import csv
import gzip
import hashlib
import json
from collections import Counter,defaultdict
from pathlib import Path
from .crawl_products import inspect_page

ROOT=Path(__file__).resolve().parents[1]
REFERENCE_COMMIT='439cdf2072b224026ec0f1679fedfc91354b20db'
LICENSE_STATUS='reference_repository_has_no_license_file_authorization_unconfirmed'


def template_signature(body):
    markers=[]
    for marker in (b'detailBullets_feature_div',b'productDetails_techSpec_section_1',
                   b'detailBulletsWrapper_feature_div',b'imdbInfo_feature_div',b'productTitle'):
        if marker in body:
            markers.append(marker.decode())
    return '+'.join(markers) or 'unrecognized'


def evaluate(reference_dir='.reference/ETL-amazon-movies/data/crawled_html',output_dir='data/pilot/reference',select_all=False):
    folder=Path(reference_dir)
    output=Path(output_dir)
    output.mkdir(parents=True,exist_ok=True)
    files=sorted(folder.glob('*.html'))
    with gzip.open(ROOT/'data/reconciliation-v2/product_manifest.csv.gz','rt',encoding='utf-8',newline='') as stream:
        overlap={row['asin'] for row in csv.DictReader(stream)}
    rows=[]
    for path in files:
        asin=path.stem
        rows.append(dict(asin=asin,file=str(path.resolve()),size_bytes=path.stat().st_size,
            sha256='',status='not_evaluated',
            reason='',title='',classification='',template='not_scanned',
            in_complete_manifest=asin in overlap))
    if select_all:
        selected=list(rows)
    else:
        by_size=sorted(rows,key=lambda row:(row['size_bytes'],row['asin']))
        by_hash=sorted(rows,key=lambda row:hashlib.sha256((row['asin']+':reference-v1').encode()).hexdigest())
        selected=[]; chosen=set()
        for row in [*by_size[:10],*reversed(by_size[-10:]),*by_hash]:
            if row['asin'] not in chosen:
                item=row.copy(); item['selected_for_template_validation']=True
                selected.append(item); chosen.add(row['asin'])
            if len(selected)==40:
                break
    for row in selected:
        row['selected_for_template_validation']=True
        body=Path(row['file']).read_bytes()
        status,detail=inspect_page(body,row['asin'],200)
        row.update(sha256=hashlib.sha256(body).hexdigest(),status=status,reason=detail.get('reason',''),title=detail.get('title',''),
                   classification=detail.get('classification',''),template=template_signature(body))
    selected_ids={row['asin'] for row in selected}
    selected_by_id={row['asin']:row for row in selected}
    for row in rows:
        row['selected_for_template_validation']=row['asin'] in selected_ids
        if row['asin'] in selected_by_id:
            row.update({key:selected_by_id[row['asin']][key]
                        for key in ('sha256','status','reason','title','classification','template')})
    fields=('asin','file','size_bytes','sha256','status','reason','title','classification','template',
            'in_complete_manifest','selected_for_template_validation')
    with (output/'reference_snapshot_evaluation.csv').open('w',newline='',encoding='utf-8') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields)
        writer.writeheader(); writer.writerows(rows)
    (output/'reference_validation_asins.txt').write_text('\n'.join(row['asin'] for row in selected)+'\n',encoding='utf-8')
    report=dict(reference_commit=REFERENCE_COMMIT,total_snapshots=len(rows),manifest_overlap=sum(row['in_complete_manifest'] for row in rows),
        evaluated_snapshots=len(selected),unevaluated_snapshots=len(rows)-len(selected),
        reasons=dict(Counter(row['reason'] for row in selected if row['reason'])),
        selected_templates=dict(Counter(row['template'] for row in selected)),selected=len(selected),
        selected_outcomes=dict(Counter(row['status'] for row in selected)),
        selection_rule='all_snapshots' if select_all else 'stratified_40',
        license_status=LICENSE_STATUS,
        evidence_semantics='third_party_snapshot; never represented as a live request')
    (output/'reference_snapshot_evaluation.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--all',action='store_true',help='evaluate every snapshot instead of the stratified 40')
    args=parser.parse_args()
    evaluate(select_all=args.all)
