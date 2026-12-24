from collections import defaultdict


FILTER = """
    (%(start)s::int IS NULL OR m.release_year >= %(start)s)
    AND (%(end)s::int IS NULL OR m.release_year <= %(end)s)
    AND (%(genre)s = '' OR EXISTS (
        SELECT 1 FROM genre g WHERE g.movie_id=m.movie_id AND g.genre=%(genre)s))
"""


def movies(pg, p):
    return pg.fetch(f'SELECT m.movie_id FROM movie m WHERE {FILTER}', p)


def ids(rows):
    return sorted({r['movie_id'] for r in rows})


def batches(values, size=1000):
    for offset in range(0, len(values), size):
        yield values[offset:offset+size]


def cast(graph, p, films):
    rows = []
    for batch in batches(ids(films)):
        rows.extend(graph.fetch("""
            UNWIND $ids AS id
            MATCH (m:Movie {snapshot:$snapshot, movie_id:id})<-[r:CREDIT]-(a:Person)
            WHERE r.role IN ['cast','starring']
            RETURN DISTINCT id AS movie_id, a.person_id AS person_id, a.person_name AS person_name
        """, {'ids': batch}))
    return rows


def reviews(spark, p, films):
    keys = ids(films)
    if not keys:
        return []
    # This view belongs to the query's isolated Spark session.
    frame = spark.session.createDataFrame([(k,) for k in keys], 'movie_id STRING')
    if len(keys) <= 10000:
        frame = frame.hint('broadcast')
    frame.createOrReplaceTempView('candidate_movies')
    try:
        return spark.fetch("""
            SELECT r.movie_id, count(*) AS review_count, count(r.score_tenths) AS scored_count,
                   coalesce(sum(r.score_tenths), 0) AS score_sum,
                   sum(CASE WHEN r.score_tenths >= 40 THEN 1 ELSE 0 END) AS positive_count
            FROM review r LEFT SEMI JOIN candidate_movies c ON r.movie_id=c.movie_id
            GROUP BY r.movie_id
        """, {})
    finally:
        spark.session.catalog.dropTempView('candidate_movies')


def group(rows, key, value):
    result = defaultdict(set)
    for row in rows:
        result[row[key]].add(row[value])
    return result


def index(stats):
    return {r['movie_id']: r for r in stats}


def metrics(keys, stats):
    total = scored = score = positive = 0
    for key in keys:
        if row := stats.get(key):
            total += row['review_count']
            scored += row['scored_count']
            score += row['score_sum']
            positive += row['positive_count']
    return dict(movie_count=len(keys), review_count=total,
                avg_score_hundredths=(score*20+scored)//(2*scored) if scored else None,
                positive_pct=round(100*positive/scored, 2) if scored else None)
