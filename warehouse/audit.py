"""人工抽样审计：生成可复现的分层盲审样本，并计算人工标签的验证指标。

工作文件只给判断所需的客观证据，不给模型结论、分层代码或置信度；模型结论、
分层规模和权重留在答案键。样本顺序用固定种子打乱，避免编号暗示类别。
"""
import argparse
import csv
import hashlib
import json
import math
import random
from pathlib import Path

from psycopg import connect, sql
from psycopg.rows import dict_row

from etl.local_db import dsn

SNAPSHOT = 'bulk_20261215_v2'
SCHEMA = f'wh_{SNAPSHOT}'
SEED = 20261215
MIN_OVERLAP = 10
RELIABLE_OVERLAP = 30
CLASS_LABELS = ('movie', 'series', 'boxset', 'non_film', 'unclear')
DECIDED_LABELS = ('movie', 'series', 'boxset', 'non_film')
EXCLUDED_CLASSES = ('series', 'boxset', 'non_movie')
SENTIMENT_LABELS = ('positive', 'neutral', 'negative')
TITLES_PATH = Path('data/reports/bulk/titles.json')

# 每层目标样本量；未列出的层按 50 或全查处理，小层一律全查。
CLASS_TARGETS = {
    ('movie', 'title_two_credit_names'): 150,
    ('movie', 'unique_title_credit_name'): 100,
    ('movie', 'exact_imdb_title_and_explicit_year'): 50,
    ('movie', 'confirmed_imdb_link'): None,
    ('movie', 'reviewed_catalogue_imdb_match'): None,
    ('movie', 'verified_harry_potter_installment'): None,
    ('series', 'explicit_tv_season'): 50,
    ('series', 'title_heuristics_no_external_confirmation'): None,
    ('boxset', 'explicit_collection'): 50,
    ('non_movie', 'title_heuristics_no_external_confirmation'): None,
    ('non_movie', 'reviewed_non_film_product'): None,
    ('pending', 'title_heuristics_no_external_confirmation'): 50,
    ('pending', 'insufficient_film_identity_evidence'): None,
}
# 无标题商品按外部目录候选标题再分三层，前两层抽样，第三层只报告规模。
UNTITLED_BASIS = ('pending', 'untitled_not_inspected')
UNTITLED_TARGETS = {'unique': 50, 'conflict': 50}
SENTIMENT_TARGETS = {'positive': 40, 'negative': 40, 'neutral': 20}

CLASS_COLUMNS = ['sample_id', 'product_id', 'title_raw', 'media_format', 'evidence',
                 'human_label', 'human_confidence', 'notes', 'adjudication', 'labeler']
CLASS_KEY_COLUMNS = ['sample_id', 'group', 'model_classification', 'model_basis',
                     'model_title_type', 'model_movie_title', 'model_movie_year',
                     'stratum_size', 'sample_size', 'weight']
SENTIMENT_COLUMNS = ['sample_id', 'review_id', 'movie_title', 'review_text',
                     'human_label', 'human_confidence', 'notes', 'adjudication', 'labeler']
SENTIMENT_KEY_COLUMNS = ['sample_id', 'model_label', 'compound', 'score_tenths',
                         'stratum_size', 'sample_size', 'weight']


def write_csv(path, columns, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as handle:
        return list(csv.DictReader(handle))


def shuffled(records, seed=SEED):
    order = list(range(len(records)))
    random.Random(seed).shuffle(order)
    return [records[index] for index in order]


def assign_files(output, rows, count, columns):
    """把工作文件按均衡轮转拆成 count 份，样本编号保持全局唯一。"""
    paths = []
    letters = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'[:count]
    for index, letter in enumerate(letters):
        path = Path(output).with_name(f'{Path(output).stem}-{letter}.csv')
        write_csv(path, columns, rows[index::count])
        paths.append(str(path))
    return paths


def pick(items, size, seed=SEED):
    ordered = sorted(items, key=lambda item: hashlib.md5(
        f"{item['product_id']}|{seed}".encode()).hexdigest())
    return ordered[:size]


def target_size(classification, basis, size, explicit):
    if explicit is None or explicit >= size:
        return size
    return min(size, explicit)


def load_candidates(path):
    with Path(path).open(encoding='utf-8') as handle:
        return json.load(handle)


def classification_strata(conn):
    rows = conn.execute("""
        select coalesce(pe.classification_evidence->>'basis', '(none)') as basis,
               pe.classification as classification,
               count(*) as n
        from public.product_edition pe
        group by 1, 2
        order by 2, 1
    """).fetchall()
    return [dict(basis=row['basis'], classification=row['classification'], size=row['n'])
            for row in rows]


def untitled_buckets(conn, candidates):
    """按外部目录候选标题把无标题商品分成唯一、冲突、无候选三类。"""
    rows = conn.execute("""
        select product_id, title_raw, media_format
        from public.product_edition
        where classification_evidence->>'basis' = 'untitled_not_inspected'
    """).fetchall()
    buckets = {'unique': [], 'conflict': [], 'none': []}
    for row in rows:
        entries = candidates.get(row['product_id'], [])
        keys = {entry['key'] for entry in entries}
        if not keys:
            buckets['none'].append(dict(row, entries=[]))
        elif len(keys) == 1:
            buckets['unique'].append(dict(row, entries=entries))
        else:
            buckets['conflict'].append(dict(row, entries=entries))
    return buckets


def candidate_evidence(entries):
    titles = []
    for entry in entries:
        if entry['title'] not in titles:
            titles.append(entry['title'])
    versions = sorted({entry['version'] for entry in entries})
    return (f"外部目录候选标题（需人工确认，来源 {', '.join(versions)}）：" +
            '；'.join(titles[:3]))


def evidence_text(row):
    parts = []
    if row['tconst']:
        parts.append(f"IMDb https://www.imdb.com/title/{row['tconst']}/")
    if row['movie_title']:
        year = row['release_year'] or '年份未知'
        parts.append(f"匹配片名 {row['movie_title']}（{year}）")
    if row['cast_names']:
        parts.append(f"演职员 {row['cast_names']}")
    if row['genre_names']:
        parts.append(f"类型 {row['genre_names']}")
    return '；'.join(parts) if parts else '无外部证据，仅商品标题'


def build_classification(conn, output, key, titles_path=TITLES_PATH, assign=0):
    candidates = load_candidates(titles_path)
    strata = classification_strata(conn)
    groups = {f'S{index:02d}': item for index, item in enumerate(strata, start=1)}
    records, population = [], []
    for group, item in groups.items():
        classification, basis, size = item['classification'], item['basis'], item['size']
        if (classification, basis) == UNTITLED_BASIS:
            continue
        limit = target_size(classification, basis, size,
                            CLASS_TARGETS.get((classification, basis), 50))
        selected = conn.execute(sql.SQL("""
            select pe.product_id, pe.title_raw, pe.media_format,
                   pe.classification_evidence->>'title_type' as title_type,
                   pe.classification_evidence->>'tconst' as tconst,
                   m.title as movie_title, m.release_year,
                   casting.names as cast_names, genres.names as genre_names
            from public.product_edition pe
            left join public.product_movie pm
                   on pm.product_id = pe.product_id and pm.relation_type = 'edition_of'
            left join {}.movie m on m.movie_id = pm.movie_id::text
            left join lateral (
                select string_agg(person_name, ' / ' order by person_name) as names
                from (select distinct person_name from {}.credit
                      where movie_id = m.movie_id and role in ('cast', 'starring')
                      order by person_name limit 3) cast_names
            ) casting on true
            left join lateral (
                select string_agg(genre, ' / ' order by genre) as names
                from (select distinct genre from {}.genre
                      where movie_id = m.movie_id order by genre limit 3) genre_names
            ) genres on true
            where pe.classification = %s
              and coalesce(pe.classification_evidence->>'basis', '(none)') = %s
            order by md5(pe.product_id || %s)
            limit %s
        """).format(sql.Identifier(SCHEMA), sql.Identifier(SCHEMA),
                    sql.Identifier(SCHEMA)),
            (classification, basis, str(SEED), limit)).fetchall()
        weight = size / len(selected) if selected else None
        for row in selected:
            records.append((dict(product_id=row['product_id'], title_raw=row['title_raw'],
                                 media_format=row['media_format'] or '',
                                 evidence=evidence_text(row)),
                            dict(group=group, model_classification=classification,
                                 model_basis=basis,
                                 model_title_type=row['title_type'] or '',
                                 model_movie_title=row['movie_title'] or '',
                                 model_movie_year=row['release_year'] or '',
                                 stratum_size=size, sample_size=len(selected),
                                 weight=f'{weight:.6f}')))
        population.append(dict(group=group, classification=classification, basis=basis,
                               stratum_size=size, sample_size=len(selected), labelable=True))

    buckets = untitled_buckets(conn, candidates)
    for name, code, label in (('unique', 'S12A', '外部目录唯一候选标题'),
                              ('conflict', 'S12B', '外部目录冲突候选标题'),
                              ('none', 'S12C', '无候选标题')):
        size = len(buckets[name])
        if name == 'none':
            population.append(dict(group=code, classification='pending',
                                   basis=f'untitled_not_inspected/{label}',
                                   stratum_size=size, sample_size=0, labelable=False))
            continue
        selected = pick(buckets[name], UNTITLED_TARGETS[name])
        weight = size / len(selected) if selected else None
        for row in selected:
            records.append((dict(product_id=row['product_id'], title_raw='',
                                 media_format=row['media_format'] or '',
                                 evidence=candidate_evidence(row['entries'])),
                            dict(group=code, model_classification='pending',
                                 model_basis=f'untitled_not_inspected/{label}',
                                 model_title_type='', model_movie_title='',
                                 model_movie_year='', stratum_size=size,
                                 sample_size=len(selected),
                                 weight=f'{weight:.6f}')))
        population.append(dict(group=code, classification='pending',
                               basis=f'untitled_not_inspected/{label}',
                               stratum_size=size, sample_size=len(selected), labelable=True))

    work, keys = [], []
    for index, (row, entry) in enumerate(shuffled(records), start=1):
        work.append(dict(sample_id=index, **row, human_label='', human_confidence='',
                         notes='', adjudication='', labeler=''))
        keys.append(dict(sample_id=index, **entry))
    write_csv(output, CLASS_COLUMNS, work)
    write_csv(key, CLASS_KEY_COLUMNS, keys)
    Path(key).with_name(f'{Path(key).stem}-strata.json').write_text(
        json.dumps(dict(seed=SEED, strata=population), ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8')
    assigned = assign_files(output, work, assign, CLASS_COLUMNS) if assign else []
    labelable = sum(item['stratum_size'] for item in population if item['labelable'])
    return dict(samples=len(work), strata=len(population), labelable_population=labelable,
                unlabelable=[dict(classification=item['classification'], basis=item['basis'],
                                  size=item['stratum_size'])
                             for item in population if not item['labelable']],
                assigned=assigned)


def build_sentiment(conn, output, key, snapshot=SNAPSHOT, assign=0):
    schema = snapshot if snapshot.startswith('wh_') else f'wh_{snapshot}'
    records, population = [], []
    for label, requested in SENTIMENT_TARGETS.items():
        size = conn.execute(sql.SQL('select count(*) as n from {}.review where body_sentiment = %s')
                            .format(sql.Identifier(schema)), (label,)).fetchone()['n']
        limit = min(requested, size)
        selected = conn.execute(sql.SQL("""
            select r.review_id, m.title, r.review_text, r.score_tenths,
                   s.compound, s.label
            from {}.review r
            join {}.movie m on m.movie_id = r.movie_id
            join public.review_body_sentiment s
              on s.source_file_id = r.source_file_id and s.record_no = r.record_no
            where r.body_sentiment = %s and s.label = r.body_sentiment
            order by md5(r.review_id || %s)
            limit %s
        """).format(sql.Identifier(schema), sql.Identifier(schema)),
            (label, str(SEED), limit)).fetchall()
        weight = size / len(selected) if selected else None
        for row in selected:
            records.append((dict(review_id=row['review_id'], movie_title=row['title'],
                                 review_text=row['review_text']),
                            dict(model_label=label, compound=row['compound'],
                                 score_tenths=row['score_tenths'], stratum_size=size,
                                 sample_size=len(selected), weight=f'{weight:.6f}')))
        population.append(dict(classification=label, stratum_size=size,
                               sample_size=len(selected)))
    work, keys = [], []
    for index, (row, entry) in enumerate(shuffled(records), start=1):
        work.append(dict(sample_id=index, **row, human_label='', human_confidence='',
                         notes='', adjudication='', labeler=''))
        keys.append(dict(sample_id=index, **entry))
    write_csv(output, SENTIMENT_COLUMNS, work)
    write_csv(key, SENTIMENT_KEY_COLUMNS, keys)
    assigned = assign_files(output, work, assign, SENTIMENT_COLUMNS) if assign else []
    return dict(samples=len(work), strata=len(population), assigned=assigned)


def normalize(value, allowed):
    text = (value or '').strip().lower().replace('-', '_').replace(' ', '_')
    aliases = {'nonfilm': 'non_film', 'non_film_product': 'non_film', 'tv': 'series',
               'tv_series': 'series', 'collection': 'boxset', 'box_set': 'boxset',
               'pos': 'positive', 'neg': 'negative', 'neu': 'neutral', 'mixed': 'neutral'}
    return aliases.get(text, text) if text else ''


def load_labels(paths, allowed):
    """读取标注文件。

    final 标签优先用仲裁结果；Kappa 只用各文件独立的 human_label，避免仲裁
    结果被重复计入一致性。
    """
    labels, labelers, raw_maps = {}, [], []
    for path in paths:
        name = Path(path).stem
        labelers.append(name)
        current = {}
        for row in read_csv(path):
            key = row['sample_id'].strip()
            if not key or key in current:
                raise ValueError(f'{name} 样本号重复或缺失 {key}')
            raw = normalize(row.get('human_label'), allowed)
            invalid_value = raw if raw and raw not in allowed else ''
            raw = '' if invalid_value else raw
            adjudicated = normalize(row.get('adjudication'), allowed)
            if adjudicated and adjudicated not in allowed:
                invalid_value = invalid_value or adjudicated
                adjudicated = ''
            value = dict(label=adjudicated or raw, raw=raw, adjudication=adjudicated,
                         confidence=row.get('human_confidence', ''),
                         labeler=row.get('labeler') or name,
                         invalid_value=invalid_value)
            current[key] = raw
            labels.setdefault(key, []).append(value)
        raw_maps.append((name, current))
    return labels, labelers, raw_maps


def cohen_kappa(first, second):
    pairs = [(a, b) for a, b in zip(first, second) if a and b]
    if not pairs:
        return None
    total = len(pairs)
    observed = sum(1 for a, b in pairs if a == b) / total
    categories = {value for pair in pairs for value in pair}
    expected = sum((sum(1 for a, _ in pairs if a == c) / total) *
                   (sum(1 for _, b in pairs if b == c) / total) for c in categories)
    return None if expected >= 1 else (observed - expected) / (1 - expected)


def pairwise_kappa(maps):
    from itertools import combinations
    results = []
    for (a, first), (b, second) in combinations(maps, 2):
        ids = sorted(k for k in first.keys() & second.keys() if first[k] and second[k])
        if not ids:
            continue
        k = cohen_kappa([first[x] for x in ids], [second[x] for x in ids])
        results.append(dict(first=a, second=b, overlap=len(ids),
                            kappa=k if len(ids)>=MIN_OVERLAP else None,
                            reliable=k is not None and len(ids)>=RELIABLE_OVERLAP))
    return results


def best_kappa(maps):
    """两两计算独立标注的一致性，返回重叠最多的一对。"""
    best = None
    for index, (first_name, first) in enumerate(maps):
        for second_name, second in maps[index + 1:]:
            shared = [key for key in first if key in second and first[key] and second[key]]
            if len(shared) < MIN_OVERLAP:
                continue
            value = cohen_kappa([first[key] for key in shared], [second[key] for key in shared])
            if value is None:
                continue
            if best is None or len(shared) > best['overlap']:
                best = dict(first=first_name, second=second_name, overlap=len(shared),
                            kappa=value, reliable=len(shared) >= RELIABLE_OVERLAP)
    return best


def wilson(success, total, z=1.96):
    if not total:
        return None, None
    p = success / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)


def effective_size(weights):
    total = sum(weights)
    squares = sum(weight * weight for weight in weights)
    return (total * total / squares) if squares else 0.0


def prf(confusion, label):
    true_positive = confusion.get((label, label), 0)
    predicted = sum(count for (model, human), count in confusion.items() if model == label)
    actual = sum(count for (model, human), count in confusion.items() if human == label)
    precision = true_positive / predicted if predicted else None
    recall = true_positive / actual if actual else None
    if precision is None or recall is None:
        f1 = None
    elif precision + recall == 0:
        f1 = 0.0
    else:
        f1 = 2 * precision * recall / (precision + recall)
    return dict(precision=precision, recall=recall, f1=f1, support=actual)


def invalid_labels(labels):
    return sorted({value['invalid_value'] for values in labels.values() for value in values
                   if value['invalid_value']})


def merged_labels(labels):
    """合并标注：仲裁值优先，其次唯一独立标签；冲突且未仲裁时标记为争议。"""
    final, conflicts = {}, []
    for key, values in labels.items():
        decisions = {v['adjudication'] for v in values if v['adjudication']}
        if len(decisions)>1:
            conflicts.append(key)
            continue
        adjudicated = next(iter(decisions), None)
        distinct = {value['raw'] for value in values if value['raw']}
        if adjudicated:
            final[key] = adjudicated
        elif len(distinct) == 1:
            final[key] = distinct.pop()
        elif len(distinct) > 1:
            conflicts.append(key)
    return final, conflicts


def weighted_from(entries):
    """按层规模加权的电影占比。"""
    weight = sum(entry['stratum_size'] for entry in entries)
    if not weight:
        return None
    return sum(entry['stratum_size'] * entry['movie_rate'] for entry in entries) / weight


def score_classification(labels_paths, key_path):
    key_rows = read_csv(key_path)
    key = {row['sample_id']: row for row in key_rows}
    labels, labelers, maps = load_labels(labels_paths, CLASS_LABELS)
    if len(key)!=len(key_rows) or labels.keys()-key.keys():
        raise ValueError('答案键重复或存在未知样本号')
    final, conflicts = merged_labels(labels)
    invalid = invalid_labels(labels)
    strata, confusion, unclear = {}, {}, 0
    for sample_id, row in key.items():
        group = row['group']
        entry = strata.setdefault(group, dict(
            group=group, classification=row['model_classification'], basis=row['model_basis'],
            stratum_size=int(row['stratum_size']), sample_size=int(row['sample_size']),
            decided=0, movie=0, unclear=0, labels={}))
        label = final.get(sample_id)
        if not label:
            continue
        if label not in DECIDED_LABELS:
            entry['unclear'] += 1
            unclear += 1
            continue
        entry['decided'] += 1
        entry['movie'] += label == 'movie'
        entry['labels'][label] = entry['labels'].get(label, 0) + 1
        confusion[(row['model_classification'], label)] = \
            confusion.get((row['model_classification'], label), 0) + 1
    for entry in strata.values():
        entry['movie_rate'] = entry['movie'] / entry['decided'] if entry['decided'] else None
        low, high = wilson(entry['movie'], entry['decided'])
        entry['movie_rate_ci95'] = [low, high]
    covered = [entry for entry in strata.values() if entry['decided']]
    covered_population = sum(entry['stratum_size'] for entry in covered)
    population = sum(entry['stratum_size'] for entry in strata.values())
    movie_strata = [entry for entry in covered if entry['classification'] == 'movie']
    excluded_strata = [entry for entry in covered
                       if entry['classification'] in EXCLUDED_CLASSES]
    pending_strata = [entry for entry in covered if entry['classification'] == 'pending']
    precision = weighted_from(movie_strata)
    excluded_rate = weighted_from(excluded_strata)
    movie_population = sum(entry['stratum_size'] for entry in movie_strata)
    excluded_population = sum(entry['stratum_size'] for entry in excluded_strata)
    true_positive = movie_population * precision if precision is not None else None
    missed = (excluded_population * excluded_rate
              if excluded_rate is not None and excluded_population else None)
    recall = (true_positive / (true_positive + missed)
              if true_positive is not None and missed is not None and true_positive + missed
              else None)
    decided_total = sum(entry['decided'] for entry in strata.values())
    return dict(kind='classification', samples=len(key), labeled=len(final),
                decided=decided_total, unclear=unclear,
                unclear_rate=unclear / (decided_total + unclear) if (decided_total + unclear) else None,
                unlabeled=sorted(set(key) - set(final)),
                invalid_labels=invalid, conflicts=sorted(conflicts),
                strata=sorted(strata.values(), key=lambda item: item['group']),
                confusion={f'{model}->{human}': count
                           for (model, human), count in sorted(confusion.items())},
                movie_class_precision=precision,
                movie_class_population=movie_population,
                excluded_movie_rate=excluded_rate,
                excluded_population=excluded_population,
                pending_movie_rate=weighted_from(pending_strata),
                pending_population=sum(entry['stratum_size'] for entry in pending_strata),
                estimated_missed_movies=missed,
                estimated_recall=recall,
                covered_population=covered_population, population=population,
                labelers=labelers, kappa=best_kappa(maps), pairwise_kappa=pairwise_kappa(maps))


def score_sentiment(labels_paths, key_path):
    key_rows = read_csv(key_path)
    key = {row['sample_id']: row for row in key_rows}
    labels, labelers, maps = load_labels(labels_paths, SENTIMENT_LABELS)
    if len(key)!=len(key_rows) or labels.keys()-key.keys():
        raise ValueError('答案键重复或存在未知样本号')
    final, conflicts = merged_labels(labels)
    invalid = invalid_labels(labels)
    confusion, strata = {}, {}
    weighted_confusion, weights = {}, []
    for sample_id, row in key.items():
        label = final.get(sample_id)
        if not label:
            continue
        model = row['model_label']
        weight = float(row['weight'])
        confusion[(model, label)] = confusion.get((model, label), 0) + 1
        weighted_confusion[(model, label)] = weighted_confusion.get((model, label), 0.0) + weight
        weights.append(weight)
        entry = strata.setdefault(model, dict(model_label=model, labeled=0, correct=0,
                                              labels={}, stratum_size=int(row['stratum_size']),
                                              sample_size=int(row['sample_size'])))
        entry['labeled'] += 1
        entry['correct'] += label == model
        entry['labels'][label] = entry['labels'].get(label, 0) + 1
    for entry in strata.values():
        entry['accuracy'] = entry['correct'] / entry['labeled'] if entry['labeled'] else None
        low, high = wilson(entry['correct'], entry['labeled'])
        entry['accuracy_ci95'] = [low, high]
    total = sum(confusion.values())
    correct = sum(count for (model, human), count in confusion.items() if model == human)
    accuracy = correct / total if total else None
    low, high = wilson(correct, total)
    total_weight = sum(weights)
    weighted_accuracy = (sum(weighted for (model, human), weighted in weighted_confusion.items()
                             if model == human) / total_weight) if total_weight else None
    n_eff = effective_size(weights)
    wlow, whigh = wilson(weighted_accuracy * n_eff, n_eff) if n_eff else (None, None)
    human_positive = sum(count for (_, human), count in confusion.items() if human == 'positive')
    weighted_positive = sum(weighted for (_, human), weighted in weighted_confusion.items()
                            if human == 'positive')
    return dict(kind='sentiment', samples=len(key), labeled=len(final),
                unlabeled=sorted(set(key) - set(final)),
                invalid_labels=invalid, conflicts=sorted(conflicts),
                strata=sorted(strata.values(), key=lambda item: item['model_label']),
                confusion={f'{model}->{human}': count
                           for (model, human), count in sorted(confusion.items())},
                weighted_confusion={f'{model}->{human}': round(value, 3)
                                    for (model, human), value in sorted(weighted_confusion.items())},
                accuracy=accuracy, accuracy_ci95=[low, high],
                metrics={label: prf(confusion, label) for label in SENTIMENT_LABELS},
                all_positive_baseline=human_positive / total if total else None,
                weighted_accuracy=weighted_accuracy, weighted_accuracy_ci95=[wlow, whigh],
                weighted_metrics={label: prf(weighted_confusion, label)
                                  for label in SENTIMENT_LABELS},
                weighted_all_positive_baseline=(weighted_positive / total_weight
                                                if total_weight else None),
                effective_sample_size=round(n_eff, 2),
                labelers=labelers, kappa=best_kappa(maps), pairwise_kappa=pairwise_kappa(maps))


def summary(result):
    if result['kind'] == 'classification':
        lines = [f"样本 {result['samples']}，已标注 {result['labeled']}，待标注 "
                 f"{len(result['unlabeled'])}，其中无法判断 {result['unclear']} 条"
                 + (f"（{result['unclear_rate']:.1%}）" if result['unclear_rate'] is not None
                    else '')
                 + "，不计入比例分母"]
        lines.append('分层人类判为电影的比例（已排除 unclear，含 95% 区间）：')
        for entry in result['strata']:
            low, high = entry['movie_rate_ci95']
            rate = '未标注' if entry['movie_rate'] is None else \
                f"{entry['movie_rate']:.1%} [{low:.1%}, {high:.1%}] ({entry['movie']}/{entry['decided']})"
            lines.append(f"  {entry['group']} {entry['classification']}/{entry['basis']}"
                         f"（总体 {entry['stratum_size']}）：{rate}")
        if result['movie_class_precision'] is not None:
            lines.append(f"电影商品查准率 {result['movie_class_precision']:.2%}"
                         f"（总体 {result['movie_class_population']}）")
        if result['excluded_movie_rate'] is not None:
            lines.append(f"被判为剧集/合集/非电影的样本中实为电影的比例："
                         f"{result['excluded_movie_rate']:.2%}"
                         f"（总体 {result['excluded_population']}）")
        if result['pending_movie_rate'] is not None:
            lines.append(f"待确认样本中实为电影的比例：{result['pending_movie_rate']:.2%}"
                         f"（总体 {result['pending_population']}）")
        if result['estimated_recall'] is not None:
            lines.append(f"估计漏判电影商品 {result['estimated_missed_movies']:.0f} 个，"
                         f"已分类商品的条件召回率 {result['estimated_recall']:.2%}（不含待确认）")
        lines.append('模型分类 × 人工标签：' + json.dumps(result['confusion'], ensure_ascii=False))
    else:
        lines = [f"样本 {result['samples']}，已标注 {result['labeled']}，待标注 "
                 f"{len(result['unlabeled'])}"]
        if result['accuracy'] is not None:
            low, high = result['accuracy_ci95']
            lines.append(f"样本准确率 {result['accuracy']:.1%} [{low:.1%}, {high:.1%}]")
            lines.append(f"加权准确率 {result['weighted_accuracy']:.2%} "
                         f"[{result['weighted_accuracy_ci95'][0]:.1%}, "
                         f"{result['weighted_accuracy_ci95'][1]:.1%}]，"
                         f"有效样本量 {result['effective_sample_size']}")
            lines.append(f"全判正面基线：样本 {result['all_positive_baseline']:.1%}，"
                         f"加权 {result['weighted_all_positive_baseline']:.1%}")
        for label in SENTIMENT_LABELS:
            sample = result['metrics'][label]
            weighted = result['weighted_metrics'][label]
            lines.append(f"  {label}: 样本 P/R/F1={sample['precision']}/{sample['recall']}/"
                         f"{sample['f1']}，加权 P/R/F1={weighted['precision']}/"
                         f"{weighted['recall']}/{weighted['f1']}")
        lines.append('模型 × 人工：' + json.dumps(result['confusion'], ensure_ascii=False))
    if result['invalid_labels']:
        lines.append('非法标签：' + ', '.join(result['invalid_labels']))
    if result['conflicts']:
        lines.append(f"未仲裁的争议样本 {len(result['conflicts'])} 条：" +
                     ', '.join(result['conflicts']))
    if result['kappa']:
        kappa = result['kappa']
        lines.append(f"标注一致性：{kappa['first']} vs {kappa['second']}，"
                     f"重叠 {kappa['overlap']} 条，Kappa={kappa['kappa']:.3f}"
                     f"（{'可靠' if kappa['reliable'] else '重叠不足 30 条，仅供参考'}）")
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description='生成人工审计样本并计算验证指标')
    sub = parser.add_subparsers(dest='command', required=True)

    build_class = sub.add_parser('build-classification', help='生成电影分类分层盲审样本')
    build_class.add_argument('--database', default='etl')
    build_class.add_argument('--output', default='data/reports/classification-audit-v4.csv')
    build_class.add_argument('--key', default='data/reports/classification-audit-v4-key.csv')
    build_class.add_argument('--titles', default=str(TITLES_PATH))
    build_class.add_argument('--assign', type=int, default=0,
                             help='按均衡轮转拆成 N 份标注文件')

    build_sent = sub.add_parser('build-sentiment', help='生成评论情感盲审样本')
    build_sent.add_argument('--database', default='etl')
    build_sent.add_argument('--snapshot', default=SNAPSHOT)
    build_sent.add_argument('--output', default='data/reports/sentiment-audit-v4.csv')
    build_sent.add_argument('--key', default='data/reports/sentiment-audit-v4-key.csv')
    build_sent.add_argument('--assign', type=int, default=0)

    score_class = sub.add_parser('score-classification', help='计算分类人工验证指标')
    score_class.add_argument('--labels', action='append', required=True)
    score_class.add_argument('--key', default='data/reports/classification-audit-v4-key.csv')
    score_class.add_argument('--output')

    score_sent = sub.add_parser('score-sentiment', help='计算情感人工验证指标')
    score_sent.add_argument('--labels', action='append', required=True)
    score_sent.add_argument('--key', default='data/reports/sentiment-audit-v4-key.csv')
    score_sent.add_argument('--output')

    args = parser.parse_args()
    if args.command.startswith('build'):
        conn = connect(dsn(args.database))
        conn.row_factory = dict_row
        try:
            if args.command == 'build-classification':
                result = build_classification(conn, args.output, args.key,
                                              args.titles, args.assign)
            else:
                result = build_sentiment(conn, args.output, args.key, args.snapshot,
                                         args.assign)
        finally:
            conn.close()
        print(json.dumps(result, ensure_ascii=False))
        return

    result = (score_classification(args.labels, args.key) if args.command == 'score-classification'
              else score_sentiment(args.labels, args.key))
    print(summary(result))
    if args.output:
        Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n',
                                     encoding='utf-8')
        print(f'已写入 {args.output}')


if __name__ == '__main__':
    main()
