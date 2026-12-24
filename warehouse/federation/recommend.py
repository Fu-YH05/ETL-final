from math import log1p

from .coordinator import Step
from .data import batches, group, ids, index, metrics, reviews


def target(pg, p):
    rows = pg.fetch("""
        SELECT movie_id FROM movie WHERE movie_id=%(seed)s
        OR lower(title)=lower(%(seed)s) LIMIT 2
    """, p)
    if len(rows) != 1:
        raise ValueError('请使用唯一的完整片名或电影 ID')
    return rows


def related(graph, p, seed):
    return graph.fetch("""
        MATCH (s:Movie {snapshot:$snapshot, movie_id:$id})<-[r:CREDIT]-(a:Person)
        WHERE r.role IN ['cast','starring','director']
        WITH s, collect(DISTINCT CASE WHEN r.role='director' THEN a END) AS directors,
             collect(DISTINCT CASE WHEN r.role<>'director' THEN a END) AS actors
        UNWIND directors+actors AS person
        MATCH (person)-[c:CREDIT]->(m:Movie)
        WHERE s<>m AND ((person IN directors AND c.role='director') OR
                        (person IN actors AND c.role IN ['cast','starring']))
        WITH DISTINCT m, actors, directors
        MATCH (m)<-[b:CREDIT]-(x:Person)
        WITH m, actors, directors,
             collect(DISTINCT CASE WHEN b.role IN ['cast','starring'] THEN x END) AS castList,
             collect(DISTINCT CASE WHEN b.role='director' THEN x END) AS dirs
        RETURN m.movie_id AS movie_id, size([x IN castList WHERE x IN actors]) AS shared,
               size(actors)+size(castList) AS total, any(x IN dirs WHERE x IN directors) AS directed
    """, {'id': seed[0]['movie_id']})


def attributes(pg, p, seed, candidates):
    rows = []
    for batch in batches(ids(seed+candidates)):
        rows.extend(pg.fetch("""
            SELECT movie_id, title, release_year, genre FROM movie LEFT JOIN genre USING(movie_id)
            WHERE movie_id=ANY(%(ids)s::text[])
        """, {'ids': batch}))
    return rows


def rank(_, p, seed, candidates, films, stats):
    genres = group(films, 'movie_id', 'genre')
    for values in genres.values():
        values.discard(None)
    source = genres[seed[0]['movie_id']]
    info = index(films)
    lookup = index(stats)
    peak = log1p(max((r['review_count'] for r in stats), default=0)) or 1
    rows = []
    for candidate in candidates:
        key = candidate['movie_id']
        details = metrics([key], lookup)
        common = candidate['shared']
        actor = common / max(1, candidate['total']-common)
        genre = len(source & genres[key]) / max(1, len(source | genres[key]))
        rating = (details['avg_score_hundredths'] or 0) / 500
        popularity = log1p(details['review_count']) / peak
        score = .35*actor + .20*candidate['directed'] + .15*genre + .20*rating + .10*popularity
        rows.append(dict(movie_id=key, title=info[key]['title'], release_year=info[key]['release_year'],
                         shared=common, same_director=candidate['directed'], similarity=round(genre, 4),
                         review_count=details['review_count'], avg_score_hundredths=details['avg_score_hundredths'],
                         recommendation=round(score, 6)))
    return sorted(rows, key=lambda r: (-r['recommendation'], r['movie_id']))[:p['limit']]


PLAN = (
    Step('定位电影', 'postgres', target),
    Step('查找共同演职员', 'neo4j', related, ('定位电影',)),
    Step('获取影片及类型', 'postgres', attributes, ('定位电影', '查找共同演职员')),
    Step('聚合电影评论', 'spark', reviews, ('查找共同演职员',)),
    Step('综合推荐', 'python', rank, ('定位电影', '查找共同演职员', '获取影片及类型', '聚合电影评论')),
)
