"""Measure scoring-boundary and assumption impacts without changing data."""
from contextlib import closing
import json
from pathlib import Path
from psycopg.rows import dict_row
from warehouse.backends import Postgres

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'docs/evidence/federation/scoring-boundary-20261224.json'

def main():
    with closing(Postgres('etl', 'bulk_release_v3')) as pg:
        def q(sql):
            with pg.conn.cursor(row_factory=dict_row) as cur:
                cur.execute(sql)
                return cur.fetchall()
        totals = q('SELECT count(*) AS n, count(score_tenths) AS scored, count(*)-count(score_tenths) AS null_scores FROM review')[0]
        zero = q('SELECT count(*) AS n FROM movie m LEFT JOIN movie_stats s USING(movie_id) WHERE s.movie_id IS NULL')[0]['n']
        quality = q('''SELECT
            count(*) FILTER (WHERE review_count > 1000 AND score_sum > 40*scored_count) AS gt_reviews_gt_avg,
            count(*) FILTER (WHERE review_count >= 1000 AND score_sum > 40*scored_count) AS ge_reviews_gt_avg,
            count(*) FILTER (WHERE review_count > 1000 AND score_sum >= 40*scored_count) AS gt_reviews_ge_avg,
            count(*) FILTER (WHERE review_count >= 1000 AND score_sum >= 40*scored_count) AS ge_reviews_ge_avg,
            count(*) FILTER (WHERE review_count = 1000) AS exactly_1000_reviews,
            count(*) FILTER (WHERE scored_count > 0 AND score_sum = 40*scored_count) AS exactly_40_avg
            FROM movie_stats''')[0]
        quality_examples = q('''SELECT movie_id, title, review_count, round(score_sum::numeric/scored_count,2) AS avg_score
            FROM movie_stats JOIN movie USING(movie_id)
            WHERE review_count=1000 OR (scored_count>0 AND score_sum=40*scored_count)
            ORDER BY review_count DESC, movie_id LIMIT 5''')
        ratings = {}
        for threshold in (30, 40):
            row = q(f'''SELECT
                count(*) FILTER (WHERE scored_count>0 AND score_sum > {threshold}*scored_count) AS strict,
                count(*) FILTER (WHERE scored_count>0 AND score_sum >= {threshold}*scored_count) AS inclusive,
                count(*) FILTER (WHERE scored_count>0 AND score_sum = {threshold}*scored_count) AS exact
                FROM movie_stats''')[0]
            ratings[str(threshold)] = row
        mismatches = q('''SELECT count(*) AS n FROM movie_stats s FULL JOIN (
            SELECT movie_id,count(*) review_count,count(score_tenths) scored_count,
                   coalesce(sum(score_tenths),0) score_sum,
                   sum(CASE WHEN score_tenths>=40 THEN 1 ELSE 0 END) positive_count
            FROM review GROUP BY movie_id) r USING(movie_id)
            WHERE s.review_count IS DISTINCT FROM r.review_count OR s.scored_count IS DISTINCT FROM r.scored_count
               OR s.score_sum IS DISTINCT FROM r.score_sum OR s.positive_count IS DISTINCT FROM r.positive_count''')[0]['n']
        null_year = q('SELECT count(*) AS n FROM movie WHERE release_year IS NULL')[0]['n']
        roles = q('SELECT role,count(*) AS n,count(DISTINCT person_id) AS people FROM credit GROUP BY role ORDER BY role')
        names = q('''SELECT count(*) AS n FROM (SELECT movie_id,person_id FROM credit WHERE role IN ('cast','starring')
            GROUP BY movie_id,person_id HAVING count(DISTINCT person_name)>1) x''')[0]['n']
    report = dict(snapshot='bulk_release_v3', token=pg.metadata['token'], review_totals=totals,
                  movies_without_review_stats=zero, quality_network_default=quality,
                  quality_boundary_examples=quality_examples, ratings_thresholds=ratings,
                  movie_stats_mismatches=mismatches, movies_without_release_year=null_year,
                  credit_roles=roles, conflicting_actor_names_in_one_movie=names)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str)+'\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, default=str))

if __name__ == '__main__':
    main()