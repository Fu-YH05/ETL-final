import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from psycopg import connect, sql
from psycopg.types.json import Jsonb

from etl import merge_movies
from etl.local_db import dsn
from etl.migrate import migrate


def _movie_id(name):
    return uuid5(NAMESPACE_URL, f'test:movie:{name}')


def _temp_database():
    name = f'etl_merge_test_{uuid4().hex[:10]}'
    admin = connect(dsn('postgres', allow_override=False), autocommit=True)
    try:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    except Exception as exc:
        admin.close()
        pytest.skip(f'无法创建临时数据库：{type(exc).__name__}')
    return name, admin


def _drop_database(admin, name):
    admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))
    admin.close()


def _seed(name, a_confidence='1.0', b_confidence='0.65'):
    canonical = _movie_id('canonical')
    tentative_a = merge_movies.tentative_movie_id('A000000001')
    tentative_b = merge_movies.tentative_movie_id('B000000002')
    source = uuid5(NAMESPACE_URL, 'test:source')
    with connect(dsn(name), autocommit=True) as conn:
        conn.execute('''
            INSERT INTO source_record(source_record_id, source_type, locator, raw_hash)
            VALUES (%s, 'imdb_title_basics', '{}'::jsonb, %s)
        ''', (source, 'a' * 64))
        conn.execute('''
            INSERT INTO product_edition(product_id, title_raw, classification, media_format, product_release_precision)
            VALUES ('A000000001', 'X [DVD]', 'movie', 'DVD', 'unknown'),
                   ('B000000002', 'X [VHS]', 'movie', 'VHS', 'unknown')
        ''')
        conn.execute('''
            INSERT INTO movie(movie_id, canonical_title, status)
            VALUES (%s, 'X', 'active'), (%s, 'X [DVD]', 'merged'), (%s, 'X [VHS]', 'merged')
        ''', (canonical, tentative_a, tentative_b))
        conn.execute('''
            INSERT INTO product_movie(product_id, movie_id, relation_type, confidence, evidence, rule_version)
            VALUES ('A000000001', %s, 'edition_of', %s, %s, 'amazon-catalog-imdb-v1'),
                   ('B000000002', %s, 'edition_of', %s, %s, 'amazon-catalog-imdb-v1')
        ''', (canonical, a_confidence, Jsonb({'a': True}), canonical, b_confidence, Jsonb({'b': True})))
        conn.execute('''
            INSERT INTO merge_mapping(entity_type, from_entity, to_entity, kind, rule_version, active)
            VALUES ('movie', %s, %s, 'promotion', 'movie-merge-v2', true),
                   ('movie', %s, %s, 'promotion', 'movie-merge-v2', true)
        ''', (tentative_a, canonical, tentative_b, canonical))
        for product in ('A000000001', 'B000000002'):
            for tconst in ('tt0000001', 'tt0000002'):
                conn.execute('''
                    INSERT INTO external_work_candidate(
                        product_id, external_source, external_id, source_record_id,
                        work_type, primary_title, original_title, start_year, genres,
                        score, decision_status, evidence, rule_version)
                    VALUES (%s, 'imdb', %s, %s, 'movie', 'X', 'X', 2000,
                            ARRAY['Drama'], 0.65, 'candidate', '{}'::jsonb, 'imdb-candidate-v1')
                ''', (product, tconst, source))
    return canonical, tentative_a, tentative_b


def _seed_cross_movie(name):
    canonical = merge_movies.movie_id_for_imdb('tt0000001')
    movie_a = _movie_id('movie-a')
    movie_b = _movie_id('movie-b')
    source = uuid5(NAMESPACE_URL, 'test:cross-source')
    with connect(dsn(name), autocommit=True) as conn:
        conn.execute('''
            INSERT INTO source_record(source_record_id, source_type, locator, raw_hash)
            VALUES (%s, 'imdb_title_basics', '{}'::jsonb, %s)
        ''', (source, 'b' * 64))
        conn.execute('''
            INSERT INTO product_edition(product_id, title_raw, classification, media_format, product_release_precision)
            VALUES ('A000000001', 'X [DVD]', 'movie', 'DVD', 'unknown'),
                   ('B000000002', 'X [VHS]', 'movie', 'VHS', 'unknown')
        ''')
        conn.execute('''
            INSERT INTO movie(movie_id, canonical_title, status)
            VALUES (%s, 'X A', 'active'), (%s, 'X B', 'active')
        ''', (movie_a, movie_b))
        conn.execute('''
            INSERT INTO product_movie(product_id, movie_id, relation_type, confidence, evidence, rule_version)
            VALUES ('A000000001', %s, 'edition_of', 0.99, %s, 'amazon-catalog-imdb-v1'),
                   ('B000000002', %s, 'edition_of', 0.65, %s, 'amazon-catalog-imdb-v1')
        ''', (movie_a, Jsonb({'strong': True}), movie_b, Jsonb({'weak': True})))
        for product in ('A000000001', 'B000000002'):
            conn.execute('''
                INSERT INTO external_work_candidate(
                    product_id, external_source, external_id, source_record_id,
                    work_type, primary_title, original_title, start_year, genres,
                    score, decision_status, evidence, rule_version)
                VALUES (%s, 'imdb', 'tt0000001', %s, 'movie', 'X', 'X', 2000,
                        ARRAY['Drama'], 0.65, 'candidate', '{}'::jsonb, 'imdb-candidate-v1')
            ''', (product, source))
    return canonical, movie_a, movie_b


def _state(name):
    with connect(dsn(name), autocommit=True) as conn:
        links = conn.execute('''
            SELECT product_id, movie_id::text, confidence::text, rule_version
            FROM product_movie ORDER BY product_id, movie_id
        ''').fetchall()
        movies = dict(conn.execute('SELECT movie_id::text, status FROM movie').fetchall())
        mappings = conn.execute('''
            SELECT from_entity::text, to_entity::text, kind, active
            FROM merge_mapping ORDER BY from_entity, kind
        ''').fetchall()
        decisions = conn.execute('''
            SELECT decision, entity_a::text, entity_b::text
            FROM merge_decision ORDER BY decision_id
        ''').fetchall()
    return links, movies, mappings, decisions


def test_single_sided_protection_and_idempotent_second_run(monkeypatch, tmp_path):
    monkeypatch.delenv('ETL_DATABASE_OVERRIDE', raising=False)
    monkeypatch.setattr(merge_movies, 'Path', lambda *args, **kwargs: tmp_path)
    name, admin = _temp_database()
    try:
        migrate(name)
        canonical, tentative_a, tentative_b = _seed(name)
        merge_movies.run(name)
        links, movies, mappings, decisions = _state(name)
        assert ('A000000001', str(canonical), '1.0', 'amazon-catalog-imdb-v1') in links
        assert ('B000000002', str(tentative_b), '0.3', 'movie-merge-v2') in links
        assert not any(row[0] == 'B000000002' and row[1] == str(canonical) for row in links)
        assert movies[str(canonical)] == 'active'
        assert movies[str(tentative_a)] == 'merged'
        assert movies[str(tentative_b)] == 'needs_review'
        assert any(row[0] == str(tentative_a) and row[1] == str(canonical)
                   and row[2] == 'promotion' and row[3] for row in mappings)
        assert not any(row[0] == str(tentative_b) and row[3] for row in mappings)
        assert any(row[0] == 'needs_review' for row in decisions)
        report = json.loads(next(tmp_path.glob('movie_merge_report_*.json')).read_text(encoding='utf-8'))
        assert report['demoted_count'] == 1
        assert report['demoted'][0]['demoted_asins'] == ['B000000002']
        assert report['demoted'][0]['protected_asins'] == ['A000000001']

        merge_movies.run(name)
        links2, movies2, mappings2, decisions2 = _state(name)
        assert links2 == links
        assert movies2 == movies
        assert mappings2 == mappings
        assert any(row[0] == 'needs_review' for row in decisions2)
        latest = sorted(tmp_path.glob('movie_merge_report_*.json'), key=lambda p: p.stat().st_mtime_ns)[-1]
        report2 = json.loads(latest.read_text(encoding='utf-8'))
        assert report2['demoted_count'] == 0
    finally:
        _drop_database(admin, name)


@pytest.mark.parametrize(
    ('name', 'a_confidence', 'b_confidence'),
    [
        ('strong_weak', '1.0', '0.65'),
        ('weak_strong', '0.65', '1.0'),
        ('strong_strong', '0.97', '0.96'),
        ('weak_weak', '0.65', '0.60'),
        ('threshold_strong_weak', '0.95', '0.94'),
        ('threshold_equal', '0.95', '0.95'),
    ],
)
def test_protection_matrix_in_database(monkeypatch, tmp_path, name, a_confidence, b_confidence):
    monkeypatch.delenv('ETL_DATABASE_OVERRIDE', raising=False)
    monkeypatch.setattr(merge_movies, 'Path', lambda *args, **kwargs: tmp_path)
    database, admin = _temp_database()
    try:
        migrate(database)
        canonical, tentative_a, tentative_b = _seed(database, a_confidence, b_confidence)
        merge_movies.run(database)
        links, movies, mappings, decisions = _state(database)
        a_protected = float(a_confidence) >= 0.95
        b_protected = float(b_confidence) >= 0.95
        a_movie = canonical if a_protected else tentative_a
        b_movie = canonical if b_protected else tentative_b
        a_link = next(row for row in links if row[0] == 'A000000001')
        b_link = next(row for row in links if row[0] == 'B000000002')
        assert a_link[1] == str(a_movie)
        assert b_link[1] == str(b_movie)
        assert float(a_link[2]) == (float(a_confidence) if a_protected else 0.3)
        assert float(b_link[2]) == (float(b_confidence) if b_protected else 0.3)
        assert movies[str(canonical)] == ('active' if (a_protected or b_protected) else 'retired')
        assert movies[str(tentative_a)] == ('merged' if a_protected else 'needs_review')
        assert movies[str(tentative_b)] == ('merged' if b_protected else 'needs_review')
        assert any(row[0] == str(tentative_a) and row[3] for row in mappings) == a_protected
        assert any(row[0] == str(tentative_b) and row[3] for row in mappings) == b_protected
        assert any(row[0] == 'needs_review' for row in decisions)
        report = json.loads(next(tmp_path.glob('movie_merge_report_*.json')).read_text(encoding='utf-8'))
        assert report['demoted_count'] == (0 if (a_protected and b_protected) else 1)
        if not (a_protected and b_protected):
            weak = []
            if not a_protected:
                weak.append('A000000001')
            if not b_protected:
                weak.append('B000000002')
            assert report['demoted'][0]['demoted_asins'] == weak

        merge_movies.run(database)
        links2, movies2, mappings2, decisions2 = _state(database)
        assert links2 == links
        assert movies2 == movies
        assert mappings2 == mappings
        assert any(row[0] == 'needs_review' for row in decisions2)
        latest = sorted(tmp_path.glob('movie_merge_report_*.json'), key=lambda p: p.stat().st_mtime_ns)[-1]
        assert json.loads(latest.read_text(encoding='utf-8'))['demoted_count'] == 0
    finally:
        _drop_database(admin, database)


def test_cross_movie_rebinding_keeps_existing_strong_link(monkeypatch, tmp_path):
    monkeypatch.delenv('ETL_DATABASE_OVERRIDE', raising=False)
    monkeypatch.setattr(merge_movies, 'Path', lambda *args, **kwargs: tmp_path)
    database, admin = _temp_database()
    try:
        migrate(database)
        canonical, movie_a, movie_b = _seed_cross_movie(database)
        merge_movies.run(database)
        links, movies, mappings, decisions = _state(database)
        a_link = next(row for row in links if row[0] == 'A000000001')
        b_link = next(row for row in links if row[0] == 'B000000002')
        assert a_link[1] == str(movie_a)
        assert a_link[2] == '0.99'
        assert b_link[1] == str(canonical)
        assert b_link[2] == '0.65'
        assert movies[str(movie_a)] == 'active'
        assert movies[str(movie_b)] == 'merged'
        assert movies[str(canonical)] == 'active'
        assert any(row[0] == 'merge' for row in decisions)
        report = json.loads(next(tmp_path.glob('movie_merge_report_*.json')).read_text(encoding='utf-8'))
        assert any(item['asin'] == 'A000000001'
                   and item['reason'] == 'existing_high_confidence_active_link_different_movie'
                   for item in report['protected'])
        assert report['executed'][0]['protected_asins'] == ['A000000001']

        merge_movies.run(database)
        links2, movies2, mappings2, decisions2 = _state(database)
        assert links2 == links
        assert movies2 == movies
        assert mappings2 == mappings
    finally:
        _drop_database(admin, database)
