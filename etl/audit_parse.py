"""Audit quarantined batch records without changing source records or counts."""
import collections
import gzip
import json
from pathlib import Path


def audit(root=Path('data/parsed/amazon-v1')):
    counts=collections.Counter()
    missing_product=[]
    rows=0
    for batch in sorted(root.glob('batch-*')):
        for path in batch.glob('quarantine.jsonl*'):
            opener=gzip.open if path.suffix=='.gz' else open
            with opener(path,'rt',encoding='utf-8') as stream:
                for line in stream:
                    item=json.loads(line)
                    rows+=1
                    counts.update(item['errors'])
                    if 'missing_field:product/productId' in item['errors']:
                        missing_product.append({key:item[key] for key in ('record_no','line_start','line_end','errors')})
    result=dict(quarantined_records=rows,error_counts=dict(counts),
                missing_product_records=missing_product,
                note='Counts are diagnostic only; no records reclassified or removed')
    out=Path('data/audit')
    out.mkdir(parents=True,exist_ok=True)
    (out/'parse_exception_summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':
    audit()
