from ..queries import sql_stats, graph_stats
from .popular import ranking, averages


def reference(db, engine, profile, p):
    if engine == 'neo4j':
        return averages(db.fetch(graph_query(profile, p['size']), p))
    pg = engine == 'postgres'
    sql = f"""
        WITH actors AS (
            SELECT DISTINCT c.movie_id, c.person_id, c.person_name
            FROM credit c JOIN movie m ON c.movie_id=m.movie_id
            WHERE c.role IN ('cast','starring')
              AND (CAST(:start AS INT) IS NULL OR m.release_year>=:start)
              AND (CAST(:end AS INT) IS NULL OR m.release_year<=:end)
              AND (:genre='' OR EXISTS (
                  SELECT 1 FROM genre g WHERE g.movie_id=m.movie_id AND g.genre=:genre))
        ), stats AS (SELECT * FROM {sql_stats(profile)} base)
        {ranking(p['size'], 'TEXT' if pg else 'STRING')}
    """
    if pg:
        for key in ('start', 'end', 'genre', 'limit'):
            sql = sql.replace(':'+key, f'%({key})s')
    return averages(db.fetch(sql, p))


def graph_query(profile, size):
    third = size == 3
    match = """MATCH (m)<-[c:CREDIT]-(z:Person)
               WHERE c.role IN ['cast','starring'] AND y.person_id < z.person_id""" if third else ''
    return f"""
        MATCH (m:Movie {{snapshot:$snapshot}})
        WHERE ($start IS NULL OR m.release_year >= $start)
          AND ($end IS NULL OR m.release_year <= $end)
          AND ($genre = '' OR EXISTS {{ MATCH (m)-[:IN_GENRE]->(:Genre {{genre:$genre}}) }})
        {graph_stats(profile)}
        MATCH (m)<-[a:CREDIT]-(x:Person), (m)<-[b:CREDIT]-(y:Person)
        WHERE a.role IN ['cast','starring'] AND b.role IN ['cast','starring']
          AND x.person_id < y.person_id
        {match}
        WITH DISTINCT m, x, y, {'z' if third else 'null AS z'}, review_count, score_sum, scored_count
        RETURN x.person_id AS person_a, x.person_name AS name_a,
               y.person_id AS person_b, y.person_name AS name_b,
               {'z.person_id' if third else 'null'} AS person_c,
               {'z.person_name' if third else 'null'} AS name_c,
               count(*) AS movie_count, sum(review_count) AS review_count,
               sum(score_sum) AS score_sum, sum(scored_count) AS scored_count
        ORDER BY review_count DESC, movie_count DESC, person_a, person_b, person_c LIMIT $limit
    """
