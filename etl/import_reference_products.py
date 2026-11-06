"""Import only the selected public reference snapshots with explicit third-party provenance."""
import csv
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from uuid import NAMESPACE_URL,uuid5
from .local_db import dsn

COMMIT='439cdf2072b224026ec0f1679fedfc91354b20db'
RULE='reference-product-v1'


def clean_label(value):
    return ' '.join(value.replace('\u200e','').replace('\u200f','').replace('\xa0',' ').replace(':',' ').split()).lower()


def clean_value(value):
    return ' '.join(value.replace('\u200e','').replace('\u200f','').replace('\xa0',' ').split())


def parse_date(value):
    if not value:
        return None,'unknown'
    for pattern,precision in (('%B %d, %Y','day'),('%b %d, %Y','day'),('%B %Y','month'),('%Y','year')):
        try:
            parsed=datetime.strptime(value,pattern).date()
            return parsed,precision
        except ValueError:
            pass
    return None,'unknown'


def extract(path):
    from bs4 import BeautifulSoup
    body=Path(path).read_bytes()
    soup=BeautifulSoup(body,'html.parser')
    title_node=soup.find(id='productTitle')
    title=clean_value(title_node.get_text(' ',strip=True)) if title_node else ''
    details={}
    for item in soup.select('#detailBullets_feature_div li'):
        label=item.select_one('.a-text-bold')
        if not label:
            continue
        name=clean_label(label.get_text(' ',strip=True))
        label.extract()
        value=clean_value(item.get_text(' ',strip=True))
        if name and value:
            details.setdefault(name,[]).append(value)
    for row in soup.select('#productDetails_detailBullets_sections1 tr, #productDetails_techSpec_section_1 tr'):
        label=row.find('th'); value=row.find('td')
        if label and value:
            name=clean_label(label.get_text(' ',strip=True))
            text=clean_value(value.get_text(' ',strip=True))
            if name and text:
                details.setdefault(name,[]).append(text)
    def first(*labels):
        for label in labels:
            values=details.get(label)
            if values:
                return values[0]
        return None
    release_raw=first('release date')
    release_date,release_precision=parse_date(release_raw)
    media=first('media format','format')
    if not media:
        match=re.search(r'\[(VHS|DVD|Blu-ray)\]',title,re.I)
        media=match.group(1) if match else None
    def values(value):
        return [part.strip() for part in re.split(r'[,;/]',value or '') if part.strip()]
    cut_match=re.search(r'\(([^)]*(?:edition|cut|unrated)[^)]*)\)',title,re.I)
    normalized=dict(title=title,media_format=media,languages=values(first('language','languages')),
        subtitles=values(first('subtitles')),region_code=first('region'),cut_name=cut_match.group(1) if cut_match else None,
        publisher=first('studio','publisher'),product_release_date=release_date.isoformat() if release_date else None,
        product_release_precision=release_precision,director_raw=first('director','directors'),
        actors_raw=first('actors','starring'),genre_raw=first('genre'),details=details)
    return body,normalized


def import_selected(evaluation='data/pilot/reference/reference_snapshot_evaluation.csv'):
    import psycopg
    from psycopg.types.json import Jsonb
    rows=list(csv.DictReader(Path(evaluation).open(encoding='utf-8')))
    skipped=[dict(asin=row['asin'],status=row['status'],reason=row['reason']) for row in rows
             if row['selected_for_template_validation'].lower()=='true' and row['status']!='success']
    selected=[row for row in rows
              if row['selected_for_template_validation'].lower()=='true' and row['status']=='success']
    counters=dict(products=0,source_records=0,assertions=0,with_director=0,with_actors=0,
                  skipped_evaluation_failures=len(skipped))
    extracted=[]
    with psycopg.connect(dsn(),autocommit=True) as conn:
        with conn.transaction():
            for row in selected:
                asin=row['asin']; path=Path(row['file']); body,item=extract(path)
                digest=hashlib.sha256(body).hexdigest()
                source_id=uuid5(NAMESPACE_URL,f'amazon-reference:{COMMIT}:{asin}:{digest}')
                locator=dict(repository='https://github.com/ReisenCW/ETL-amazon-movies',commit=COMMIT,
                    repository_path=f'data/crawled_html/{asin}.html',original_url=f'https://www.amazon.com/dp/{asin}',
                    evidence_semantics='third_party_snapshot_not_live_crawl')
                conn.execute('''INSERT INTO source_record(source_record_id,source_type,locator,raw_hash,snapshot_path)
                    VALUES (%s,'reference_product_page',%s,%s,%s) ON CONFLICT(source_record_id) DO NOTHING''',
                    (source_id,Jsonb(locator),digest,str(path.resolve())))
                counters['source_records']+=1
                conn.execute('''UPDATE product_edition SET title_raw=coalesce(title_raw,%s),
                    media_format=coalesce(media_format,%s),languages=coalesce(languages,%s),
                    subtitles=coalesce(subtitles,%s),region_code=coalesce(region_code,%s),
                    cut_name=coalesce(cut_name,%s),publisher=coalesce(publisher,%s),
                    product_release_date=coalesce(product_release_date,%s),
                    product_release_precision=coalesce(product_release_precision,%s),
                    classification_evidence=coalesce(classification_evidence,%s),
                    missing_reason=CASE WHEN %s THEN 'reference_snapshot_has_no_structured_product_details' ELSE missing_reason END
                    WHERE product_id=%s''',
                    (item['title'] or None,item['media_format'],item['languages'] or None,item['subtitles'] or None,
                     item['region_code'],item['cut_name'],item['publisher'],item['product_release_date'],
                     item['product_release_precision'],Jsonb(dict(source_record_id=str(source_id),rule_version=RULE,
                     note='imdbInfo div presence alone is not movie classification evidence')),
                     not bool(item['details']),asin))
                fields={key:value for key,value in item.items() if key!='details' and value not in (None,'',[])}
                fields['product_details']=item['details']
                for field,value in fields.items():
                    assertion_id=uuid5(NAMESPACE_URL,f'{source_id}:{field}:')
                    conn.execute('''INSERT INTO field_assertion(assertion_id,entity_type,entity_id,field_name,
                        raw_value,normalized_value,source_record_id,rule_version,confidence,quality_status)
                        VALUES (%s,'product',%s,%s,%s,%s,%s,%s,%s,'observed')
                        ON CONFLICT(assertion_id) DO UPDATE SET raw_value=excluded.raw_value,
                        normalized_value=excluded.normalized_value,rule_version=excluded.rule_version''',
                        (assertion_id,asin,field,Jsonb(value),Jsonb(value),source_id,RULE,1.0))
                    counters['assertions']+=1
                counters['products']+=1
                counters['with_director']+=bool(item['director_raw'])
                counters['with_actors']+=bool(item['actors_raw'])
                extracted.append(dict(asin=asin,source_record_id=str(source_id),**item))
    output=Path('data/pilot/reference/reference_product_import.json')
    output.write_text(json.dumps(dict(reference_commit=COMMIT,rule_version=RULE,counters=counters,
        skipped=skipped,
        license_status='reference_repository_has_no_license_file_authorization_unconfirmed',
        evidence_semantics='third_party_snapshot_not_live_crawl',products=extracted),ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(counters))


if __name__=='__main__':
    import_selected()
