from collections import defaultdict

from .coordinator import Step
from .data import FILTER, batches, group, ids, index, metrics, reviews


def collaborators(graph, p):
    rows = graph.fetch("""
        MATCH (d:Person {snapshot:$snapshot, person_name:$director})-[:CREDIT {role:'director'}]->(m:Movie)
              <-[r:CREDIT]-(a:Person)
        WHERE d<>a AND r.role IN ['cast','starring']
        RETURN DISTINCT d.person_id AS director, a.person_id AS person_id,
                        a.person_name AS person_name, m.movie_id AS movie_id
    """, p)
    if len({r['director'] for r in rows}) > 1:
        raise ValueError('导演姓名不唯一')
    return rows


def years(pg, p, credits):
    rows = []
    for batch in batches(ids(credits)):
        rows.extend(pg.fetch(f"""
            SELECT m.movie_id, m.release_year FROM movie m
            WHERE m.movie_id=ANY(%(ids)s::text[]) AND m.release_year IS NOT NULL AND {FILTER}
        """, dict(p, ids=batch)))
    return rows


def trend(_, p, credits, films, stats):
    dates = index(films)
    lookup = index(stats)
    names = {r['person_id']: r['person_name'] for r in credits}
    grouped = group(credits, 'person_id', 'movie_id')
    counts = {k: len(keys & dates.keys()) for k, keys in grouped.items()}
    rows = []
    for person in sorted(counts, key=lambda k: (-counts[k], k))[:p['limit']]:
        by_year = defaultdict(list)
        for key in grouped[person] & dates.keys():
            by_year[dates[key]['release_year']].append(key)
        for year in sorted(by_year):
            rows.append(dict(person_id=person, person_name=names[person], collaborations=counts[person],
                             release_year=year, **metrics(by_year[year], lookup)))
    return rows


PLAN = (
    Step('查找导演合作演员', 'neo4j', collaborators),
    Step('筛选上映年份', 'postgres', years, ('查找导演合作演员',)),
    Step('聚合电影评论', 'spark', reviews, ('筛选上映年份',)),
    Step('按合作演员及年份汇总', 'python', trend, ('查找导演合作演员', '筛选上映年份', '聚合电影评论')),
)
