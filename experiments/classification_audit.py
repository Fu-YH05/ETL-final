"""分类分层抽样与质量评估（B 工作包）。

两种模式：

  --build     从 public.product_edition 分层抽样，生成抽样框与盲标工作簿
  --analyze   读取标注结果，计算查准率、加权估计、置信区间与标注一致性

设计要点：
  * 抽样框为全部 253,059 个商品，按系统分类与评论量分层，固定随机种子可复现；
  * 盲标文件不含系统分类，系统结论只写入 key 文件，评估时再合并；
  * 标注允许"证据不足"，评估时单列，并给出上下界；
  * 置信区间用 Clopper-Pearson（单层比例）与分层自助法（加权估计）；
  * 商品数与评论数分别加权，不把商品占比直接乘总评论数。
"""
import argparse
import csv
import json
import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from psycopg import connect

from etl.local_db import dsn

ROOT = Path(__file__).resolve().parents[1]
SEED = 20261225
RUN = '2026-12-25'
OUT_DIR = ROOT / 'outputs' / f'classification-audit-{RUN}'
EVIDENCE = ROOT / 'docs' / 'evidence' / 'classification' / RUN

PLAN = {
    'confirmed_movie': 80,
    'confirmed_series': 40,
    'confirmed_other': 30,
    'pending_high': 80,
    'pending_mid': 80,
    'pending_tail': 80,
}

LABELS = {
    '单一电影': 'movie',
    '电视剧或剧集': 'series',
    '电影合集': 'boxset',
    '其他商品': 'other',
    '证据不足': 'insufficient',
}

# bulk_release_v3 已发布的待确认口径总量，用作加权估计的控制量。
PENDING_RAW_REVIEWS = 7_102_938
PENDING_VALID_REVIEWS = 7_102_862

DECISIVE = {'movie', 'series', 'boxset', 'other'}


def betacf(a, b, x):
    """不完全贝塔函数连分式（Numerical Recipes）。"""
    tiny = 1e-30
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 200):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-12:
            break
    return h


def betainc(a, b, x):
    """正则化不完全贝塔函数 I_x(a, b)。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbeta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    front = math.exp(lbeta + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * betacf(a, b, x) / a
    return 1.0 - front * betacf(b, a, 1.0 - x) / b


def beta_ppf(p, a, b):
    """贝塔分布分位数，二分求解。"""
    low, high = 0.0, 1.0
    for _ in range(80):
        mid = (low + high) / 2.0
        if betainc(a, b, mid) < p:
            low = mid
        else:
            high = mid
    return (low + high) / 2.0


def clopper_pearson(k, n, alpha=0.05):
    """二项比例精确区间；k=0 或 k=n 时单侧退化。"""
    if n == 0:
        return (0.0, 1.0)
    low = 0.0 if k == 0 else beta_ppf(alpha / 2.0, k, n - k + 1)
    high = 1.0 if k == n else beta_ppf(1 - alpha / 2.0, k + 1, n - k)
    return (low, high)


def load_population(conn):
    """读取商品、分类与逐 ASIN 评论数，返回抽样框。"""
    counts = {
        row[0]: int(row[1])
        for row in conn.execute('SELECT asin, count(*) FROM public.raw_review GROUP BY asin').fetchall()
    }
    rows = conn.execute('''
        SELECT p.product_id, p.title_raw, p.classification, p.media_format,
               p.publisher, p.product_release_date, p.classification_evidence
        FROM public.product_edition p
        ORDER BY p.product_id
    ''').fetchall()
    frame = []
    for product_id, title, classification, media_format, publisher, released, evidence in rows:
        asin = (product_id or '').strip()
        frame.append({
            'asin': asin,
            'title_raw': title or '',
            'classification': classification,
            'media_format': media_format or '',
            'publisher': publisher or '',
            'release_date': released.isoformat() if released else '',
            'evidence': evidence or {},
            'reviews': counts.get(asin, 0),
        })
    return frame


def assign_strata(frame):
    """按系统分类与 pending 评论量分位切分为六个抽样层。"""
    pending = [r['reviews'] for r in frame if r['classification'] == 'pending']
    pending.sort()
    n = len(pending)
    q60 = pending[int(n * 0.60)] if n else 0
    q90 = pending[int(n * 0.90)] if n else 0
    for row in frame:
        c = row['classification']
        if c == 'movie':
            row['stratum'] = 'confirmed_movie'
        elif c == 'series':
            row['stratum'] = 'confirmed_series'
        elif c in ('boxset', 'non_movie'):
            row['stratum'] = 'confirmed_other'
        else:
            if row['reviews'] >= q90:
                row['stratum'] = 'pending_high'
            elif row['reviews'] >= q60:
                row['stratum'] = 'pending_mid'
            else:
                row['stratum'] = 'pending_tail'
    thresholds = {'pending_q60_reviews': q60, 'pending_q90_reviews': q90}
    return thresholds


def draw_sample(frame, rng):
    groups = {name: [] for name in PLAN}
    for row in frame:
        groups[row['stratum']].append(row)
    sample = []
    for name, size in PLAN.items():
        pool = sorted(groups[name], key=lambda r: r['asin'])
        picked = rng.sample(pool, min(size, len(pool)))
        for row in picked:
            item = dict(row)
            item['stratum'] = name
            sample.append(item)
    sample.sort(key=lambda r: (r['stratum'], r['asin']))
    # 分层内排序后再整体打乱，避免同层样本连续出现向标注者泄漏所属分层。
    rng.shuffle(sample)
    for index, row in enumerate(sample, start=1):
        row['sample_id'] = f'S{index:04d}'
    return sample, {name: len(groups[name]) for name in PLAN}


def load_reviews(conn, asins):
    """每个 ASIN 取两条最有帮助的评论，供人工判断。"""
    if not asins:
        return {}
    rows = conn.execute('''
        SELECT asin::text, summary, left(review_text, 900), score::text
        FROM (
            SELECT rr.asin::text, rr.summary, rr.review_text, rr.score,
                   row_number() OVER (PARTITION BY rr.asin
                                      ORDER BY rr.helpful_votes DESC NULLS LAST,
                                               rr.score DESC NULLS LAST,
                                               rr.record_no) AS rn
            FROM public.raw_review rr
            WHERE rr.asin = ANY(%s::char(10)[]) AND rr.review_text IS NOT NULL
        ) ranked
        WHERE rn <= 2
        ORDER BY asin, rn
    ''', (asins,)).fetchall()
    out = {}
    for asin, summary, body, score in rows:
        out.setdefault(asin, []).append((summary or '', body or '', score or ''))
    return out


def candidate_titles(conn, asins):
    if not asins:
        return {}
    rows = conn.execute('''
        SELECT asin, candidate_titles, candidate_tconsts
        FROM v4_candidate.product_classification
        WHERE asin = ANY(%s::char(10)[])
    ''', (asins,)).fetchall()
    return {
        row[0]: (
            json.dumps(row[1], ensure_ascii=False) if row[1] else '',
            json.dumps(row[2], ensure_ascii=False) if row[2] else '',
        )
        for row in rows
    }


def write_csv(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)


def build():
    with connect(dsn('etl', allow_override=False), autocommit=True) as conn:
        frame = load_population(conn)
        thresholds = assign_strata(frame)
        rng = random.Random(SEED)
        sample, population = draw_sample(frame, rng)
        asins = [row['asin'] for row in sample]
        reviews = load_reviews(conn, asins)
        candidates = candidate_titles(conn, asins)
        snapshot = conn.execute('''
            SELECT count(*) FROM wh_bulk_release_v3.movie
        ''').fetchone()[0]

    key_rows, blind_rows = [], []
    for row in sample:
        titles, tconsts = candidates.get(row['asin'], ('', ''))
        pair = reviews.get(row['asin'], [])
        first = pair[0] if pair else ('', '', '')
        second = pair[1] if len(pair) > 1 else ('', '', '')
        evidence = row['evidence'] or {}
        key_rows.append([
            row['sample_id'], row['stratum'], row['asin'], row['classification'],
            row['reviews'], row['media_format'], row['title_raw'],
            titles, tconsts,
            json.dumps(evidence, ensure_ascii=False)[:2000],
        ])
        blind_rows.append([
            row['sample_id'], row['asin'], row['title_raw'], row['media_format'],
            row['publisher'], row['release_date'], row['reviews'], titles,
            first[0], first[1], first[2],
            second[0], second[1], second[2],
            '', '', '',
        ])

    write_csv(OUT_DIR / 'key.csv', [
        'sample_id', 'stratum', 'asin', 'system_label', 'raw_reviews',
        'media_format', 'title_raw', 'candidate_titles', 'candidate_tconsts', 'evidence',
    ], key_rows)
    write_csv(OUT_DIR / 'blind.csv', [
        'sample_id', 'asin', 'title_raw', 'media_format', 'publisher', 'release_date',
        'raw_reviews', 'candidate_titles',
        'review_1_summary', 'review_1_text', 'review_1_score',
        'review_2_summary', 'review_2_text', 'review_2_score',
        '标注A(单一电影/电视剧或剧集/电影合集/其他商品/证据不足)', '标注B(复核)', '把握程度(高/中/低)',
    ], blind_rows)

    design = {
        'run': RUN, 'seed': SEED, 'plan': PLAN, 'population': population,
        'sample_total': len(sample), 'thresholds': thresholds,
        'snapshot_movies': snapshot, 'frame_products': len(frame),
        'labels': list(LABELS),
        'weights': 'stratum population size; reviews weighted by sampled movie reviews / sampled reviews',
    }
    (OUT_DIR / 'design.json').write_text(json.dumps(design, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({
        'out': str(OUT_DIR), 'sample': len(sample), 'population': population,
        'thresholds': thresholds, 'snapshot_movies': snapshot,
    }, ensure_ascii=False))


def normalize(text):
    """标注值只接受精确匹配：中文标签或英文代码，避免"也许是电影"被当作电影。"""
    text = (text or '').strip()
    if not text:
        return ''
    if text in LABELS:
        return LABELS[text]
    lowered = text.lower()
    if lowered in DECISIVE or lowered == 'insufficient':
        return lowered
    return ''


def cohen_kappa(pairs):
    """两个标注者的 Cohen's kappa。"""
    if not pairs:
        return None
    labels = sorted({a for a, _ in pairs} | {b for _, b in pairs})
    index = {label: i for i, label in enumerate(labels)}
    n = len(pairs)
    matrix = [[0] * len(labels) for _ in labels]
    for a, b in pairs:
        matrix[index[a]][index[b]] += 1
    observed = sum(matrix[i][i] for i in range(len(labels))) / n
    row = [sum(matrix[i]) / n for i in range(len(labels))]
    col = [sum(matrix[i][j] for i in range(len(labels))) / n for j in range(len(labels))]
    expected = sum(row[i] * col[i] for i in range(len(labels)))
    if expected >= 1.0:
        return 0.0
    return (observed - expected) / (1.0 - expected)


def analyze(label_path):
    key = {}
    for row in csv.DictReader((OUT_DIR / 'key.csv').open(encoding='utf-8-sig')):
        key[row['sample_id']] = row
    design = json.loads((OUT_DIR / 'design.json').read_text(encoding='utf-8'))
    population = design['population']

    records, seen, problems = [], set(), []
    for row in csv.DictReader(Path(label_path).open(encoding='utf-8-sig')):
        # 表头可能带括号说明（如"标注A(单一电影/…)"），统一去掉括号后缀再读取。
        flat = {(name or '').split('(')[0].strip(): value for name, value in row.items()}
        sid = (flat.get('sample_id') or '').strip()
        if sid not in key:
            problems.append(f'未知样本编号 {sid or "(空)"}')
            continue
        if sid in seen:
            raise ValueError(f'样本编号重复：{sid}')
        seen.add(sid)
        raw_first = (flat.get('标注A') or flat.get('label') or '').strip()
        raw_second = (flat.get('标注B') or '').strip()
        if not raw_first:
            continue
        first = normalize(raw_first)
        if not first:
            raise ValueError(f'{sid} 的标注无法识别：{raw_first}')
        second = normalize(raw_second) if raw_second else ''
        item = key[sid]
        records.append({
            'sample_id': sid,
            'stratum': item['stratum'],
            'system': item['system_label'],
            'reviews': int(item['raw_reviews']),
            'label': first,
            'second': second,
        })
    if problems:
        raise ValueError('标注文件与抽样框不匹配：' + '；'.join(problems[:5]))
    if not records:
        raise ValueError('未读取到任何有效标注：请确认标注列已填写，且表头未被改动')

    rng = random.Random(SEED)
    report = {'run': RUN, 'labeled': len(records), 'strata': {}, 'pending': {}}

    for name in PLAN:
        group = [r for r in records if r['stratum'] == name]
        decisive = [r for r in group if r['label'] in DECISIVE]
        movie = [r for r in decisive if r['label'] == 'movie']
        movie_reviews = sum(r['reviews'] for r in movie)
        decisive_reviews = sum(r['reviews'] for r in decisive)
        entry = {
            'sampled': len(group),
            'insufficient': sum(1 for r in group if r['label'] == 'insufficient'),
            'decisive': len(decisive),
            'movie': len(movie),
            'movie_rate': (len(movie) / len(decisive)) if decisive else None,
            'movie_share_lower': (len(movie) / len(group)) if group else None,
            'movie_share_upper': ((len(movie) + sum(1 for r in group if r['label'] == 'insufficient')) / len(group)) if group else None,
            'movie_review_rate': (movie_reviews / decisive_reviews) if decisive_reviews else None,
        }
        if not decisive:
            entry['not_estimable'] = True
        if decisive:
            low, high = clopper_pearson(len(movie), len(decisive))
            entry['movie_rate_ci95'] = [round(low, 4), round(high, 4)]
        if name == 'confirmed_movie':
            entry['precision_movie'] = entry['movie_rate']
        if name == 'confirmed_series':
            correct = [r for r in decisive if r['label'] == 'series']
            entry['precision_series'] = (len(correct) / len(decisive)) if decisive else None
        report['strata'][name] = entry

    pending = [n for n in PLAN if n.startswith('pending')]
    weights = {name: population[name] for name in pending}

    def point_estimate(draw):
        total = dict(products=0.0, products_low=0.0, products_high=0.0,
                     reviews=0.0, reviews_low=0.0, reviews_high=0.0, all_reviews=0.0, estimable=0)
        for name in pending:
            group = [r for r in draw if r['stratum'] == name]
            decisive = [r for r in group if r['label'] in DECISIVE]
            if not group or not decisive:
                continue
            total['estimable'] += 1
            size = len(group)
            hits = sum(1 for r in decisive if r['label'] == 'movie')
            unsure = sum(1 for r in group if r['label'] == 'insufficient')
            share = hits / len(decisive)
            low = hits / size
            high = (hits + unsure) / size
            mean_reviews = sum(r['reviews'] for r in decisive) / len(decisive)
            movie_mean = sum(r['reviews'] for r in decisive if r['label'] == 'movie') / len(decisive)
            total['products'] += weights[name] * share
            total['products_low'] += weights[name] * low
            total['products_high'] += weights[name] * high
            total['reviews'] += weights[name] * movie_mean
            total['reviews_low'] += weights[name] * low * mean_reviews
            total['reviews_high'] += weights[name] * high * mean_reviews
            total['all_reviews'] += weights[name] * mean_reviews
        return total

    point = point_estimate(records)
    boots = []
    for _ in range(1000):
        resample = []
        for name in PLAN:
            group = [r for r in records if r['stratum'] == name]
            if not group:
                continue
            resample.extend(rng.choices(group, k=len(group)))
        boots.append(point_estimate(resample))

    def interval(key):
        values = sorted(b[key] for b in boots)
        return [round(values[int(len(values) * 0.025)], 1), round(values[int(len(values) * 0.975)], 1)]

    control = {
        'pending_raw_reviews_known': PENDING_RAW_REVIEWS,
        'pending_valid_reviews_known': PENDING_VALID_REVIEWS,
        'pending_reviews_estimated': round(point['all_reviews'], 1),
        'estimate_to_known_ratio': (round(point['all_reviews'] / PENDING_RAW_REVIEWS, 4)
                                    if PENDING_RAW_REVIEWS else None),
    }
    estimable = point['estimable'] == len(pending)
    report['pending'] = {
        'stratum_population': weights,
        'estimable_strata': point['estimable'],
        'all_strata_estimable': estimable,
        'note': None if estimable else '部分待确认层没有可判定样本，总体估计仅覆盖可估计层，不能当作全量结论',
        'estimated_movie_products': round(point['products'], 1),
        'estimated_movie_products_bounds': [round(point['products_low'], 1), round(point['products_high'], 1)],
        'estimated_movie_products_ci95': interval('products'),
        'estimated_movie_reviews': round(point['reviews'], 1),
        'estimated_movie_reviews_bounds': [round(point['reviews_low'], 1), round(point['reviews_high'], 1)],
        'estimated_movie_reviews_ci95': interval('reviews'),
        'pending_total_reviews': round(point['all_reviews'], 1),
        'control_totals': control,
        'movie_review_share': round(point['reviews'] / point['all_reviews'], 4) if point['all_reviews'] else None,
    }

    pairs = [(r['label'], r['second']) for r in records if r['second'] and r['second'] != 'unknown']
    report['agreement'] = {
        'double_labeled': len(pairs),
        'cohen_kappa': (round(cohen_kappa(pairs), 4) if pairs else None),
    }
    report['overall'] = {
        'labeled': len(records),
        'unknown_labels': sum(1 for r in records if r['label'] == 'unknown'),
        'insufficient': sum(1 for r in records if r['label'] == 'insufficient'),
    }

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    target = OUT_DIR / 'audit.json'
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


def selfcheck():
    """不依赖人工标注的规则一致性自检。"""
    patterns = {
        'tv_series_markers': r'\y(seasons?|episodes?)[[:space:]]*[0-9]*\y|\ycomplete[[:space:]]+series\y',
        'volume_markers': r'\yvol\.?[[:space:]]*[0-9]+',
        'multifilm_markers': r'\y(trilogy|quadrilogy|double[[:space:]]+feature|anthology|collection|box[[:space:]]?set)\y',
    }
    report = {'run': RUN, 'type': 'rule-consistency-selfcheck',
              'note': '规则一致性自检，不是人工准确率；仅用于发现明显误分类与规则失效'}
    with connect(dsn('etl', allow_override=False), autocommit=True) as conn:
        for name, cond in [('confirmed_movie', "classification='movie'"),
                           ('confirmed_series', "classification='series'"),
                           ('confirmed_boxset', "classification='boxset'"),
                           ('pending', "classification='pending'")]:
            total = conn.execute(
                f'SELECT count(*) FROM public.product_edition WHERE {cond}').fetchone()[0]
            checks = {}
            for label, pattern in patterns.items():
                hits = conn.execute(
                    f'SELECT count(*) FROM public.product_edition WHERE {cond} AND title_raw ~* %s',
                    (pattern,)).fetchone()[0]
                examples = [row[0] for row in conn.execute(
                    f'SELECT title_raw FROM public.product_edition WHERE {cond} AND title_raw ~* %s '
                    'ORDER BY length(title_raw) DESC LIMIT 4', (pattern,)).fetchall()]
                checks[label] = {
                    'count': hits,
                    'rate': round(hits / total, 4) if total else None,
                    'examples': examples,
                }
            report[name] = {'population': total, 'checks': checks}

        basis = conn.execute('''
            SELECT coalesce(classification_evidence->>'basis', '(none)'), count(*)
            FROM public.product_edition WHERE classification='movie'
            GROUP BY 1 ORDER BY 2 DESC
        ''').fetchall()
        report['movie_evidence'] = {
            'basis': {row[0]: int(row[1]) for row in basis},
            'with_tconst': conn.execute('''
                SELECT count(*) FROM public.product_edition
                WHERE classification='movie' AND classification_evidence ? 'tconst'
            ''').fetchone()[0],
        }
        report['pending_catalog_gap'] = {
            'pending_total': conn.execute(
                "SELECT count(*) FROM public.product_edition WHERE classification='pending'").fetchone()[0],
            'without_candidate_titles': conn.execute('''
                SELECT count(*) FROM public.product_edition p
                LEFT JOIN v4_candidate.product_classification v ON v.asin = p.product_id
                WHERE p.classification='pending' AND (v.candidate_titles IS NULL OR v.candidate_titles='[]')
            ''').fetchone()[0],
        }

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    target = OUT_DIR / 'selfcheck.json'
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description='分类分层抽样与质量评估')
    parser.add_argument('--build', action='store_true', help='生成抽样框与盲标工作簿')
    parser.add_argument('--analyze', metavar='LABELED_CSV', help='使用标注结果计算指标')
    parser.add_argument('--selfcheck', action='store_true', help='运行规则一致性自检')
    args = parser.parse_args()
    if args.build:
        build()
    elif args.analyze:
        analyze(args.analyze)
    elif args.selfcheck:
        selfcheck()
    else:
        parser.print_help()


if __name__ == '__main__':
    main()