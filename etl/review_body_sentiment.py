"""Score valid primary SNAP review bodies for confirmed movie editions with VADER."""
import argparse
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, as_completed, wait
from pathlib import Path

import psycopg

from .local_db import dsn
from .parse_reviews import write_json


MODEL = 'vaderSentiment-3.3.2'
ELIGIBLE = '''SELECT r.source_file_id, r.record_no, r.review_text
    FROM raw_review r JOIN review_mapping rm USING(source_file_id,record_no)
    JOIN product_edition p ON p.product_id=r.asin
    WHERE p.classification='movie' AND rm.is_primary AND cardinality(r.validation_errors)=0
      AND nullif(btrim(r.review_text),'') IS NOT NULL
      AND EXISTS (SELECT 1 FROM product_movie pm JOIN movie m USING(movie_id)
                  WHERE pm.product_id=p.product_id AND pm.relation_type='edition_of' AND m.status='active')'''


def label(score):
    if score >= 0.05:
        return 'positive'
    if score <= -0.05:
        return 'negative'
    return 'neutral'


_ANALYZER = None


def _init_worker():
    global _ANALYZER
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

    _ANALYZER = SentimentIntensityAnalyzer()


def _score_batch(records):
    return [(file_id, record_no, round(10000 * _ANALYZER.polarity_scores(body)['compound']))
            for file_id, record_no, body in records]


def score(database, output, workers=1):
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

    analyzer = SentimentIntensityAnalyzer()
    counts = Counter()
    with psycopg.connect(dsn(database)) as reader, psycopg.connect(dsn(database)) as writer:
        writer.execute('''CREATE TABLE IF NOT EXISTS review_body_sentiment (
            source_file_id smallint NOT NULL, record_no integer NOT NULL, model text NOT NULL,
            compound integer NOT NULL CHECK(compound BETWEEN -10000 AND 10000),
            label text NOT NULL CHECK (label IN ('positive','neutral','negative')),
            PRIMARY KEY(source_file_id,record_no), FOREIGN KEY(source_file_id,record_no) REFERENCES raw_review
        )''')
        writer.commit()
        with reader.cursor(name='body_sentiment_input') as cursor:
            cursor.execute(f'''SELECT eligible.* FROM ({ELIGIBLE}) eligible
                LEFT JOIN review_body_sentiment s USING(source_file_id,record_no)
                WHERE s.model IS DISTINCT FROM %s''', (MODEL,))

            def batches():
                while batch := cursor.fetchmany(1000):
                    yield batch

            def write(scored):
                records = []
                for file_id, record_no, compound in scored:
                    sentiment = label(compound / 10000)
                    counts[sentiment] += 1
                    records.append((file_id, record_no, MODEL, compound, sentiment))
                with writer.cursor() as upsert:
                    upsert.executemany('''INSERT INTO review_body_sentiment(source_file_id,record_no,model,compound,label)
                        VALUES (%s,%s,%s,%s,%s) ON CONFLICT(source_file_id,record_no) DO UPDATE SET
                        model=excluded.model,compound=excluded.compound,label=excluded.label''', records)
                writer.commit()
                processed = sum(counts.values())
                if processed % 10000 < len(records):
                    print(f'Scored {processed} review bodies', flush=True)

            if workers > 1:
                with ProcessPoolExecutor(max_workers=workers, initializer=_init_worker) as pool:
                    pending = set()
                    for batch in batches():
                        if len(pending) >= workers * 2:
                            done, pending = wait(pending, return_when=FIRST_COMPLETED)
                            for future in done:
                                write(future.result())
                        pending.add(pool.submit(_score_batch, batch))
                    for future in as_completed(pending):
                        write(future.result())
            else:
                for batch in batches():
                    write([(file_id, record_no, round(10000 * analyzer.polarity_scores(body)['compound']))
                           for file_id, record_no, body in batch])
        total = dict(writer.execute(f'''SELECT coalesce(s.label,'unscored'),count(*) FROM ({ELIGIBLE}) eligible
            LEFT JOIN review_body_sentiment s ON s.source_file_id=eligible.source_file_id AND s.record_no=eligible.record_no
              AND s.model=%s GROUP BY 1''', (MODEL,)).fetchall())
    output.parent.mkdir(parents=True, exist_ok=True)
    write_json(output, dict(model=MODEL, workers=workers, new_scores=dict(counts), eligible_labels=total,
                            positive_threshold=0.05, negative_threshold=-0.05, text_field='review_text'))
    print(total, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    parser.add_argument('--workers', type=int, default=1, choices=range(1, 17), metavar='1..16')
    parser.add_argument('--output', type=Path, default=Path('data/reports/review-body-sentiment.json'))
    args = parser.parse_args()
    score(args.database, args.output, args.workers)
