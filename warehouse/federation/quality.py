from .coordinator import Step
from .data import FILTER, batches, cast, ids


def qualified(spark, p):
    return spark.fetch("""
        SELECT movie_id FROM review GROUP BY movie_id
        HAVING count(*) > :threshold AND sum(score_tenths) > :minimum * count(score_tenths)
    """, p)


def select(pg, p, candidates):
    rows = []
    for batch in batches(ids(candidates)):
        rows.extend(pg.fetch(f"""
            SELECT movie_id FROM movie m WHERE movie_id=ANY(%(ids)s::text[]) AND {FILTER}
        """, dict(p, ids=batch)))
    return rows


def network(spark, p, films, credits):
    if not credits:
        return []
    spark.session.createDataFrame(credits, 'movie_id STRING, person_id STRING, person_name STRING'
                                  ).createOrReplaceTempView('quality_cast')
    try:
        return spark.fetch("""
            WITH actors AS (
                SELECT *, count(*) OVER (PARTITION BY person_id) AS films
                FROM quality_cast
            )
            SELECT a.person_id AS person_a, a.person_name AS name_a, max(a.films) AS films_a,
                   b.person_id AS person_b, b.person_name AS name_b, max(b.films) AS films_b,
                   count(*) AS movie_count, :qualified AS qualified
            FROM actors a JOIN actors b ON a.movie_id=b.movie_id AND a.person_id<b.person_id
            GROUP BY a.person_id, a.person_name, b.person_id, b.person_name
            ORDER BY movie_count DESC, person_a, person_b LIMIT :limit
        """, {'qualified': len(films), 'limit': p['limit']})
    finally:
        spark.session.catalog.dropTempView('quality_cast')


PLAN = (
    Step('筛选高口碑电影', 'spark', qualified),
    Step('限定年份与类型', 'postgres', select, ('筛选高口碑电影',)),
    Step('提取去重演员关系', 'neo4j', cast, ('限定年份与类型',)),
    Step('合作网络排名', 'spark', network, ('限定年份与类型', '提取去重演员关系')),
)
