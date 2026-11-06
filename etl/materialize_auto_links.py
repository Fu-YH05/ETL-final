"""Materialize only auto-linked IMDb works and their evidenced people/credits."""
import json
from pathlib import Path
from uuid import NAMESPACE_URL,uuid5
from .local_db import dsn

RULE='imdb-materialize-v1'


def run():
    import psycopg
    from psycopg.types.json import Jsonb
    counts=dict(movies=0,person_credit_rows=0,directors=0,starring=0,cast=0,assertions=0)
    with psycopg.connect(dsn(),autocommit=True) as conn:
        works=conn.execute('''SELECT c.product_id,c.external_id,c.primary_title,c.original_title,
            c.start_year,c.genres,c.score,c.source_record_id,c.evidence
            FROM external_work_candidate c WHERE c.external_source='imdb' AND c.decision_status='auto_link'
            ORDER BY c.product_id''').fetchall()
        with conn.transaction():
            for asin,tconst,title,original,year,genres,score,work_source,evidence in works:
                movie_id=uuid5(NAMESPACE_URL,f'imdb:{tconst}')
                conn.execute("INSERT INTO movie(movie_id,canonical_title,status) VALUES (%s,%s,'active') ON CONFLICT(movie_id) DO UPDATE SET canonical_title=excluded.canonical_title",
                             (movie_id,title))
                counts['movies']+=1
                for field,value in (('imdb_tconst',tconst),('primary_title',title),('original_title',original),
                                    ('start_year',year),('genres',genres)):
                    if value is None: continue
                    assertion_id=uuid5(NAMESPACE_URL,f'{work_source}:movie:{movie_id}:{field}')
                    conn.execute('''INSERT INTO field_assertion(assertion_id,entity_type,entity_id,field_name,
                        raw_value,normalized_value,source_record_id,rule_version,confidence,quality_status)
                        VALUES (%s,'movie',%s,%s,%s,%s,%s,%s,1,'selected')
                        ON CONFLICT(assertion_id) DO UPDATE SET normalized_value=excluded.normalized_value''',
                        (assertion_id,str(movie_id),field,Jsonb(value),Jsonb(value),work_source,RULE))
                    counts['assertions']+=1
                credits=conn.execute('''SELECT cr.external_person_id,cr.category,cr.billing_order,
                    cr.source_record_id,p.primary_name,p.source_record_id
                    FROM external_candidate_credit cr JOIN external_person_candidate p
                      ON p.external_source=cr.external_source AND p.external_id=cr.external_person_id
                    WHERE cr.product_id=%s AND cr.external_source='imdb' AND cr.external_work_id=%s
                    ORDER BY cr.billing_order NULLS LAST,cr.external_person_id''',(asin,tconst)).fetchall()
                seen=set()
                for nconst,category,ordering,credit_source,name,name_source in credits:
                    if (nconst,category) in seen: continue
                    seen.add((nconst,category))
                    person_id=uuid5(NAMESPACE_URL,f'imdb:{nconst}')
                    conn.execute("INSERT INTO person(person_id,canonical_name,status) VALUES (%s,%s,'active') ON CONFLICT(person_id) DO UPDATE SET canonical_name=excluded.canonical_name",
                                 (person_id,name))
                    conn.execute('''INSERT INTO person_alias(person_id,raw_name,normalized_candidate,source_record_id)
                        SELECT %s,%s,%s,%s WHERE NOT EXISTS (SELECT 1 FROM person_alias
                        WHERE person_id=%s AND raw_name=%s AND source_record_id=%s)''',
                        (person_id,name,name.casefold(),name_source,person_id,name,name_source))
                    counts['person_credit_rows']+=1
                    if category=='director':
                        role='director'; basis=None
                    elif ordering is not None and ordering<=3:
                        role='starring'; basis='IMDb principal billing order <= 3 for an auto-linked work'
                    else:
                        role='cast'; basis=None
                    credit_id=uuid5(NAMESPACE_URL,f'{movie_id}:{person_id}:{role}')
                    conn.execute('''INSERT INTO movie_person(credit_id,movie_id,person_id,role,raw_credit,
                        billing_order,source_record_id,starring_basis) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT(credit_id) DO UPDATE SET billing_order=excluded.billing_order,
                        source_record_id=excluded.source_record_id,starring_basis=excluded.starring_basis''',
                        (credit_id,movie_id,person_id,role,name,ordering,credit_source,basis))
                    counts[role+'s' if role=='director' else role]+=1
                    assertion_id=uuid5(NAMESPACE_URL,f'{name_source}:person:{person_id}:imdb_nconst')
                    conn.execute('''INSERT INTO field_assertion(assertion_id,entity_type,entity_id,field_name,
                        raw_value,normalized_value,source_record_id,rule_version,confidence,quality_status)
                        VALUES (%s,'person',%s,'imdb_nconst',%s,%s,%s,%s,1,'selected')
                        ON CONFLICT(assertion_id) DO NOTHING''',
                        (assertion_id,str(person_id),Jsonb(nconst),Jsonb(nconst),name_source,RULE))
                    counts['assertions']+=1
        result=dict(rule_version=RULE,counts=counts,work_count=len(works))
    Path('data/pilot/reference/materialized_auto_links.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))


if __name__=='__main__':
    run()
