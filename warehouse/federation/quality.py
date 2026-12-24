from collections import Counter
from itertools import combinations

from .coordinator import Step
from .data import FILTER, batches, cast, group, ids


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


def network(_, p, films, credits):
    names = {r['person_id']: r['person_name'] for r in credits}
    counts = Counter(r['person_id'] for r in credits)
    pairs = Counter()
    for people in group(credits, 'movie_id', 'person_id').values():
        pairs.update(combinations(sorted(people), 2))
    return [dict(person_a=a, name_a=names[a], films_a=counts[a], person_b=b, name_b=names[b],
                 films_b=counts[b], movie_count=pairs[a, b], qualified=len(films))
            for a, b in sorted(pairs, key=lambda pair: (-pairs[pair], pair))[:p['limit']]]


PLAN = (
    Step('筛选高口碑电影', 'spark', qualified),
    Step('限定年份与类型', 'postgres', select, ('筛选高口碑电影',)),
    Step('提取去重演员关系', 'neo4j', cast, ('限定年份与类型',)),
    Step('合作网络排名', 'python', network, ('限定年份与类型', '提取去重演员关系')),
)
