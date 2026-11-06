"""Build blinded movie/person pair sheets from snapshots excluded from development."""
import csv
import gzip
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from .import_reference_products import clean_label,clean_value
from .match_imdb_candidates import norm,variants,integer,ALLOWED_TYPES
from .crawl_products import inspect_page

ROOT=Path(__file__).resolve().parents[1]
RULE='independent-eval-v1'


def split_names(value):
    return [part.strip() for part in re.split(r'[,;]',value or '') if part.strip()]


def fast_product(path):
    from bs4 import BeautifulSoup
    body=Path(path).read_bytes()
    status,detail=inspect_page(body,Path(path).stem,200)
    if status!='success': return None
    lower=body.lower(); position=lower.find(b'detailbullets_feature_div')
    chunk=body[max(0,position-1000):position+40000] if position>=0 else b''
    soup=BeautifulSoup(chunk,'html.parser')
    values={}
    for item in soup.select('li'):
        label=item.select_one('.a-text-bold')
        if not label: continue
        name=clean_label(label.get_text(' ',strip=True)); label.extract()
        value=clean_value(item.get_text(' ',strip=True))
        if name and value: values.setdefault(name,value)
    return dict(asin=Path(path).stem,title=detail['title'],
                director_raw=values.get('director') or values.get('directors'),
                actors_raw=values.get('actors') or values.get('starring'))


def build(target_pairs=100):
    output=ROOT/'data/evaluation'; output.mkdir(parents=True,exist_ok=True)
    development={row['asin'] for row in csv.DictReader(
        Path('data/pilot/reference/reference_snapshot_evaluation.csv').open(encoding='utf-8'))
        if row['selected_for_template_validation'].lower()=='true'}
    product_cache=output/'evaluation_products_v1.json'
    if product_cache.exists():
        products=json.loads(product_cache.read_text(encoding='utf-8'))
        print(json.dumps(dict(stage='products',status='resumed',count=len(products))),flush=True)
    else:
        folder=ROOT/'.reference/ETL-amazon-movies/data/crawled_html'
        eligible=[]
        for path in folder.glob('*.html'):
            if path.stem in development: continue
            if b'detailBullets_feature_div' in path.read_bytes(): eligible.append(path)
        eligible.sort(key=lambda path:hashlib.sha256((path.stem+':independent-eval-v1').encode()).hexdigest())
        products=[]
        for path in eligible[:130]:
            item=fast_product(path)
            if item: products.append(item)
        product_cache.write_text(json.dumps(products,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(dict(stage='products',status='created',count=len(products))),flush=True)
    variant_map=defaultdict(set); product_map={item['asin']:item for item in products}
    for item in products:
        for value in variants(item['title']): variant_map[value].add(item['asin'])
    work_matches=defaultdict(dict); works={}
    basics=ROOT/'data/external/title.basics.tsv.gz'
    with gzip.open(basics,'rt',encoding='utf-8',errors='replace',newline='') as stream:
        for row in csv.DictReader(stream,delimiter='\t'):
            if row['titleType'] not in ALLOWED_TYPES: continue
            primary,original=norm(row['primaryTitle']),norm(row['originalTitle'])
            asins=variant_map.get(primary,set()) | variant_map.get(original,set())
            if not asins: continue
            works[row['tconst']]=dict(tconst=row['tconst'],work_type=row['titleType'],
                primary_title=row['primaryTitle'],original_title=row['originalTitle'],start_year=integer(row['startYear']))
            for asin in asins:
                basis=[]; product_variants=variants(product_map[asin]['title'])
                if primary in product_variants: basis.append('primary_exact')
                if original in product_variants: basis.append('original_exact')
                work_matches[asin][row['tconst']]=basis
    print(json.dumps(dict(stage='movie_candidates',works=len(works),products=len(work_matches))),flush=True)
    movie_rows=[]
    for asin,matches in work_matches.items():
        product=product_map[asin]
        years={int(value) for value in re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)',product['title'])}
        scored=[]
        for tconst,bases in matches.items():
            work=works[tconst]
            features=dict(title_basis=bases,explicit_year=bool(years and work['start_year'] in years))
            score=(0.55 if 'primary_exact' in bases else 0.50)+0.10
            score+=0.15 if features['explicit_year'] else 0
            scored.append((min(score,1),tconst,features))
        scored.sort(key=lambda value:(-value[0],value[1]))
        for rank,(score,tconst,features) in enumerate(scored,1):
            work=works[tconst]
            movie_rows.append(dict(evaluation_id=hashlib.sha256(f'movie:{asin}:{tconst}'.encode()).hexdigest()[:16],
                split=RULE,asin=asin,amazon_title=product['title'],candidate_tconst=tconst,
                candidate_title=work['primary_title'],candidate_year=work['start_year'] or '',candidate_type=work['work_type'],
                candidate_rank=rank,system_score=f'{score:.3f}',features=json.dumps(features,ensure_ascii=False),
                gold_label='',annotator='',annotation_rationale=''))
    movie_rows.sort(key=lambda row:(row['candidate_rank']!=1,
        hashlib.sha256(row['evaluation_id'].encode()).hexdigest()))
    movie_rows=movie_rows[:target_pairs]
    raw_people=[]; targets=defaultdict(list); surname_targets=defaultdict(set)
    for product in products:
        for role,values in (('director',split_names(product['director_raw'])),('cast',split_names(product['actors_raw']))):
            for raw_name in values:
                key=norm(raw_name)
                if not key: continue
                item=dict(asin=product['asin'],role=role,raw_name=raw_name,key=key)
                raw_people.append(item); targets[key].append(item); surname_targets[key.split()[-1]].add(key)
    exact=defaultdict(list); hard={}
    names=ROOT/'data/external/name.basics.tsv.gz'
    with gzip.open(names,'rt',encoding='utf-8',errors='replace',newline='') as stream:
        for row in csv.DictReader(stream,delimiter='\t'):
            key=norm(row['primaryName'])
            if key in targets:
                exact[key].append((row['nconst'],row['primaryName']))
            tokens=key.split()
            if not tokens or tokens[-1] not in surname_targets: continue
            for target in surname_targets[tokens[-1]]:
                if key==target: continue
                rank=hashlib.sha256(f'{target}:{row["nconst"]}'.encode()).hexdigest()
                if target not in hard or rank<hard[target][0]: hard[target]=(rank,row['nconst'],row['primaryName'])
    print(json.dumps(dict(stage='person_candidates',raw_names=len(raw_people),exact_name_keys=len(exact))),flush=True)
    person_rows=[]
    for item in raw_people:
        alternatives=[(1.0,nconst,name,True,True) for nconst,name in exact.get(item['key'],[])]
        if item['key'] in hard:
            _rank,nconst,name=hard[item['key']]; alternatives.append((0.4,nconst,name,False,True))
        alternatives.sort(key=lambda value:(-value[0],value[1]))
        for rank,(score,nconst,candidate_name,is_exact,surname) in enumerate(alternatives[:2],1):
            person_rows.append(dict(evaluation_id=hashlib.sha256(f'person:{item["asin"]}:{item["role"]}:{item["raw_name"]}:{nconst}'.encode()).hexdigest()[:16],
                split=RULE,asin=item['asin'],role=item['role'],amazon_raw_name=item['raw_name'],candidate_nconst=nconst,
                candidate_name=candidate_name,candidate_rank=rank,system_score=f'{score:.3f}',
                features=json.dumps(dict(exact_normalized_name=is_exact,surname_overlap=surname),ensure_ascii=False),
                gold_label='',annotator='',annotation_rationale=''))
    person_rows.sort(key=lambda row:(row['candidate_rank']!=1,
        hashlib.sha256(row['evaluation_id'].encode()).hexdigest()))
    person_rows=person_rows[:target_pairs]
    if len(movie_rows)<target_pairs or len(person_rows)<target_pairs:
        raise RuntimeError(f'insufficient independent pairs: movies={len(movie_rows)}, people={len(person_rows)}')
    def write(name,rows):
        with (output/name).open('w',newline='',encoding='utf-8-sig') as stream:
            writer=csv.DictWriter(stream,fieldnames=rows[0].keys()); writer.writeheader(); writer.writerows(rows)
    write('movie_pairs_v1.csv',movie_rows); write('person_pairs_v1.csv',person_rows)
    manifest=dict(rule_version=RULE,development_asins=len(development),evaluation_products=len(products),
        development_overlap=len(development & {item['asin'] for item in products}),movie_pairs=len(movie_rows),
        person_pairs=len(person_rows),gold_label_status='pending_independent_human_annotation',
        label_values=['match','not_match','uncertain'],
        instruction='Annotators must not consult system_score when deciding; label from source evidence and record rationale.')
    (output/'evaluation_manifest_v1.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(manifest,ensure_ascii=False))


if __name__=='__main__':
    build()
