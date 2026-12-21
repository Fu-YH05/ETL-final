"""One query catalogue with equivalent SQL and Cypher for every workload."""
from dataclasses import dataclass
import re
from string import ascii_uppercase, ascii_lowercase


@dataclass(frozen=True)
class Query:
    title: str
    fields: tuple[str, ...]
    sql: str
    cypher: str
    note: str = ''


FIELDS = {
    'year': ('年份', 1888, 2200, None),
    'month': ('月份', 1, 12, None),
    'quarter': ('季度', 1, 4, None),
    'weekday': ('星期（周一为 1）', 1, 7, None),
    'title': ('片名关键词', None, None, ''),
    'director': ('导演全名', None, None, ''),
    'actor': ('演员全名', None, None, ''),
    'genre': ('类型，例如 Action', None, None, ''),
    'minimum': ('平均评分须高于（每 10 表示一星）', 0, 50, 30),
    'positive': ('最少高分评论数（4 星及以上）', 0, 10000000, 0),
    'size': ('演员组合人数', 2, 3, 2),
    'limit': ('最大结果行数', 1, 500, 50),
}
ASCII_LOWER = str.maketrans(ascii_uppercase, ascii_lowercase)
ACTOR = "('cast','starring')"
ACTOR_GRAPH = "['cast','starring']"


def parameters(query_id, supplied):
    query = QUERIES[query_id]
    if unknown := supplied.keys() - set(query.fields):
        raise ValueError(f'未知参数 {", ".join(sorted(unknown))}')
    result = {}
    for field in query.fields:
        label, minimum, maximum, default = FIELDS[field]
        value = supplied.get(field, default)
        if field == 'title' and query_id.startswith('series_') and (value is None or isinstance(value, str) and not value.strip()):
            value = 'Harry Potter'
        if minimum is None:
            if not isinstance(value, str) or len(value) > 200:
                raise ValueError(f'{label}须为 200 字以内的文本')
            value = value.strip()
            if field == 'title':
                value = value.translate(ASCII_LOWER)
        elif value not in (None, '') or default is not None:
            if not re.fullmatch(r'[0-9]{1,9}', str(value)) or not minimum <= int(value) <= maximum:
                raise ValueError(f'{label}须为 {minimum} 至 {maximum} 之间的整数')
            value = int(value)
        else:
            value = None
        result[field] = value
    return result


def sql_stats(profile):
    if profile == 'optimized':
        return 'movie_stats'
    return '''(SELECT m.movie_id, count(r.review_id) AS review_count, count(r.score_tenths) AS scored_count,
                      coalesce(sum(r.score_tenths), 0) AS score_sum,
                      sum(CASE WHEN r.score_tenths >= 40 THEN 1 ELSE 0 END) AS positive_count
               FROM movie m LEFT JOIN review r ON r.movie_id = m.movie_id GROUP BY m.movie_id)'''


def graph_stats(profile):
    if profile == 'optimized':
        return '''WITH m, m.review_count AS review_count, m.scored_count AS scored_count,
                       m.score_sum AS score_sum, m.positive_count AS positive_count'''
    return '''CALL (m) {
              OPTIONAL MATCH (m)<-[:REVIEWS]-(r:Review)
              RETURN count(r) AS review_count, count(r.score_tenths) AS scored_count,
                     sum(r.score_tenths) AS score_sum,
                     sum(CASE WHEN r.score_tenths >= 40 THEN 1 ELSE 0 END) AS positive_count
              }
              WITH m, review_count, scored_count, score_sum, positive_count'''


QUERIES = {
    'release_year': Query('电影上映年份', ('year', 'limit'), '''
        SELECT release_year, count(*) AS movie_count FROM movie
        WHERE release_year IS NOT NULL AND (:year IS NULL OR release_year = :year)
        GROUP BY release_year ORDER BY release_year LIMIT :limit''', '''
        MATCH (m:Movie {snapshot:$snapshot})
        WHERE m.release_year IS NOT NULL AND ($year IS NULL OR m.release_year = $year)
        RETURN m.release_year AS release_year, count(*) AS movie_count ORDER BY release_year LIMIT $limit''',
        '读取权威上映年。电影的上映月份、日期和星期缺少来源时保持空值。'),
    'publication': Query('电影商品发售日历', ('year', 'month', 'quarter', 'weekday'), '''
        SELECT count(*) AS edition_count, count(DISTINCT movie_id) AS movie_count FROM edition
        WHERE movie_id IS NOT NULL AND publication_year IS NOT NULL
          AND (:year IS NULL OR publication_year = :year) AND (:month IS NULL OR publication_month = :month)
          AND (:quarter IS NULL OR publication_quarter = :quarter)
          AND (:weekday IS NULL OR publication_weekday = :weekday)''', '''
        MATCH (e:Edition {snapshot:$snapshot})-[:EDITION_OF]->(m:Movie)
        WHERE e.publication_year IS NOT NULL
          AND ($year IS NULL OR e.publication_year = $year) AND ($month IS NULL OR e.publication_month = $month)
          AND ($quarter IS NULL OR e.publication_quarter = $quarter)
          AND ($weekday IS NULL OR e.publication_weekday = $weekday)
        RETURN count(e) AS edition_count, count(DISTINCT m) AS movie_count''',
        '按可用日期精度查询电影商品发售。星期只使用精确到日的记录。'),
    'us_release_calendar': Query('电影北美院线上映日历', ('year', 'month', 'quarter', 'weekday'), '''
        SELECT count(*) AS movie_count FROM movie WHERE us_release_year IS NOT NULL
          AND (:year IS NULL OR us_release_year = :year) AND (:month IS NULL OR us_release_month = :month)
          AND (:quarter IS NULL OR us_release_quarter = :quarter) AND (:weekday IS NULL OR us_release_weekday = :weekday)''', '''
        MATCH (m:Movie {snapshot:$snapshot}) WHERE m.us_release_year IS NOT NULL
          AND ($year IS NULL OR m.us_release_year = $year) AND ($month IS NULL OR m.us_release_month = $month)
          AND ($quarter IS NULL OR m.us_release_quarter = $quarter) AND ($weekday IS NULL OR m.us_release_weekday = $weekday)
        RETURN count(m) AS movie_count''', '仅计入有来源证据的北美首轮广泛院线上映日。'),
    'review_activity': Query('电影评论时间分布', ('year', 'month', 'quarter', 'weekday', 'limit'), '''
        WITH activity AS (
            SELECT movie_id, to_timestamp(review_time_unix) AT TIME ZONE 'UTC' AS reviewed_at
            FROM review WHERE review_time_unix IS NOT NULL)
        SELECT CAST(extract(year FROM reviewed_at) AS INTEGER) AS activity_year,
               CAST(extract(month FROM reviewed_at) AS INTEGER) AS activity_month,
               count(*) AS review_count, count(DISTINCT movie_id) AS movie_count
        FROM activity
        WHERE (:year IS NULL OR extract(year FROM reviewed_at) = :year)
          AND (:month IS NULL OR extract(month FROM reviewed_at) = :month)
          AND (:quarter IS NULL OR extract(quarter FROM reviewed_at) = :quarter)
          AND (:weekday IS NULL OR extract(isodow FROM reviewed_at) = :weekday)
        GROUP BY 1, 2 ORDER BY 1 DESC, 2 DESC LIMIT :limit''', '''
        MATCH (m:Movie {snapshot:$snapshot})<-[:REVIEWS]-(r:Review)
        WHERE r.review_time_unix IS NOT NULL
        WITH m, r, datetime({epochSeconds:r.review_time_unix}) AS reviewed_at
        WHERE ($year IS NULL OR reviewed_at.year = $year) AND ($month IS NULL OR reviewed_at.month = $month)
          AND ($quarter IS NULL OR (reviewed_at.month - 1) / 3 + 1 = $quarter)
          AND ($weekday IS NULL OR reviewed_at.dayOfWeek = $weekday)
        RETURN reviewed_at.year AS activity_year, reviewed_at.month AS activity_month,
               count(r) AS review_count, count(DISTINCT m) AS movie_count
        ORDER BY activity_year DESC, activity_month DESC LIMIT $limit''',
        '按逻辑评论的 UTC 时间统计评论量和涉及电影数。月份、季度和星期因此有真实数据；片名、演职员和上映月份仍以外部证据为准。'),
    'versions': Query('片名与商品版本', ('title', 'limit'), '''
        SELECT m.movie_id, m.title, e.product_id, e.media_format, e.publication_date, e.publication_precision, e.crawl_status,
               count(*) OVER (PARTITION BY m.movie_id) AS edition_count
        FROM movie m JOIN edition e ON e.movie_id = m.movie_id WHERE instr(m.title_key, :title) > 0 OR :title = ''
        ORDER BY m.movie_id, e.product_id LIMIT :limit''', '''
        MATCH (e:Edition {snapshot:$snapshot})-[:EDITION_OF]->(m:Movie)
        WHERE m.title_key CONTAINS $title
        WITH m, collect(e) AS editions
        UNWIND editions AS e
        RETURN m.movie_id AS movie_id, m.title AS title, e.product_id AS product_id,
               e.media_format AS media_format, e.publication_date AS publication_date,
               e.publication_precision AS publication_precision, e.crawl_status AS crawl_status,
               size(editions) AS edition_count
        ORDER BY movie_id, product_id LIMIT $limit'''),
    'credits': Query('导演、演员与主演作品数', ('director', 'actor', 'limit'), f'''
        SELECT person_id, person_name, count(DISTINCT CASE WHEN role = 'director' THEN movie_id END) AS directed,
               count(DISTINCT CASE WHEN role IN {ACTOR} THEN movie_id END) AS acted,
               count(DISTINCT CASE WHEN role = 'starring' THEN movie_id END) AS starred
        FROM credit WHERE (:director = '' AND :actor = '') OR (role = 'director' AND person_name = :director)
            OR (role IN {ACTOR} AND person_name = :actor)
        GROUP BY person_id, person_name ORDER BY person_id LIMIT :limit''', f'''
        MATCH (p:Person {{snapshot:$snapshot}})-[c:CREDIT]->(m:Movie)
        WHERE ($director = '' AND $actor = '') OR (c.role = 'director' AND p.person_name = $director)
           OR (c.role IN {ACTOR_GRAPH} AND p.person_name = $actor)
        RETURN p.person_id AS person_id, p.person_name AS person_name,
            count(DISTINCT CASE WHEN c.role = 'director' THEN m END) AS directed,
            count(DISTINCT CASE WHEN c.role IN {ACTOR_GRAPH} THEN m END) AS acted,
            count(DISTINCT CASE WHEN c.role = 'starring' THEN m END) AS starred
        ORDER BY person_id LIMIT $limit''', '姓名精确匹配，保留同名人物的独立 ID。'),
    'genres': Query('按电影类型统计', ('genre', 'limit'), '''
        SELECT genre, count(*) AS movie_count FROM genre WHERE :genre = '' OR genre = :genre
        GROUP BY genre ORDER BY movie_count DESC, genre LIMIT :limit''', '''
        MATCH (m:Movie {snapshot:$snapshot})-[:IN_GENRE]->(g:Genre)
        WHERE $genre = '' OR g.genre = $genre
        RETURN g.genre AS genre, count(m) AS movie_count ORDER BY movie_count DESC, genre LIMIT $limit'''),
    'ratings': Query('电影评分与高分评论', ('minimum', 'positive', 'limit'), '''
        SELECT m.movie_id, m.title, s.review_count, s.positive_count,
               cast(round(10.0 * s.score_sum / s.scored_count) AS BIGINT) AS avg_score_hundredths
        FROM movie m JOIN {stats} s ON s.movie_id = m.movie_id
        WHERE s.scored_count > 0 AND s.score_sum > :minimum * s.scored_count AND s.positive_count >= :positive
        ORDER BY s.review_count DESC, m.movie_id LIMIT :limit''', '''
        MATCH (m:Movie {snapshot:$snapshot}) {stats}
        WHERE scored_count > 0 AND score_sum > $minimum * scored_count AND positive_count >= $positive
        RETURN m.movie_id AS movie_id, m.title AS title, review_count, positive_count,
               toInteger(round(10.0 * score_sum / scored_count)) AS avg_score_hundredths
        ORDER BY review_count DESC, movie_id LIMIT $limit''',
        '平均分列以百分之一星计。高分是评分信号，4 星及以上计一条。'),
    'positive_body': Query('电影评论正文情感估计', ('title', 'limit'), '''
        SELECT m.movie_id, m.title, s.body_scored_count, s.body_positive_count FROM movie m
        JOIN {body_stats} s ON s.movie_id=m.movie_id
        WHERE s.body_scored_count > 0 AND s.body_positive_count > 0 AND (:title = '' OR instr(m.title_key, :title) > 0)
        ORDER BY body_positive_count DESC, m.movie_id LIMIT :limit''', '''
        MATCH (m:Movie {snapshot:$snapshot}) {body_stats}
        WHERE body_scored_count > 0 AND body_positive_count > 0 AND m.title_key CONTAINS $title
        RETURN m.movie_id AS movie_id, m.title AS title, body_scored_count, body_positive_count
        ORDER BY body_positive_count DESC, movie_id LIMIT $limit''',
        'VADER 根据正文估计情感。结果会受反讽、混合评论和语言影响。'),
    'combined': Query('电影组合筛选', ('title', 'year', 'genre', 'director', 'actor', 'limit'), f'''
        SELECT m.movie_id, m.title, m.release_year FROM movie m
        WHERE (:title = '' OR instr(m.title_key, :title) > 0) AND (:year IS NULL OR m.release_year = :year)
          AND (:genre = '' OR EXISTS (SELECT 1 FROM genre g WHERE g.movie_id=m.movie_id AND g.genre=:genre))
          AND (:director = '' OR EXISTS (SELECT 1 FROM credit c WHERE c.movie_id=m.movie_id
                                         AND c.role='director' AND c.person_name=:director))
          AND (:actor = '' OR EXISTS (SELECT 1 FROM credit c WHERE c.movie_id=m.movie_id
                                      AND c.role IN {ACTOR} AND c.person_name=:actor))
        ORDER BY m.movie_id LIMIT :limit''', f'''
        MATCH (m:Movie {{snapshot:$snapshot}})
        WHERE m.title_key CONTAINS $title AND ($year IS NULL OR m.release_year = $year)
          AND ($genre = '' OR EXISTS {{ MATCH (m)-[:IN_GENRE]->(:Genre {{genre:$genre}}) }})
          AND ($director = '' OR EXISTS {{ MATCH (m)<-[:CREDIT {{role:'director'}}]-(:Person {{person_name:$director}}) }})
          AND ($actor = '' OR EXISTS {{ MATCH (m)<-[c:CREDIT]-(:Person {{person_name:$actor}}) WHERE c.role IN {ACTOR_GRAPH} }})
        RETURN m.movie_id AS movie_id, m.title AS title, m.release_year AS release_year ORDER BY movie_id LIMIT $limit'''),
    'classification': Query('溯源 · 全量商品及原始评论分类', (), '''
        SELECT classification, product_count, raw_review_count FROM classification ORDER BY classification''', '''
        MATCH (c:Classification {snapshot:$snapshot})
        RETURN c.classification AS classification, c.product_count AS product_count, c.raw_review_count AS raw_review_count
        ORDER BY classification''', 'series 与 non_movie 等分类分别展示。pending 是待确认，unassigned 是无商品关联的评论。'),
    'series_pages': Query('溯源 · 哈利波特或指定系列作品的版本与网页', ('title', 'limit'), '''
        SELECT m.movie_id, m.title, count(DISTINCT e.product_id) AS edition_count,
               count(DISTINCT p.page_url) AS observed_pages,
               CASE WHEN count(DISTINCT p.page_url) > 0 THEN count(DISTINCT p.page_url) - 1 END AS extra_pages
        FROM movie m JOIN edition e ON e.movie_id=m.movie_id LEFT JOIN page p ON p.product_id=e.product_id
        WHERE instr(m.title_key, :title) > 0 GROUP BY m.movie_id, m.title ORDER BY m.movie_id LIMIT :limit''', '''
        MATCH (m:Movie {snapshot:$snapshot})<-[:EDITION_OF]-(e:Edition)
        WHERE m.title_key CONTAINS $title
        OPTIONAL MATCH (e)-[:HAS_PAGE]->(p:Page)
        WITH m, count(DISTINCT e) AS edition_count, count(DISTINCT p) AS observed_pages
        RETURN m.movie_id AS movie_id, m.title AS title, edition_count, observed_pages,
               CASE WHEN observed_pages > 0 THEN observed_pages - 1 ELSE null END AS extra_pages
        ORDER BY movie_id LIMIT $limit''',
        '每行是一部已确认电影。只统计有采集或存档证据的 Amazon 商品页。'),
    'series_summary': Query('溯源 · 哈利波特或指定系列的总数', ('title',), '''
        SELECT count(DISTINCT m.movie_id) AS movie_count, count(DISTINCT e.product_id) AS edition_count,
               count(DISTINCT p.page_url) AS observed_pages
        FROM movie m JOIN edition e ON e.movie_id=m.movie_id LEFT JOIN page p ON p.product_id=e.product_id
        WHERE instr(m.title_key, :title) > 0''', '''
        MATCH (m:Movie {snapshot:$snapshot})<-[:EDITION_OF]-(e:Edition) WHERE m.title_key CONTAINS $title
        OPTIONAL MATCH (e)-[:HAS_PAGE]->(p:Page)
        RETURN count(DISTINCT m) AS movie_count, count(DISTINCT e) AS edition_count, count(DISTINCT p) AS observed_pages''',
        '按片名关键词汇总已确认作品、ASIN 版本和有证据的 Amazon 商品页。'),
    'series_evidence_sources': Query('溯源 · 指定系列版本的外部复核页面', ('title', 'limit'), '''
        SELECT m.movie_id, m.title, e.product_id, e.evidence_url FROM movie m JOIN edition e ON e.movie_id=m.movie_id
        WHERE instr(m.title_key,:title) > 0 AND e.evidence_url IS NOT NULL
        ORDER BY m.movie_id,e.product_id LIMIT :limit''', '''
        MATCH (m:Movie {snapshot:$snapshot})<-[:EDITION_OF]-(e:Edition)
        WHERE m.title_key CONTAINS $title AND e.evidence_url IS NOT NULL
        RETURN m.movie_id AS movie_id,m.title AS title,e.product_id AS product_id,e.evidence_url AS evidence_url
        ORDER BY movie_id,product_id LIMIT $limit''', '展示用于确认商品版本的外部资料链接。'),
    'series_candidates': Query('溯源 · 哈利波特或指定系列商品匹配状态', ('title',), '''
        SELECT classification, count(*) AS named_products, count(movie_id) AS linked_editions
        FROM edition WHERE instr(title_key, :title) > 0 GROUP BY classification ORDER BY classification''', '''
        MATCH (e:Edition {snapshot:$snapshot}) WHERE e.title_key CONTAINS $title
        OPTIONAL MATCH (e)-[:EDITION_OF]->(m:Movie)
        RETURN e.classification AS classification, count(e) AS named_products, count(m) AS linked_editions
        ORDER BY classification''', '片名关键词用于候选范围，结果包含待确认商品。'),
    'edition_lineage': Query('溯源 · 指定片名的商品→网页→作品合并路径', ('title', 'limit'), '''
        SELECT m.movie_id, m.title, e.product_id, e.media_format, e.classification, e.crawl_status,
               count(DISTINCT p.page_url) AS page_count
        FROM movie m JOIN edition e ON e.movie_id = m.movie_id
        LEFT JOIN page p ON p.product_id = e.product_id
        WHERE instr(m.title_key, :title) > 0
        GROUP BY m.movie_id, m.title, e.product_id, e.media_format, e.classification, e.crawl_status
        ORDER BY m.movie_id, e.product_id LIMIT :limit''', '''
        MATCH (m:Movie {snapshot:$snapshot})<-[:EDITION_OF]-(e:Edition)
        WHERE m.title_key CONTAINS $title
        OPTIONAL MATCH (e)-[:HAS_PAGE]->(p:Page)
        RETURN m.movie_id AS movie_id, m.title AS title, e.product_id AS product_id,
               e.media_format AS media_format, e.classification AS classification,
               e.crawl_status AS crawl_status, count(DISTINCT p) AS page_count
        ORDER BY movie_id, product_id LIMIT $limit''',
        '每行一个 ASIN：分类、抓取状态与该版本归并到的 Amazon 网页数。作品级汇总见 series_pages，无证据时 page_count 为 0。'),
}


def collaboration(directed):
    relation = 'a.role = \'director\'' if directed else f'a.role IN {ACTOR} AND a.person_id < b.person_id'
    graph_relation = "a.role = 'director'" if directed else f'a.role IN {ACTOR_GRAPH} AND x.person_id < y.person_id'
    return Query('导演与演员合作' if directed else '演员两人合作', ('limit',), f'''
        SELECT a.person_id AS person_a, a.person_name AS name_a, b.person_id AS person_b, b.person_name AS name_b,
               count(DISTINCT a.movie_id) AS movie_count
        FROM credit a JOIN credit b ON a.movie_id=b.movie_id AND a.person_id <> b.person_id
        WHERE {relation} AND b.role IN {ACTOR}
        GROUP BY a.person_id, a.person_name, b.person_id, b.person_name
        ORDER BY movie_count DESC, person_a, person_b LIMIT :limit''', f'''
        MATCH (x:Person {{snapshot:$snapshot}})-[a:CREDIT]->(m:Movie)<-[b:CREDIT]-(y:Person)
        WHERE x <> y AND {graph_relation} AND b.role IN {ACTOR_GRAPH}
        RETURN x.person_id AS person_a, x.person_name AS name_a, y.person_id AS person_b, y.person_name AS name_b,
               count(DISTINCT m) AS movie_count ORDER BY movie_count DESC, person_a, person_b LIMIT $limit''')


QUERIES['actor_pairs'] = collaboration(False)
QUERIES['director_actor'] = collaboration(True)
QUERIES['popular_cast'] = Query('类型内最受关注演员组合', ('genre', 'size', 'limit'), f'''
    WITH actors AS (SELECT DISTINCT movie_id, person_id, person_name FROM credit WHERE role IN {ACTOR}),
    combinations AS (
        SELECT DISTINCT a.movie_id, a.person_id AS person_a, a.person_name AS name_a,
            b.person_id AS person_b, b.person_name AS name_b, c.person_id AS person_c, c.person_name AS name_c
        FROM actors a JOIN actors b ON a.movie_id=b.movie_id AND a.person_id < b.person_id
        LEFT JOIN actors c ON :size = 3 AND a.movie_id=c.movie_id AND b.person_id < c.person_id
        WHERE (:size = 2 OR c.person_id IS NOT NULL)
          AND (:genre = '' OR EXISTS (SELECT 1 FROM genre g WHERE g.movie_id=a.movie_id AND g.genre=:genre))
    )
    SELECT person_a, name_a, person_b, name_b, person_c, name_c, count(*) AS movie_count,
           cast(sum(s.review_count) AS BIGINT) AS review_count
    FROM combinations c JOIN {{stats}} s ON s.movie_id=c.movie_id
    GROUP BY person_a, name_a, person_b, name_b, person_c, name_c
    ORDER BY review_count DESC, movie_count DESC, person_a, person_b, person_c LIMIT :limit''', f'''
    MATCH (m:Movie {{snapshot:$snapshot}})
    WHERE $genre = '' OR EXISTS {{ MATCH (m)-[:IN_GENRE]->(:Genre {{genre:$genre}}) }}
    {{stats}}
    MATCH (m)<-[a:CREDIT]-(x:Person), (m)<-[b:CREDIT]-(y:Person)
    WHERE a.role IN {ACTOR_GRAPH} AND b.role IN {ACTOR_GRAPH} AND x.person_id < y.person_id
    OPTIONAL MATCH (m)<-[c:CREDIT]-(z:Person)
    WHERE $size = 3 AND c.role IN {ACTOR_GRAPH} AND y.person_id < z.person_id
    WITH DISTINCT m, x, y, z, review_count WHERE $size = 2 OR z IS NOT NULL
    RETURN x.person_id AS person_a, x.person_name AS name_a, y.person_id AS person_b, y.person_name AS name_b,
           z.person_id AS person_c, z.person_name AS name_c, count(*) AS movie_count, sum(review_count) AS review_count
    ORDER BY review_count DESC, movie_count DESC, person_a, person_b, person_c LIMIT $limit''',
    '按组合共同参与的影片累加逻辑评论数。每部影片为同一组合贡献一次。')

# The generic query keeps a nullable third actor so one statement serves both sizes.
# For the common two-person case that nullable join is a no-op executed once per pair,
# so emit a dedicated pair query and let the planner drop the third relation entirely.
PAIR_SQL = f'''
    WITH actors AS (SELECT DISTINCT movie_id, person_id, person_name FROM credit WHERE role IN {ACTOR}),
    combinations AS (
        SELECT DISTINCT a.movie_id, a.person_id AS person_a, a.person_name AS name_a,
            b.person_id AS person_b, b.person_name AS name_b,
            CAST(NULL AS {{text}}) AS person_c, CAST(NULL AS {{text}}) AS name_c
        FROM actors a JOIN actors b ON a.movie_id=b.movie_id AND a.person_id < b.person_id
        WHERE (:genre = '' OR EXISTS (SELECT 1 FROM genre g WHERE g.movie_id=a.movie_id AND g.genre=:genre))
    )
    SELECT person_a, name_a, person_b, name_b, person_c, name_c, count(*) AS movie_count,
           CAST(sum(s.review_count) AS BIGINT) AS review_count
    FROM combinations c JOIN {{stats}} s ON s.movie_id=c.movie_id
    GROUP BY person_a, name_a, person_b, name_b, person_c, name_c
    ORDER BY review_count DESC, movie_count DESC, person_a, person_b, person_c LIMIT :limit'''

PAIR_CYPHER = f'''
    MATCH (m:Movie {{snapshot:$snapshot}})
    WHERE $genre = '' OR EXISTS {{ MATCH (m)-[:IN_GENRE]->(:Genre {{genre:$genre}}) }}
    {{stats}}
    MATCH (m)<-[a:CREDIT]-(x:Person), (m)<-[b:CREDIT]-(y:Person)
    WHERE a.role IN {ACTOR_GRAPH} AND b.role IN {ACTOR_GRAPH} AND x.person_id < y.person_id
    WITH DISTINCT m, x, y, review_count
    RETURN x.person_id AS person_a, x.person_name AS name_a, y.person_id AS person_b, y.person_name AS name_b,
           null AS person_c, null AS name_c, count(*) AS movie_count, sum(review_count) AS review_count
    ORDER BY review_count DESC, movie_count DESC, person_a, person_b LIMIT $limit'''

SPARK_ACTIVITY = '''
    WITH activity AS (
        SELECT movie_id, timestamp_seconds(review_time_unix) AS reviewed_at
        FROM review WHERE review_time_unix IS NOT NULL)
    SELECT year(reviewed_at) AS activity_year, month(reviewed_at) AS activity_month,
           count(*) AS review_count, count(DISTINCT movie_id) AS movie_count
    FROM activity
    WHERE (:year IS NULL OR year(reviewed_at) = :year)
      AND (:month IS NULL OR month(reviewed_at) = :month)
      AND (:quarter IS NULL OR quarter(reviewed_at) = :quarter)
      AND (:weekday IS NULL OR ((dayofweek(reviewed_at) + 5) % 7) + 1 = :weekday)
    GROUP BY 1, 2 ORDER BY 1 DESC, 2 DESC LIMIT :limit'''


QUERIES['release_month_calendar'] = Query('时间 · 上映月份分布', ('year', 'month'), '''
    SELECT e.release_month AS release_month, count(*) AS movie_count
    FROM movie_release_selection s
    JOIN movie_release_event e ON e.release_event_id = s.release_event_id AND e.movie_id = s.movie_id
    WHERE s.is_primary AND e.date_precision IN ('day', 'month')
      AND (:year IS NULL OR e.release_year = :year)
      AND (:month IS NULL OR e.release_month = :month)
    GROUP BY e.release_month ORDER BY release_month''', '''
    MATCH (:Movie {snapshot:$snapshot})-[:SELECTED_RELEASE {is_primary:true}]->(e:ReleaseEvent)
    WHERE e.date_precision IN ['day', 'month']
      AND ($year IS NULL OR e.release_year = $year)
      AND ($month IS NULL OR e.release_month = $month)
    RETURN e.release_month AS release_month, count(*) AS movie_count
    ORDER BY release_month''',
    '日精度与月精度电影都纳入，分母 6,344；无月份证据的电影不参与月份统计。')

QUERIES['release_weekday_calendar'] = Query('时间 · 上映星期分布', ('year', 'month', 'weekday'), '''
    SELECT d.iso_weekday AS release_weekday, count(*) AS movie_count
    FROM movie_release_selection s
    JOIN movie_release_event e ON e.release_event_id = s.release_event_id AND e.movie_id = s.movie_id
    JOIN dim_date d ON d.date_key = e.date_key
    WHERE s.is_primary
      AND (:year IS NULL OR d.calendar_year = :year)
      AND (:month IS NULL OR d.calendar_month = :month)
      AND (:weekday IS NULL OR d.iso_weekday = :weekday)
    GROUP BY d.iso_weekday ORDER BY release_weekday''', '''
    MATCH (:Movie {snapshot:$snapshot})-[:SELECTED_RELEASE {is_primary:true}]->(e:ReleaseEvent)-[:ON_DATE]->(d:Date {snapshot:$snapshot})
    WHERE ($year IS NULL OR d.calendar_year = $year)
      AND ($month IS NULL OR d.calendar_month = $month)
      AND ($weekday IS NULL OR d.iso_weekday = $weekday)
    RETURN d.iso_weekday AS release_weekday, count(*) AS movie_count
    ORDER BY release_weekday''',
    '星期一为 1。星期只能由完整日期推出，分母是 6,280 部日精度电影。')

QUERIES['release_quarter_calendar'] = Query('时间 · 上映季度分布', ('year', 'quarter'), '''
    SELECT CAST((e.release_month + 2) / 3 AS INT) AS release_quarter, count(*) AS movie_count
    FROM movie_release_selection s
    JOIN movie_release_event e ON e.release_event_id = s.release_event_id AND e.movie_id = s.movie_id
    WHERE s.is_primary AND e.date_precision IN ('day', 'month')
      AND (:year IS NULL OR e.release_year = :year)
      AND (:quarter IS NULL OR CAST((e.release_month + 2) / 3 AS INT) = :quarter)
    GROUP BY 1 ORDER BY release_quarter''', '''
    MATCH (:Movie {snapshot:$snapshot})-[:SELECTED_RELEASE {is_primary:true}]->(e:ReleaseEvent)
    WHERE e.date_precision IN ['day', 'month']
      AND ($year IS NULL OR e.release_year = $year)
    WITH toInteger((e.release_month + 2) / 3) AS release_quarter, count(*) AS movie_count
    WHERE $quarter IS NULL OR release_quarter = $quarter
    RETURN release_quarter, movie_count ORDER BY release_quarter''',
    '季度由真实月份推算，日精度与月精度电影都计入，分母 6,344。')

QUERIES['release_precision_mix'] = Query('时间 · 默认口径日期精度', ('year',), '''
    SELECT s.date_precision AS date_precision, count(*) AS movie_count
    FROM movie_release_selection s
    JOIN movie_release_event e ON e.release_event_id = s.release_event_id AND e.movie_id = s.movie_id
    WHERE s.is_primary AND (:year IS NULL OR e.release_year = :year)
    GROUP BY s.date_precision ORDER BY date_precision''', '''
    MATCH (:Movie {snapshot:$snapshot})-[:SELECTED_RELEASE {is_primary:true}]->(e:ReleaseEvent)
    WHERE $year IS NULL OR e.release_year = $year
    RETURN e.date_precision AS date_precision, count(*) AS movie_count
    ORDER BY date_precision''',
    '按每部电影选中的主口径事件统计精度，无事件电影不在本行。')

QUERIES['release_year_reviews'] = Query('时间 · 上映年份与评论量', ('year',), '''
    SELECT d.calendar_year AS release_year, count(*) AS movie_count,
           CAST(coalesce(sum(t.review_count), 0) AS BIGINT) AS review_count
    FROM movie_release_selection s
    JOIN movie_release_event e ON e.release_event_id = s.release_event_id AND e.movie_id = s.movie_id
    JOIN dim_date d ON d.date_key = e.date_key
    LEFT JOIN movie_stats t ON t.movie_id = s.movie_id
    WHERE s.is_primary AND (:year IS NULL OR d.calendar_year = :year)
    GROUP BY d.calendar_year ORDER BY release_year''', '''
    MATCH (m:Movie {snapshot:$snapshot})-[:SELECTED_RELEASE {is_primary:true}]->(e:ReleaseEvent)-[:ON_DATE]->(d:Date {snapshot:$snapshot})
    WHERE $year IS NULL OR d.calendar_year = $year
    RETURN d.calendar_year AS release_year, count(*) AS movie_count,
           sum(coalesce(m.review_count, 0)) AS review_count
    ORDER BY release_year''',
    '上映年份取自日精度事件的完整日期，评论量按 movie_stats 汇总；默认返回全部年份。')

QUERIES['release_date_comparison'] = Query('时间 · 美国发行日与最早已知日', (), '''
    WITH pair AS (
        SELECT s.movie_id,
               max(CASE WHEN s.rule = 'us_release_day' THEN s.selected_value END) AS us_day,
               max(CASE WHEN s.rule = 'earliest_known_day' THEN s.selected_value END) AS earliest_day
        FROM movie_release_selection s
        WHERE s.rule IN ('us_release_day', 'earliest_known_day')
        GROUP BY s.movie_id)
    SELECT CASE WHEN us_day IS NULL THEN 'earliest_only'
                WHEN earliest_day IS NULL THEN 'us_only'
                WHEN earliest_day = us_day THEN 'same_day'
                ELSE 'earlier_first_release' END AS comparison,
           count(*) AS movie_count
    FROM pair GROUP BY 1 ORDER BY comparison''', '''
    MATCH (m:Movie {snapshot:$snapshot})
    OPTIONAL MATCH (m)-[:SELECTED_RELEASE {rule:'us_release_day'}]->(us:ReleaseEvent)
    OPTIONAL MATCH (m)-[:SELECTED_RELEASE {rule:'earliest_known_day'}]->(er:ReleaseEvent)
    WITH m, us, er WHERE us IS NOT NULL OR er IS NOT NULL
    WITH CASE WHEN us IS NULL THEN 'earliest_only'
              WHEN er IS NULL THEN 'us_only'
              WHEN us.release_date = er.release_date THEN 'same_day'
              ELSE 'earlier_first_release' END AS comparison
    RETURN comparison, count(*) AS movie_count ORDER BY comparison''',
    '同一电影的两个日级口径独立比较，用于回答"首次上映"与"美国发行"的差异。')

QUERIES['release_coverage'] = Query('时间 · 上映日期覆盖', (), '''
    SELECT count(*) AS selection_rows,
           count(DISTINCT CASE WHEN s.rule <> 'no_event' THEN s.movie_id END) AS movies_with_events,
           count(DISTINCT CASE WHEN s.rule = 'no_event' THEN s.movie_id END) AS movies_without_events
    FROM movie_release_selection s''', '''
    MATCH (m:Movie {snapshot:$snapshot})
    OPTIONAL MATCH (m)-[s:SELECTED_RELEASE]->(:ReleaseEvent)
    WITH m, count(s) AS links
    RETURN sum(links) + sum(CASE WHEN links = 0 THEN 1 ELSE 0 END) AS selection_rows,
           sum(CASE WHEN links > 0 THEN 1 ELSE 0 END) AS movies_with_events,
           sum(CASE WHEN links = 0 THEN 1 ELSE 0 END) AS movies_without_events''',
    '无事件的 1,279 部电影保留 no_event 口径，不计入上映时间分布。')


# 时间类查询依赖 bulk_release_v3 起才有的上映三表与图关系。
TIME_QUERIES = ('release_month_calendar', 'release_weekday_calendar', 'release_quarter_calendar',
                'release_precision_mix', 'release_year_reviews', 'release_date_comparison',
                'release_coverage')


def statement(query_id, engine, profile, values=None):
    query = QUERIES[query_id]
    if query_id == 'popular_cast' and values and values.get('size') == 2:
        if engine == 'neo4j':
            return PAIR_CYPHER.replace('{stats}', graph_stats(profile))
        text = 'TEXT' if engine == 'postgres' else 'STRING'
        query_text = PAIR_SQL.replace('{stats}', sql_stats(profile)).replace('{text}', text)
    elif query_id == 'review_activity' and engine == 'spark':
        query_text = SPARK_ACTIVITY
    elif engine == 'neo4j':
        if query_id == 'positive_body':
            body = '''WITH m, m.body_scored_count AS body_scored_count, m.body_positive_count AS body_positive_count'''
            if profile == 'baseline':
                body = '''CALL (m) {
                    MATCH (m)<-[:REVIEWS]-(r:Review) WHERE r.body_sentiment IS NOT NULL
                    RETURN count(r) AS body_scored_count,
                           sum(CASE WHEN r.body_sentiment='positive' THEN 1 ELSE 0 END) AS body_positive_count
                    }
                    WITH m, body_scored_count, body_positive_count'''
            return query.cypher.replace('{body_stats}', body)
        return query.cypher.replace('{stats}', graph_stats(profile))
    else:
        query_text = query.sql.replace('{stats}', sql_stats(profile))
    if query_id == 'positive_body':
        body = 'movie_stats' if profile == 'optimized' else '''(SELECT movie_id, count(body_sentiment) AS body_scored_count,
              sum(CASE WHEN body_sentiment='positive' THEN 1 ELSE 0 END) AS body_positive_count FROM review GROUP BY movie_id)'''
        query_text = query_text.replace('{body_stats}', body)
    query_text = re.sub(r':(year|month|quarter|weekday) IS NULL', r'CAST(:\1 AS INT) IS NULL', query_text)
    if engine == 'postgres':
        query_text = re.sub(r'(?<!:):(\w+)', r'%(\1)s', query_text.replace('instr(', 'strpos('))
    return query_text
