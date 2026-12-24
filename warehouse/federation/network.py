from .coordinator import Step
from .data import FILTER, batches, group, index, metrics, reviews


def neighbors(graph, p):
    roots = graph.fetch("""
        MATCH (a:Person {snapshot:$snapshot, person_name:$actor})-[r:CREDIT]->(:Movie)
        WHERE r.role IN ['cast','starring']
        RETURN DISTINCT a.person_id AS id
    """, p)
    if len(roots) != 1:
        raise ValueError('请指定能唯一匹配的演员全名')
    frontier = {roots[0]['id']}
    seen = set(frontier)
    # One breadth-first layer equals two CREDIT edges. Exclude all shorter paths.
    for _ in range(p['depth']):
        next_layer = set()
        for batch in batches(sorted(frontier)):
            rows = graph.fetch("""
                UNWIND $ids AS id
                MATCH (:Person {snapshot:$snapshot, person_id:id})-[a:CREDIT]->(m:Movie)
                WHERE a.role IN ['cast','starring']
                WITH DISTINCT m
                MATCH (m)<-[b:CREDIT]-(other:Person)
                WHERE b.role IN ['cast','starring']
                RETURN DISTINCT other.person_id AS id
            """, {'ids': batch})
            next_layer.update(r['id'] for r in rows)
        frontier = next_layer - seen
        seen.update(frontier)
        if not frontier:
            break
    return sorted(frontier)


def filmography(pg, p, people):
    rows = []
    for batch in batches(people, 5000):
        rows.extend(pg.fetch(f"""
            SELECT DISTINCT c.person_id, c.person_name, c.movie_id
            FROM credit c JOIN movie m ON m.movie_id=c.movie_id
            WHERE c.person_id=ANY(%(people)s::text[]) AND c.role IN ('cast','starring')
              AND {FILTER}
        """, dict(p, people=batch)))
    return rows


def rank(_, p, films, stats):
    names = {r['person_id']: r['person_name'] for r in films}
    lookup = index(stats)
    rows = [dict(person_id=k, person_name=names[k], depth=p['depth'], **metrics(keys, lookup))
            for k, keys in group(films, 'person_id', 'movie_id').items()]
    return sorted(rows, key=lambda r: (-r['review_count'], r['person_id']))[:p['limit']]


PLAN = (
    Step('按层遍历合作网络', 'neo4j', neighbors),
    Step('筛选参演电影', 'postgres', filmography, ('按层遍历合作网络',)),
    Step('聚合电影评论', 'spark', reviews, ('筛选参演电影',)),
    Step('演员排名', 'python', rank, ('筛选参演电影', '聚合电影评论')),
)
