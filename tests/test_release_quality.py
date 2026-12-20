"""对归档的规范化结果执行验收检查，防止规则回归。"""
import gzip
import hashlib
import json
from pathlib import Path

import pytest

from etl.release import RULE_VERSION
from etl.release.collect import load_batches, package
from etl.release.quality import check, issues
from etl.release.report import build

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / 'docs/evidence/release/normalized-v3'
ARCHIVE = ROOT / 'docs/evidence/release/full-20261220'


def load_jsonl(name, directory=EVIDENCE):
    with gzip.open(directory / name, 'rt', encoding='utf-8') as handle:
        return [json.loads(line) for line in handle]


@pytest.fixture(scope='module')
def artifacts():
    summary = json.loads((EVIDENCE / 'summary.json').read_text(encoding='utf-8'))
    return summary, load_jsonl('events.jsonl.gz'), load_jsonl('selection.jsonl.gz')


def mutate(artifacts):
    summary, events, selection = artifacts
    return summary, [dict(row) for row in events], [dict(row) for row in selection]


def codes(results):
    return {row['code'] for row in issues(results)}


def test_manifest_checksums():
    manifest = json.loads((EVIDENCE / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['rule_version'] == RULE_VERSION
    for name, item in manifest['files'].items():
        assert hashlib.sha256((EVIDENCE / name).read_bytes()).hexdigest() == item['sha256'], name


def test_quality_checks_pass(artifacts):
    summary, events, selection = artifacts
    assert issues(check(events, selection, summary)) == []


def test_archived_counts(artifacts):
    summary, events, selection = artifacts
    assert summary['movies'] == 15063
    assert summary['batches'] == 252
    assert summary['raw'] == dict(raw_rows=31156, events=31153, duplicates=3, unknown_movie=0)
    assert len(events) == 31153
    assert len({(row['movie_id'], row['rule']) for row in selection}) == len(selection)


def test_precision_distribution(artifacts):
    summary, _, _ = artifacts
    precision = summary['precision_movies']
    assert (precision['day'], precision['month'], precision['year'], precision['decade'],
            precision['none']) == (6280, 64, 7439, 1, 1279)
    assert sum(precision.values()) == 15063


def test_review_weighted_coverage(artifacts):
    summary, _, _ = artifacts
    weighted = summary['review_weighted']
    assert weighted['day_reviews'] == 523776
    assert weighted['month_reviews'] == 524876
    assert weighted['day'] == 0.79
    assert weighted['month_or_better'] == 0.7916


def test_single_primary_per_movie(artifacts):
    _, _, selection = artifacts
    primaries = [row['movie_id'] for row in selection if row['is_primary']]
    assert len(primaries) == len(set(primaries)) == 13784


def test_no_release_date_without_day_precision(artifacts):
    _, events, _ = artifacts
    assert [event for event in events
            if event['date_precision'] != 'day' and event['release_date'] is not None] == []
    decade = [event for event in events if event['date_precision'] == 'decade']
    assert len(decade) == 1
    assert decade[0]['release_year'] is None and decade[0]['release_decade'] == 2000


def test_multi_entity_sources_are_preserved(artifacts):
    summary, events, _ = artifacts
    first_shot = summary['ambiguous_detail']['tt0107399']
    assert len(first_shot) == 3
    sources = {event['wikidata_qid'] for event in events if event['tconst'] == 'tt0107399'}
    assert sources == set(first_shot)
    assert summary['canonical_entities']['tt0107399'] in first_shot


def test_conflict_classification(artifacts):
    summary, _, _ = artifacts
    conflicts = summary['conflicts']
    assert conflicts['selection_year_mismatch'] == 1320
    assert conflicts['all_event_year_mismatch'] == 628
    assert conflicts['selection_year_mismatch'] + conflicts['all_event_year_mismatch'] == 1948
    assert summary['entity_match'] == {'single_entity': 13780, 'multi_entity': 4}


def test_missing_primary_is_rejected(artifacts):
    summary, events, selection = mutate(artifacts)
    target = next(row['movie_id'] for row in selection if row['is_primary'])
    for row in selection:
        if row['movie_id'] == target:
            row['is_primary'] = False
    assert 'REL-06' in codes(check(events, selection, summary))


def test_cross_movie_reference_is_rejected(artifacts):
    summary, events, selection = mutate(artifacts)
    first, first_event = [(row['movie_id'], row['release_event_id']) for row in selection if row['is_primary']][0]
    second_event = next(row['release_event_id'] for row in selection
                        if row['is_primary'] and row['movie_id'] != first)
    for row in selection:
        if row['movie_id'] == first and row['release_event_id'] == first_event:
            row['release_event_id'] = second_event
            break
    assert 'REL-21' in codes(check(events, selection, summary))


def test_duplicate_rule_is_rejected(artifacts):
    summary, events, selection = mutate(artifacts)
    selection.append(dict(next(row for row in selection if row['rule'] == 'no_event'),
                         is_primary=False))
    assert 'REL-27' in codes(check(events, selection, summary))


def test_offline_rebuild_matches_archive(tmp_path):
    summary, rebuilt, rebuilt_selection, _ = build(
        ARCHIVE, tmp_path, EVIDENCE, EVIDENCE / 'locations.json', offline=True,
        reference=EVIDENCE / 'reference.json.gz')
    _, events, selection = json.loads((EVIDENCE / 'summary.json').read_text(encoding='utf-8')), \
        load_jsonl('events.jsonl.gz'), load_jsonl('selection.jsonl.gz')
    assert summary['rule_version'] == RULE_VERSION
    assert {row['release_event_id'] for row in rebuilt} == {row['release_event_id'] for row in events}
    assert {(row['movie_id'], row['rule'], row['release_event_id']) for row in rebuilt_selection} == \
           {(row['movie_id'], row['rule'], row['release_event_id']) for row in selection}
    assert issues(check(rebuilt, rebuilt_selection, summary)) == []


def test_package_roundtrip(tmp_path):
    source = tmp_path / 'collect'
    (source / 'batches').mkdir(parents=True)
    (source / 'batches' / 'batch-0001.json').write_text(json.dumps(
        dict(batch=1, retrieved_at='2026-12-20T00:00:00+00:00', query='SELECT', rows=[])), encoding='utf-8')
    count, movies = package(source, {'m1': 'tt0000001'})
    assert (count, movies) == (1, 1)
    assert load_batches(source)[0]['batch'] == 1
    archived = json.loads(gzip.open(source / 'movies.json.gz', 'rt', encoding='utf-8').read())
    assert archived == {'m1': 'tt0000001'}