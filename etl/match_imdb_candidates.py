"""Targeted IMDb candidate generation for the 40 evidenced Amazon products."""
import csv
import gzip
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from uuid import NAMESPACE_URL,uuid5
from .local_db import dsn
from .product_movie import PRODUCT_MOVIE_UPSERT

ROOT=Path(__file__).resolve().parents[1]
RULE='imdb-candidate-v1'
ALLOWED_TYPES={'movie','short','tvMovie','tvSeries','tvMiniSeries','tvEpisode','video','tvSpecial'}

CANDIDATE_UPSERT = '''INSERT INTO external_work_candidate(product_id,external_source,external_id,
    source_record_id,work_type,primary_title,original_title,start_year,genres,score,
    decision_status,evidence,rule_version) VALUES (%s,'imdb',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
    ON CONFLICT(product_id,external_source,external_id) DO UPDATE SET
    score=GREATEST(external_work_candidate.score, excluded.score),
    decision_status=CASE
        WHEN external_work_candidate.score > excluded.score
          OR (external_work_candidate.score = excluded.score AND external_work_candidate.decision_status='auto_link')
        THEN external_work_candidate.decision_status ELSE excluded.decision_status END,
    evidence=CASE
        WHEN external_work_candidate.score > excluded.score
          OR (external_work_candidate.score = excluded.score AND external_work_candidate.decision_status='auto_link')
        THEN external_work_candidate.evidence ELSE excluded.evidence END,
    rule_version=CASE
        WHEN external_work_candidate.score > excluded.score
          OR (external_work_candidate.score = excluded.score AND external_work_candidate.decision_status='auto_link')
        THEN external_work_candidate.rule_version ELSE excluded.rule_version END,
    source_record_id=CASE
        WHEN external_work_candidate.score > excluded.score
          OR (external_work_candidate.score = excluded.score AND external_work_candidate.decision_status='auto_link')
        THEN external_work_candidate.source_record_id ELSE excluded.source_record_id END,
    work_type=CASE
        WHEN external_work_candidate.score > excluded.score
          OR (external_work_candidate.score = excluded.score AND external_work_candidate.decision_status='auto_link')
        THEN external_work_candidate.work_type ELSE excluded.work_type END,
    primary_title=CASE
        WHEN external_work_candidate.score > excluded.score
          OR (external_work_candidate.score = excluded.score AND external_work_candidate.decision_status='auto_link')
        THEN external_work_candidate.primary_title ELSE excluded.primary_title END,
    original_title=CASE
        WHEN external_work_candidate.score > excluded.score
          OR (external_work_candidate.score = excluded.score AND external_work_candidate.decision_status='auto_link')
        THEN external_work_candidate.original_title ELSE excluded.original_title END,
    start_year=CASE
        WHEN external_work_candidate.score > excluded.score
          OR (external_work_candidate.score = excluded.score AND external_work_candidate.decision_status='auto_link')
        THEN external_work_candidate.start_year ELSE excluded.start_year END,
    genres=CASE
        WHEN external_work_candidate.score > excluded.score
          OR (external_work_candidate.score = excluded.score AND external_work_candidate.decision_status='auto_link')
        THEN external_work_candidate.genres ELSE excluded.genres END
    RETURNING decision_status, score, evidence, rule_version'''


def norm(value):
    value=unicodedata.normalize('NFKD',value or '')
    value=''.join(ch for ch in value if not unicodedata.combining(ch)).casefold().replace('&',' and ')
    return ' '.join(re.sub(r'[^a-z0-9]+',' ',value).split())


def variants(title):
    values={norm(title)}
    stripped=re.sub(r'\[[^]]*(?:vhs|dvd|blu-ray|video)[^]]*\]',' ',title,flags=re.I)
    stripped=re.sub(r'\([^)]*(?:edition|cut|unrated|widescreen|fullscreen)[^)]*\)',' ',stripped,flags=re.I)
    values.add(norm(stripped))
    return {value for value in values if value}


def integer(value):
    return int(value) if value and value!='\\N' and value.isdigit() else None


def evidence(path):
    value=json.loads(Path(str(path)+'.download.json').read_text(encoding='utf-8'))
    return value['sha256']


def source_id(dataset,external_id,line_hash):
    return uuid5(NAMESPACE_URL,f'imdb:{dataset}:{external_id}:{line_hash}')


def run(import_report='data/pilot/reference/reference_product_import.json'):
    products=json.loads(Path(import_report).read_text(encoding='utf-8'))['products']
    product_by_asin={item['asin']:item for item in products}
    variant_map=defaultdict(set)
    for item in products:
        for value in variants(item['title']):
            variant_map[value].add(item['asin'])
    basics=ROOT/'data/external/title.basics.tsv.gz'
    candidates={}
    matches=defaultdict(dict)
    with gzip.open(basics,'rt',encoding='utf-8',errors='replace',newline='') as stream:
        reader=csv.DictReader(stream,delimiter='\t')
        for line_no,row in enumerate(reader,2):
            if row['titleType'] not in ALLOWED_TYPES:
                continue
            primary,original=norm(row['primaryTitle']),norm(row['originalTitle'])
            asins=variant_map.get(primary,set()) | variant_map.get(original,set())
            if not asins:
                continue
            raw='\t'.join(row.values()).encode('utf-8')
            line_hash=hashlib.sha256(raw).hexdigest()
            data=dict(tconst=row['tconst'],work_type=row['titleType'],primary_title=row['primaryTitle'],
                original_title=row['originalTitle'],start_year=integer(row['startYear']),
                genres=[] if row['genres']=='\\N' else row['genres'].split(','),line_no=line_no,line_hash=line_hash)
            candidates[row['tconst']]=data
            for asin in asins:
                basis=[]
                if primary in variants(product_by_asin[asin]['title']): basis.append('primary_exact')
                if original in variants(product_by_asin[asin]['title']): basis.append('original_exact')
                matches[asin][row['tconst']]=basis
    candidate_ids=set(candidates)
    crews={}; credit_rows=[]; person_ids=set()
    crew_path=ROOT/'data/external/title.crew.tsv.gz'
    with gzip.open(crew_path,'rt',encoding='utf-8',errors='replace',newline='') as stream:
        reader=csv.DictReader(stream,delimiter='\t')
        for line_no,row in enumerate(reader,2):
            if row['tconst'] not in candidate_ids: continue
            directors=[] if row['directors']=='\\N' else row['directors'].split(',')
            raw='\t'.join(row.values()).encode('utf-8'); line_hash=hashlib.sha256(raw).hexdigest()
            crews[row['tconst']]=directors; person_ids.update(directors)
            for person in directors:
                credit_rows.append(dict(tconst=row['tconst'],nconst=person,category='director',ordering=None,
                    dataset='title.crew',line_no=line_no,line_hash=line_hash))
    principals_path=ROOT/'data/external/title.principals.tsv.gz'
    with gzip.open(principals_path,'rt',encoding='utf-8',errors='replace',newline='') as stream:
        reader=csv.DictReader(stream,delimiter='\t')
        for line_no,row in enumerate(reader,2):
            if row['tconst'] not in candidate_ids or row['category'] not in {'director','actor','actress','self'}: continue
            raw='\t'.join(row.values()).encode('utf-8'); line_hash=hashlib.sha256(raw).hexdigest()
            person_ids.add(row['nconst'])
            credit_rows.append(dict(tconst=row['tconst'],nconst=row['nconst'],category=row['category'],
                ordering=integer(row['ordering']),dataset='title.principals',line_no=line_no,line_hash=line_hash))
    people={}
    names_path=ROOT/'data/external/name.basics.tsv.gz'
    with gzip.open(names_path,'rt',encoding='utf-8',errors='replace',newline='') as stream:
        reader=csv.DictReader(stream,delimiter='\t')
        for line_no,row in enumerate(reader,2):
            if row['nconst'] not in person_ids: continue
            raw='\t'.join(row.values()).encode('utf-8'); line_hash=hashlib.sha256(raw).hexdigest()
            people[row['nconst']]=dict(nconst=row['nconst'],primary_name=row['primaryName'],
                birth_year=integer(row['birthYear']),death_year=integer(row['deathYear']),
                professions=[] if row['primaryProfession']=='\\N' else row['primaryProfession'].split(','),
                line_no=line_no,line_hash=line_hash)
    credits_by_work=defaultdict(list)
    for row in credit_rows: credits_by_work[row['tconst']].append(row)
    scored=defaultdict(list)
    for asin,work_matches in matches.items():
        product=product_by_asin[asin]
        raw_directors={norm(name) for name in re.split(r'[,;]',product.get('director_raw') or '') if norm(name)}
        raw_actors={norm(name) for name in re.split(r'[,;]',product.get('actors_raw') or '') if norm(name)}
        title_years={int(value) for value in re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)',product['title'])}
        for tconst,bases in work_matches.items():
            work=candidates[tconst]
            work_credits=credits_by_work[tconst]
            director_names={norm(people[row['nconst']]['primary_name']) for row in work_credits
                            if row['category']=='director' and row['nconst'] in people}
            actor_names={norm(people[row['nconst']]['primary_name']) for row in work_credits
                         if row['category'] in {'actor','actress','self'} and row['nconst'] in people}
            contributions={}
            contributions['title']=0.55 if 'primary_exact' in bases else 0.50
            contributions['work_type']=0.10 if work['work_type'] in {'movie','short','tvMovie','video','tvSpecial'} else 0.05
            explicit_year=bool(title_years and work['start_year'] in title_years)
            contributions['explicit_year']=0.15 if explicit_year else 0
            director_overlap=sorted(raw_directors & director_names)
            actor_overlap=sorted(raw_actors & actor_names)
            contributions['director']=0.25 if director_overlap else 0
            contributions['actors']=0.15 if actor_overlap else 0
            score=min(1.0,sum(contributions.values()))
            scored[asin].append(dict(**work,bases=bases,score=score,contributions=contributions,
                explicit_year=explicit_year,director_overlap=director_overlap,actor_overlap=actor_overlap))
    decisions={}; summary=defaultdict(int)
    for asin,rows in scored.items():
        rows.sort(key=lambda row:(-row['score'],row['tconst']))
        margin=rows[0]['score']-(rows[1]['score'] if len(rows)>1 else 0)
        top=rows[0]
        auto=(top['score']>=0.90 and margin>=0.15 and (top['director_overlap'] or top['explicit_year'])
              and top['work_type'] in {'movie','short','tvMovie','video','tvSpecial'})
        decisions[asin]=dict(top=top['tconst'],status='auto_link' if auto else 'needs_review',margin=margin)
        for index,row in enumerate(rows):
            row['decision_status']=('auto_link' if auto else 'needs_review') if index==0 else 'candidate'
            summary[row['decision_status']]+=1
    for asin in product_by_asin:
        if asin not in scored: summary['no_exact_candidate']+=1
    import psycopg
    from psycopg.types.json import Jsonb
    migration=(ROOT/'sql/migrations/compact_003_candidates.sql').read_text(encoding='utf-8')
    file_hashes={name:evidence(ROOT/f'data/external/{name}.tsv.gz') for name in ('title.basics','title.crew','title.principals','name.basics')}
    persisted_rows=[]
    with psycopg.connect(dsn(),autocommit=True) as conn:
        conn.execute(migration)
        with conn.transaction():
            for tconst,work in candidates.items():
                sid=source_id('title.basics',tconst,work['line_hash'])
                conn.execute('''INSERT INTO source_record(source_record_id,source_type,locator,raw_hash)
                    VALUES (%s,'imdb_title_basics',%s,%s) ON CONFLICT DO NOTHING''',
                    (sid,Jsonb(dict(dataset='title.basics',file_sha256=file_hashes['title.basics'],line_no=work['line_no'],tconst=tconst)),work['line_hash']))
            for person,item in people.items():
                sid=source_id('name.basics',person,item['line_hash'])
                conn.execute('''INSERT INTO source_record(source_record_id,source_type,locator,raw_hash)
                    VALUES (%s,'imdb_name_basics',%s,%s) ON CONFLICT DO NOTHING''',
                    (sid,Jsonb(dict(dataset='name.basics',file_sha256=file_hashes['name.basics'],line_no=item['line_no'],nconst=person)),item['line_hash']))
                conn.execute('''INSERT INTO external_person_candidate(external_source,external_id,source_record_id,
                    primary_name,birth_year,death_year,professions,evidence) VALUES ('imdb',%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(external_source,external_id) DO UPDATE SET primary_name=excluded.primary_name,evidence=excluded.evidence''',
                    (person,sid,item['primary_name'],item['birth_year'],item['death_year'],item['professions'],Jsonb(dict(rule_version=RULE))))
            for asin,rows in scored.items():
                for row in rows:
                    sid=source_id('title.basics',row['tconst'],row['line_hash'])
                    ev=dict(bases=row['bases'],contributions=row['contributions'],director_overlap=row['director_overlap'],
                            actor_overlap=row['actor_overlap'],decision=decisions[asin])
                    candidate = conn.execute(CANDIDATE_UPSERT, (
                        asin, row['tconst'], sid, row['work_type'], row['primary_title'],
                        row['original_title'], row['start_year'], row['genres'], row['score'],
                        row['decision_status'], Jsonb(ev), RULE)).fetchone()
                    persisted_rows.append(dict(
                        product_id=asin, external_id=row['tconst'],
                        decision_status=candidate[0], score=str(candidate[1]),
                        rule_version=candidate[3],
                    ))
                    if candidate[0] == 'auto_link':
                        movie_id=uuid5(NAMESPACE_URL,f'imdb:{row["tconst"]}')
                        conn.execute("INSERT INTO movie(movie_id,canonical_title,status) VALUES (%s,%s,'active') ON CONFLICT DO NOTHING",
                                     (movie_id,row['primary_title']))
                        conn.execute(PRODUCT_MOVIE_UPSERT,
                            (asin, movie_id, candidate[1], Jsonb(candidate[2]), candidate[3]))
            for credit in credit_rows:
                for asin,rows in scored.items():
                    if not any(row['tconst']==credit['tconst'] for row in rows) or credit['nconst'] not in people: continue
                    sid=source_id(credit['dataset'],f"{credit['tconst']}:{credit['nconst']}:{credit['category']}",credit['line_hash'])
                    conn.execute('''INSERT INTO source_record(source_record_id,source_type,locator,raw_hash)
                        VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
                        (sid,'imdb_'+credit['dataset'].replace('.','_'),Jsonb(dict(dataset=credit['dataset'],
                        file_sha256=file_hashes[credit['dataset']],line_no=credit['line_no'],tconst=credit['tconst'],nconst=credit['nconst'])),credit['line_hash']))
                    conn.execute('''INSERT INTO external_candidate_credit(product_id,external_source,external_work_id,
                        external_person_id,category,billing_order,source_record_id,evidence)
                        VALUES (%s,'imdb',%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
                        (asin,credit['tconst'],credit['nconst'],credit['category'],credit['ordering'],sid,Jsonb(dict(rule_version=RULE))))
    persisted_by_asin=defaultdict(list)
    for row in persisted_rows:
        persisted_by_asin[row['product_id']].append(row)
    persisted_decisions={}
    for asin, rows in persisted_by_asin.items():
        top=sorted(rows,key=lambda row:(-float(row['score']),row['external_id']))[0]
        persisted_decisions[asin]=dict(top=top['external_id'],status=top['decision_status'],
                                       score=top['score'],rule_version=top['rule_version'])
    report=dict(rule_version=RULE,products=len(products),candidate_works=len(candidates),candidate_people=len(people),
        status_counts=dict(summary),decisions=decisions,scored=scored,
        calculated_status_counts=dict(summary),calculated_decisions=decisions,
        persisted_status_counts=dict(Counter(row['decision_status'] for row in persisted_rows)),
        persisted_decisions=persisted_decisions)
    output=ROOT/'data/pilot/reference/imdb_candidate_report.json'
    output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({key:report[key] for key in ('products','candidate_works','candidate_people','status_counts')}))


if __name__=='__main__':
    run()
