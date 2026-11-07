r"""Score the human-annotated independent evaluation sets against system decisions.

Reads data/evaluation/movie_pairs_v1.csv and person_pairs_v1.csv (built by
etl.build_evaluation_sets, blinded from development snapshots), joins the CURRENT
system decision for each pair from the live database, and reports Precision /
Recall / F1 / confusion matrix / uncertain rate / human-review rate.

Label vocabulary for gold_label: match | not_match | uncertain.

    python -m tests.evaluate_annotations [--database etl]

With empty or partial labels the script still runs and reports how many rows are
pending, so it doubles as the annotation progress tracker.
"""
import argparse
import csv
import sys
from collections import Counter
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from etl.local_db import dsn

ROOT = Path(__file__).resolve().parents[1]
MOVIE_SHEET = ROOT / 'data/evaluation/movie_pairs_v1.csv'
PERSON_SHEET = ROOT / 'data/evaluation/person_pairs_v1.csv'
LABELS = {'match', 'not_match', 'uncertain'}


def movie_decision(conn, asin, candidate_tconst):
    """System prediction for a movie pair: does the product's current work link
    point at the candidate's canonical movie entity?"""
    target = uuid5(NAMESPACE_URL, f'imdb:{candidate_tconst}')
    row = conn.execute('''SELECT pm.movie_id FROM product_movie pm
        WHERE pm.product_id=%s ORDER BY pm.confidence DESC LIMIT 1''', (asin,)).fetchone()
    return 'match' if row and row[0] == target else 'not_match'


def person_decision(conn, asin, raw_name, role, candidate_nconst):
    """System prediction for a person PAIR: is there a v2 merge decision for this
    ASIN + raw_name + role merging the raw entity into the candidate's IMDb person?
    (Pair-level matching — never borrow another person's outcome from the same ASIN.)"""
    target = uuid5(NAMESPACE_URL, f'imdb:{candidate_nconst}')
    row = conn.execute('''SELECT 1 FROM merge_decision md
        WHERE md.rule_version='person-merge-v2' AND md.decision='merge'
          AND md.evidence->>'asin'=%s AND md.evidence->>'raw_name'=%s
          AND md.evidence->>'role'=%s AND md.entity_b=%s LIMIT 1''',
        (asin, raw_name, role, target)).fetchone()
    return 'match' if row else 'not_match'


def human_review_flag(conn, row, table):
    """Did the system flag THIS candidate pair for human review?

    Movies: the review queue is per product (ASIN-level needs_review), and one
    product can carry several candidate pairs, so a flagged ASIN marks all of its
    candidate rows — the candidate-level rate and the work-item-level rate
    (distinct ASINs) are reported separately by score().  Persons are matched on
    asin + raw_name + role + candidate nconst so that one flagged person on a
    multi-person product does not inflate the review rate of the others."""
    if table == 'movie':
        return bool(conn.execute('''SELECT 1 FROM merge_decision md
            WHERE md.rule_version='movie-merge-v2' AND md.decision='needs_review'
              AND md.evidence->>'asin'=%s LIMIT 1''', (row['asin'],)).fetchone())
    return bool(conn.execute('''SELECT 1 FROM merge_decision md
        WHERE md.rule_version='person-merge-v2' AND md.decision='needs_review'
          AND md.evidence->>'asin'=%s AND md.evidence->>'raw_name'=%s
          AND md.evidence->>'role'=%s AND md.evidence->>'nconst'=%s LIMIT 1''',
        (row['asin'], row['amazon_raw_name'], row['role'],
         row['candidate_nconst'])).fetchone())


def score(rows, table):
    """Metrics over rows that carry a valid gold label.

    P/R/F1 are candidate-pair-level (correct per the evaluation design).  The
    human-review rate is reported twice: candidate-level (rows) and work-item-level
    (movies: distinct ASIN; persons: distinct (asin, role, raw_name)) so that
    multi-candidate products are not double-weighted."""
    tp = fp = fn = tn = 0
    uncertain = 0
    pending = 0
    reviewed = 0
    # Nested dict (JSON-safe string keys): confusion[gold][system] = count.
    confusion = {'match': {'match': 0, 'not_match': 0},
                 'not_match': {'match': 0, 'not_match': 0}}
    for row in rows:
        # The review queue is a property of the system, not of the gold label:
        # count flagged candidate rows regardless of annotation outcome so the
        # candidate-level rate uses the same population as the work-item rate.
        if row['_reviewed']:
            reviewed += 1
        label = (row.get('gold_label') or '').strip().lower()
        system = row['_system']
        if label not in LABELS:
            pending += 1
            continue
        if label == 'uncertain':
            uncertain += 1
            continue
        confusion[label][system] += 1
        if system == 'match' and label == 'match':
            tp += 1
        elif system == 'match' and label == 'not_match':
            fp += 1
        elif system == 'not_match' and label == 'match':
            fn += 1
        else:
            tn += 1
    labeled = tp + fp + fn + tn
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    if table == 'movie':
        item_key = lambda row: (row['asin'],)
    else:
        item_key = lambda row: (row['asin'], row['role'], row['amazon_raw_name'])
    items = {item_key(row) for row in rows}
    flagged_items = {item_key(row) for row in rows if row['_reviewed']}
    return dict(labeled=labeled, pending=pending, uncertain=uncertain,
                uncertain_rate=uncertain / (labeled + uncertain) if labeled + uncertain else None,
                tp=tp, fp=fp, fn=fn, tn=tn, confusion=confusion,
                precision=round(precision, 4), recall=round(recall, 4), f1=round(f1, 4),
                human_reviewed=reviewed,
                human_review_rate=reviewed / len(rows) if rows else None,
                work_items=len(items), work_items_flagged=len(flagged_items),
                work_item_human_review_rate=len(flagged_items) / len(items) if items else None)


def main():
    import psycopg
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    args = parser.parse_args()
    with psycopg.connect(dsn(args.database), autocommit=True) as conn:
        results = {}
        for sheet, table in ((MOVIE_SHEET, 'movie'), (PERSON_SHEET, 'person')):
            rows = []
            with sheet.open(encoding='utf-8-sig') as stream:
                for row in csv.DictReader(stream):
                    asin = row['asin']
                    if table == 'movie':
                        system = movie_decision(conn, asin, row['candidate_tconst'])
                    else:
                        system = person_decision(conn, asin, row['amazon_raw_name'],
                                                 row['role'], row['candidate_nconst'])
                    row['_system'] = system
                    row['_reviewed'] = human_review_flag(conn, row, table)
                    rows.append(row)
            results[table] = score(rows, table)
    import json
    print(json.dumps({name: {k: (round(v, 4) if isinstance(v, float) else v)
                             for k, v in metrics.items()}
                      for name, metrics in results.items()}, ensure_ascii=False, indent=2,
                     default=lambda obj: sorted(obj.items())))
    pending = sum(m['pending'] for m in results.values())
    if pending:
        print(f'NOTE: {pending} rows still lack gold_label; fill match/not_match/uncertain, then rerun.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
