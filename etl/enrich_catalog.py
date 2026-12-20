"""Join UCSD's Amazon catalogue to SNAP ASINs and audit conservative IMDb matches."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import date
import gzip
import hashlib
from html import unescape
import json
from pathlib import Path
import re
from uuid import NAMESPACE_URL, uuid5

import psycopg
from psycopg.types.json import Jsonb

from .classify_products import RULE as CLASSIFY_RULE, SERIES_TYPES
from .local_db import dsn
from .match_imdb_candidates import integer, norm, source_id
from .merge_movies import RULE as MERGE_RULE, TENTATIVE_CONFIDENCE, tentative_movie_id
from .parse_reviews import write_json
from .select_fields import SEED_RULE, seed_assertion_id, select_movie


RULE = 'amazon-catalog-imdb-v1'
CATALOG = Path('data/external/ucsd2018_movies_metadata.json.gz')
BASICS = Path('data/external/title.basics.tsv.gz')
RELEASES = Path('config/harry_potter_releases.csv')
REVIEWED = Path('config/catalog_reviewed_products.csv')
FORMAT = re.compile(r'\b(Blu[- ]?ray|DVD|VHS|LaserDisc|Amazon Video)\b', re.I)
EDITION = re.compile(r'\b(?:edition|widescreen|fullscreen|director.s cut|region [0-9a-z]+|unrated|disc|digital copy|remastered)\b', re.I)
BOX = re.compile(r'\b(?:box\s*set|double feature|trilogy|complete (?:set|series|saga)|\d+[- ](?:movie|film)s?\b|years?\s+\d+\s*[-–]\s*\d+|part\s*[i1]+\s*(?:and|&|\+|/)\s*(?:part\s*)?[i2]{1,2})\b', re.I)
SERIES = re.compile(r'\b(?:season\s+(?:\d+|one|two|three|four|five)|the complete series|the complete .{1,20} season|tv episodes?)\b', re.I)
OTHER = re.compile(r'\b(?:original (?:motion picture )?soundtrack|audiobook|audio cd|video game|paperback)\b', re.I)
YEAR = re.compile(r'\((18[89]\d|19\d{2}|20\d{2})\)')


def title_parts(title):
    def drop_detail(match):
        detail = match.group(1) or match.group(2)
        return ' ' if FORMAT.search(detail) or EDITION.search(detail) else match.group(0)

    title = re.sub(r'<[^>]+>', ' ', unescape(title)).strip()
    clean = re.sub(r'\[([^\]]+)\]|\(([^)]+)\)', drop_detail, title)
    years = {int(value) for value in YEAR.findall(clean)}
    clean = YEAR.sub(' ', clean)
    clean = re.sub(r'\s*[-:]\s*(?:DVD|VHS|Blu[- ]?ray)$', '', clean, flags=re.I)
    return title, norm(clean), years


def read_releases():
    with RELEASES.open(encoding='utf-8', newline='') as file:
        return {row['tconst']: row for row in csv.DictReader(file)}


def catalogue(path, products, priority, limit):
    rows = defaultdict(dict)
    with gzip.open(path, 'rb') as stream:
        for line_no, raw in enumerate(stream, 1):
            row = json.loads(raw)
            asin, title = row.get('asin'), row.get('title')
            if not isinstance(title, str) or not title.strip() or asin not in products:
                continue
            title, key, years = title_parts(title)
            if not key or (asin not in priority and 'harry potter' not in key
                           and products[asin][2] != 'pending' and products[asin][3] != RULE):
                continue
            row = dict(asin=asin, title=title, key=key, years=sorted(years), line_no=line_no,
                       row_sha256=hashlib.sha256(raw).hexdigest(), categories=row.get('category', []))
            rows[asin].setdefault(title, row)
    covered_priority = set(sorted(rows, key=lambda a: (-products[a][0], a))[:limit])
    return {asin: candidates for asin, candidates in rows.items() if asin in priority or asin in covered_priority
            or any('harry potter' in row['key'] for row in candidates.values())}


def imdb_candidates(path, keys, forced):
    matches = defaultdict(dict)
    works = {}
    with gzip.open(path, 'rt', encoding='utf-8', newline='') as stream:
        reader = csv.reader(stream, delimiter='\t', quoting=csv.QUOTE_NONE)
        header = next(reader)
        if header != ['tconst', 'titleType', 'primaryTitle', 'originalTitle', 'isAdult', 'startYear', 'endYear', 'runtimeMinutes', 'genres']:
            raise ValueError('Unexpected IMDb title.basics columns')
        for line_no, values in enumerate(reader, 2):
            if len(values) != len(header):
                raise ValueError(f'Invalid IMDb TSV column count at row {line_no}')
            tconst, kind, title, original, adult, raw_year, _, _, genres = values
            year = integer(raw_year)
            if tconst not in forced and (kind not in {'movie', 'tvMovie', 'short', 'video', 'videoGame', *SERIES_TYPES}
                                        or year is None or year > 2013 or adult == '1'):
                continue
            found = {norm(title), norm(original)} & keys
            if found or tconst in forced:
                work = dict(tconst=tconst, kind=kind, title=title, original=original, year=year,
                            genres=[] if genres == '\\N' else genres.split(','), line_no=line_no,
                            row_sha256=hashlib.sha256('\t'.join(values).encode('utf-8')).hexdigest())
                works[tconst] = work
                for key in found:
                    matches[key][tconst] = work
    return matches, works


def decision(row, matches, works, releases, first_year, reviewed=None):
    title, key, years = row['title'], row['key'], set(row['years'])
    if reviewed and reviewed.get('classification') == 'non_movie':
        return 'non_movie', 'reviewed_non_film_product', None
    if OTHER.search(title):
        return 'non_movie', 'explicit_non_film_product', None
    if SERIES.search(title):
        return 'series', 'explicit_tv_season', None
    if BOX.search(title) or ('harry potter' in key and 'collection' in key.split()):
        return 'boxset', 'explicit_collection', None
    if reviewed:
        work = works[reviewed['tconst']]
        _, reviewed_key, _ = title_parts(reviewed['catalog_title'])
        exact = {norm(work['title']), norm(work['original'])}
        if reviewed['tconst'] in releases:
            exact.update(franchise_aliases(releases[reviewed['tconst']]))
        if (key in exact and reviewed_key in exact and work['kind'] == 'movie'
                and (not years or work['year'] in years)):
            return 'movie', 'reviewed_catalogue_imdb_match', work
        return 'pending', 'reviewed_source_conflicts_with_catalogue', None
    for tconst, release in releases.items():
        work = works[tconst]
        if (key in franchise_aliases(release) and work['kind'] == 'movie' and (not years or work['year'] in years)
                and (not first_year or work['year'] <= first_year + 1)):
            return 'movie', 'verified_harry_potter_installment', work
    candidates = [work for work in matches.get(key, {}).values() if not years or work['year'] in years]
    if first_year:
        candidates = [work for work in candidates if work['year'] <= first_year + 1]
    if years and len(candidates) == 1 and candidates[0]['kind'] == 'movie':
        return 'movie', 'exact_imdb_title_and_explicit_year', candidates[0]
    return 'pending', 'ambiguous_imdb_title' if len(candidates) > 1 else 'insufficient_film_identity_evidence', None


def franchise_aliases(release):
    subtitles = (norm(value) for value in release['subtitle'].split('|'))
    short_titles = {norm(value) for value in (release.get('catalog_aliases') or '').split('|') if value}
    return short_titles | {prefix + subtitle for subtitle in subtitles for prefix in ('harry potter and the ', 'harry potter ')}


def local_products(conn, limit):
    return conn.execute('''WITH counts AS (
        SELECT asin, count(*) AS reviews, min(review_time_unix) AS first_unix FROM raw_review GROUP BY asin
    ), ranked AS (
        SELECT p.product_id, c.reviews, extract(year FROM to_timestamp(c.first_unix) AT TIME ZONE 'UTC')::int AS first_year,
               row_number() OVER (ORDER BY (p.classification='pending' OR p.classification_evidence->>'enrichment_rule'=%s)
                                  DESC NULLS LAST, c.reviews DESC, p.product_id) AS position,
               p.classification, p.classification_evidence->>'enrichment_rule' AS prior_rule
        FROM product_edition p JOIN counts c ON c.asin=p.product_id
    ) SELECT product_id, reviews, first_year, classification, prior_rule, position<=%s FROM ranked''', (RULE, limit)).fetchall()


def put_source(conn, key, source_type, locator, digest):
    conn.execute('''INSERT INTO source_record(source_record_id,source_type,locator,raw_hash)
        VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING''', (key, source_type, Jsonb(locator), digest))


def put_assertion(conn, key, entity_type, entity, field, value, source, rule=RULE):
    conn.execute('''INSERT INTO field_assertion(assertion_id,entity_type,entity_id,field_name,
        raw_value,normalized_value,source_record_id,rule_version,confidence,quality_status)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1,'observed') ON CONFLICT DO NOTHING''',
        (key, entity_type, str(entity), field, Jsonb(value), Jsonb(value), source, rule))


def put_release(conn, movie_id, release):
    value = date.fromisoformat(release['us_wide_date']).isoformat()
    field = 'release_date_us_wide'
    locator = dict(url=release['source_url'], section='Domestic Releases', release_type='Wide', tconst=release['tconst'])
    digest = hashlib.sha256(json.dumps([locator, value], sort_keys=True).encode()).hexdigest()
    source = uuid5(NAMESPACE_URL, f'the-numbers-release:{digest}')
    assertion = uuid5(NAMESPACE_URL, f'{source}:{movie_id}:{field}')
    put_source(conn, source, 'the_numbers_domestic_release', locator, digest)
    put_assertion(conn, assertion, 'movie', movie_id, field, value, source)
    selection = uuid5(NAMESPACE_URL, f'{RULE}:{movie_id}:{field}:{source}')
    conn.execute('''INSERT INTO field_selection(selection_id,entity_type,entity_id,field_name,final_value,
        rationale,rule_version,valid_from) VALUES (%s,'movie',%s,%s,%s,%s,%s,now()) ON CONFLICT DO NOTHING''',
        (selection, str(movie_id), field, Jsonb(value), 'The Numbers 原始北美广泛院线上映日', RULE))
    conn.execute('''INSERT INTO field_selection_member(selection_id,assertion_id,disposition,reason)
        SELECT selection_id,%s,'selected','original North American wide release' FROM field_selection
        WHERE selection_id=%s AND valid_to IS NULL ON CONFLICT DO NOTHING''', (assertion, selection))


def apply_row(conn, item, catalog_source, imdb_source, releases):
    asin, result, work = item['asin'], item['decision'], item['work']
    product = conn.execute('SELECT classification,classification_evidence FROM product_edition WHERE product_id=%s FOR UPDATE',
                           (asin,)).fetchone()
    existing = conn.execute('SELECT movie_id FROM product_movie WHERE product_id=%s', (asin,)).fetchall()
    tentative = tentative_movie_id(asin)
    target = uuid5(NAMESPACE_URL, f'imdb:{work["tconst"]}') if work else tentative
    if product[0] != 'pending' and (product[1] or {}).get('enrichment_rule') != RULE:
        return 'preserved_previous_classification'
    if any(link[0] not in (target, tentative) for link in existing):
        return 'conflicting_existing_work'
    if work and conn.execute("SELECT 1 FROM movie WHERE movie_id=%s AND status IN ('retired','merged')", (target,)).fetchone():
        return 'preserved_previous_merge_decision'
    row_id = uuid5(NAMESPACE_URL, f'{RULE}:catalog:{asin}:{item["row_sha256"]}')
    locator = dict(asin=asin, amazon_asin_url=f'https://www.amazon.com/dp/{asin}')
    if item.get('manual_product_reference'):
        locator.update(url=item['reviewed_source_url'], evidence=item['reviewed_evidence'])
        source_type = 'reviewed_product_reference'
    else:
        locator.update(**catalog_source, line_no=item['line_no'])
        source_type = 'ucsd_amazon_2014_catalogue' if item.get('version')=='2014' else 'ucsd_amazon_2018_catalogue'
    put_source(conn, row_id, source_type, locator, item['row_sha256'])
    put_assertion(conn, uuid5(NAMESPACE_URL, f'{row_id}:{asin}:title'), 'product', asin, 'title', item['title'], row_id)
    publication = item.get('reviewed_publication_date')
    if publication:
        publication = date.fromisoformat(publication).isoformat()
        put_assertion(conn, uuid5(NAMESPACE_URL, f'{row_id}:{asin}:publication_date'), 'product', asin,
                      'product_release_date', publication, row_id)
    if item.get('observed_amazon_url'):
        obs = item['observed_amazon_url']
        archive_id = uuid5(NAMESPACE_URL, f'{row_id}:archive:{obs}')
        put_source(conn, archive_id, 'amazon_product_page_archive',
                   dict(archive_url=item['reviewed_source_url'], observed_amazon_url=obs, asin=asin), item['row_sha256'])
        put_assertion(conn, uuid5(NAMESPACE_URL, f'{archive_id}:{asin}:url'), 'product', asin, 'amazon_product_page', obs, archive_id)
    evidence = dict(rule=CLASSIFY_RULE, enrichment_rule=RULE, basis=item['basis'], source_record_id=str(row_id))
    score = item.get('confidence',1)
    if 'version' in item:
        evidence.update(policy='bulk-v1',confidence=score,credit_hits=item['credit_hits'],
                        first_review_year=item['first_year'],catalog=item['version'])
    if work:
        tconst = work['tconst']
        imdb_id = source_id('title.basics', tconst, work['row_sha256'])
        put_source(conn, imdb_id, 'imdb_title_basics', dict(**imdb_source, line_no=work['line_no'], tconst=tconst), work['row_sha256'])
        evidence.update(tconst=tconst, title_type='movie', imdb_source_record_id=str(imdb_id))
        if item.get('reviewed_source_url'):
            evidence['reviewed_source_url'] = item['reviewed_source_url']
        conn.execute('''INSERT INTO external_work_candidate(product_id,external_source,external_id,source_record_id,
            work_type,primary_title,original_title,start_year,genres,score,decision_status,evidence,rule_version)
            VALUES (%s,'imdb',%s,%s,'movie',%s,%s,%s,%s,%s,'auto_link',%s,%s)
            ON CONFLICT(product_id,external_source,external_id) DO UPDATE SET score=excluded.score,decision_status='auto_link',
                source_record_id=excluded.source_record_id,work_type=excluded.work_type,
                primary_title=excluded.primary_title,original_title=excluded.original_title,start_year=excluded.start_year,
                genres=excluded.genres,evidence=excluded.evidence,rule_version=excluded.rule_version''',
            (asin,tconst,imdb_id,work['title'],work['original'],work['year'],work['genres'],score,Jsonb(evidence),RULE))
    conn.execute('''INSERT INTO movie(movie_id,canonical_title,status) VALUES (%s,%s,%s)
        ON CONFLICT(movie_id) DO UPDATE SET status='active' WHERE excluded.status='active' AND movie.status='needs_review' ''',
        (target, work['title'] if work else item['title'], 'active' if work else 'needs_review'))
    conn.execute('''INSERT INTO product_movie(product_id,movie_id,relation_type,confidence,evidence,rule_version)
        VALUES (%s,%s,'edition_of',%s,%s,%s) ON CONFLICT(product_id,movie_id) DO UPDATE SET
        confidence=excluded.confidence,evidence=excluded.evidence,rule_version=excluded.rule_version''',
        (asin,target,score if work else TENTATIVE_CONFIDENCE,Jsonb(evidence),RULE))
    if work and (tentative,) in existing and tentative != target:
        merge_id = uuid5(NAMESPACE_URL, f'{MERGE_RULE}:promote:{asin}')
        conn.execute('''INSERT INTO merge_decision(decision_id,entity_type,entity_a,entity_b,decision,confidence,evidence,rule_version)
            VALUES (%s,'movie',%s,%s,'merge',%s,%s,%s) ON CONFLICT DO NOTHING''', (merge_id,tentative,target,score,Jsonb(evidence),RULE))
        conn.execute('DELETE FROM product_movie WHERE product_id=%s AND movie_id=%s', (asin,tentative))
        conn.execute("UPDATE movie SET status='merged' WHERE movie_id=%s", (tentative,))
        conn.execute('UPDATE merge_mapping SET active=false WHERE from_entity=%s AND active', (tentative,))
        conn.execute('''INSERT INTO merge_mapping(entity_type,from_entity,to_entity,decision_id,kind,rule_version)
            VALUES ('movie',%s,%s,%s,'promotion',%s)''', (tentative,target,merge_id,RULE))
    if work:
        for field, value in (('imdb_tconst',tconst),('primary_title',work['title']), ('original_title',work['original']),
                             ('start_year',work['year']),('genres',work['genres'])):
            if value is not None:
                put_assertion(conn, seed_assertion_id(imdb_id, str(target), field), 'movie', target, field, value, imdb_id, SEED_RULE)
        select_movie(conn, str(target))
        if tconst in releases:
            put_release(conn, target, releases[tconst])
    media = FORMAT.search(item['title'])
    conn.execute('''UPDATE product_edition SET title_raw=coalesce(title_raw,%s), classification=%s,
        classification_evidence=%s, missing_reason=%s, media_format=coalesce(media_format,%s),
        product_release_precision=CASE WHEN product_release_date IS NULL AND %s::date IS NOT NULL
            THEN 'day' ELSE product_release_precision END,
        product_release_date=coalesce(product_release_date,%s::date) WHERE product_id=%s''',
        (item['title'],result,Jsonb(evidence),item['basis'] if result == 'pending' else None,
         media[0] if media else None,publication,publication,asin))
    return 'applied'


def file_source(path):
    sidecar = json.loads(Path(f'{path}.download.json').read_text(encoding='utf-8'))
    with path.open('rb') as file:
        digest = hashlib.file_digest(file, 'sha256').hexdigest()
    if digest != sidecar['sha256']:
        raise ValueError(f'Input checksum does not match {path}')
    return dict(url=sidecar['url'], file_sha256=digest)


def run(database, path, requested, output, apply, review_path):
    with psycopg.connect(dsn(database)) as conn:
        products = {row[0]: row[1:] for row in local_products(conn, requested)}
    priority = {asin for asin, value in products.items() if value[-1]}
    releases = read_releases()
    reviewed = {}
    if review_path:
        with review_path.open(encoding='utf-8', newline='') as file:
            reviewed = {row['asin']: row for row in csv.DictReader(file)}
    catalog_file = file_source(path)
    imdb_file = file_source(BASICS)
    catalog = catalogue(path, products, priority | reviewed.keys(), requested)
    for asin, record in reviewed.items():
        if asin not in products:
            raise ValueError(f'Reviewed product {asin} is not in SNAP')
        if asin in catalog:
            continue
        title, key, years = title_parts(record['catalog_title'])
        digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
        catalog[asin] = {title: dict(asin=asin,title=title,key=key,years=sorted(years),line_no=None,
                                    row_sha256=digest,categories=[],manual_product_reference=True)}
    keys = {row['key'] for rows in catalog.values() for row in rows.values()}
    matches, works = imdb_candidates(BASICS, keys, set(releases) | {r['tconst'] for r in reviewed.values() if r['tconst']})
    items = []
    for asin in sorted(priority | catalog.keys(), key=lambda a: (-products[a][0], a)):
        count, since, prior, _, high_priority = products[asin]
        rows = list(catalog.get(asin, {}).values())
        if len(rows) != 1:
            items.append(dict(asin=asin, raw_reviews=count, prior=prior, priority=high_priority,
                              decision='pending', basis='conflicting_catalog_titles' if rows else 'asin_missing_from_catalog',
                              titles=[row['title'] for row in rows]))
            continue
        row, = rows
        cls, basis, work = decision(row, matches, works, releases, since, reviewed.get(asin))
        items.append(dict(**row, raw_reviews=count, prior=prior, priority=high_priority, decision=cls, basis=basis,
                          work=work, candidate_ids=sorted(matches.get(row['key'], {})),
                          reviewed_source_url=reviewed.get(asin, {}).get('source_url'),
                          reviewed_evidence=reviewed.get(asin, {}).get('evidence'),
                          reviewed_publication_date=reviewed.get(asin, {}).get('publication_date'),
                          observed_amazon_url=reviewed.get(asin, {}).get('observed_amazon_url')))
    if apply:
        with psycopg.connect(dsn(database)) as conn:
            conn.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (RULE,))
            for item in sorted(items, key=lambda row: row['asin']):
                if item['decision'] != 'pending' or 'harry potter' in item.get('key', ''):
                    item['state'] = apply_row(conn, item, catalog_file, imdb_file, releases)
    summary = Counter(row['decision'] for row in items)
    counts = Counter(row.get('state', 'unapplied') for row in items)
    output.parent.mkdir(parents=True, exist_ok=True)
    write_json(output, dict(rule=RULE, catalog=catalog_file, imdb=imdb_file, priority_count=len(priority),
                            summary=dict(summary), states=dict(counts), records=items))
    print(json.dumps(dict(summary=summary, states=counts), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    parser.add_argument('--catalog', type=Path, default=CATALOG)
    parser.add_argument('--limit', type=int, default=300)
    parser.add_argument('--output', type=Path, default=Path('data/reports/catalog-enrichment.json'))
    parser.add_argument('--reviewed', type=Path, default=REVIEWED)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if args.limit < 1:
        parser.error('--limit must be positive')
    run(args.database, args.catalog, args.limit, args.output, args.apply, args.reviewed)
