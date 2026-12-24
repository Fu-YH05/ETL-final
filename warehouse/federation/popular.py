from .coordinator import Step
from .data import movies, cast, reviews


def ranking(size, text='STRING'):
    third = size == 3
    join = 'JOIN actors c ON c.movie_id=a.movie_id AND b.person_id<c.person_id' if third else ''
    person = 'c.person_id' if third else f'CAST(NULL AS {text})'
    name = 'c.person_name' if third else f'CAST(NULL AS {text})'
    group = ', c.person_id, c.person_name' if third else ''
    return f"""
        SELECT a.person_id AS person_a, a.person_name AS name_a,
               b.person_id AS person_b, b.person_name AS name_b,
               {person} AS person_c, {name} AS name_c, count(*) AS movie_count,
               CAST(coalesce(sum(s.review_count),0) AS BIGINT) AS review_count,
               CAST(coalesce(sum(s.score_sum),0) AS BIGINT) AS score_sum,
               CAST(coalesce(sum(s.scored_count),0) AS BIGINT) AS scored_count
        FROM actors a JOIN actors b ON a.movie_id=b.movie_id AND a.person_id<b.person_id
        {join}
        LEFT JOIN stats s ON a.movie_id=s.movie_id
        GROUP BY a.person_id,a.person_name,b.person_id,b.person_name{group}
        ORDER BY review_count DESC, movie_count DESC, person_a, person_b, person_c LIMIT :limit
    """


def averages(rows):
    for row in rows:
        score, n = row.pop('score_sum'), row.pop('scored_count')
        row['avg_score_hundredths'] = (20*score+n)//(2*n) if n else None
    return rows


def rank(spark, p, actors, stats):
    if not actors:
        return []
    # Keep the combinatorial expansion distributed. Only the final Top K is collected.
    views = {'actors': (actors, 'movie_id STRING, person_id STRING, person_name STRING'),
             'stats': (stats, 'movie_id STRING, review_count LONG, score_sum LONG, scored_count LONG')}
    try:
        for name, (rows, schema) in views.items():
            spark.session.createDataFrame(rows, schema).createOrReplaceTempView(name)
        return averages(spark.fetch(ranking(p['size']), {'limit': p['limit']}))
    finally:
        for name in views:
            spark.session.catalog.dropTempView(name)


PLAN = (
    Step('筛选电影', 'postgres', movies),
    Step('提取去重演员关系', 'neo4j', cast, ('筛选电影',)),
    Step('聚合电影评论', 'spark', reviews, ('筛选电影',)),
    Step('组合与排名', 'spark', rank, ('提取去重演员关系', '聚合电影评论')),
)
