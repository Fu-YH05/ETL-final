"""三引擎执行计划采集。

只对白名单内的只读模板开放，且与计时完全分离：计时接口不调用本模块，
本模块的 ANALYZE/PROFILE 结果也不回写任何计时数据。
"""
import json
import re

# 覆盖三种典型形态：聚合扫描、时间维扫描、图上的多跳与聚合。
PLAN_QUERIES = ('ratings', 'review_activity', 'actor_pairs')

SPARK_OPERATORS = re.compile(r'^([A-Z][A-Za-z]+)')


def _walk_postgres(node, depth, lines, summary):
    name = node.get('Node Type', '')
    detail = ''
    for key in ('Relation Name', 'Index Name', 'Join Type'):
        if node.get(key):
            detail += f' {node[key]}'
            break
    rows = node.get('Actual Rows')
    cost = node.get('Total Cost')
    lines.append(f'{"  " * depth}{name}{detail}'
                 + (f'  rows={rows}' if rows is not None else '')
                 + (f'  cost={round(cost, 1)}' if isinstance(cost, (int, float)) else ''))
    summary.append({
        'operator': name,
        'object': node.get('Relation Name') or node.get('Index Name') or '',
        'actual_rows': rows,
        'plan_rows': node.get('Plan Rows'),
        'actual_ms': round(node['Actual Total Time'], 3) if node.get('Actual Total Time') is not None else None,
        'scan': name in ('Seq Scan', 'Index Scan', 'Index Only Scan', 'Bitmap Heap Scan', 'Bitmap Index Scan'),
    })
    for child in node.get('Plans', []):
        _walk_postgres(child, depth + 1, lines, summary)


def postgres(backend, query, params):
    (row,) = backend.conn.execute('EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ' + query, params).fetchall()
    document = row[0][0] if isinstance(row[0], list) else row[0]
    lines, summary = [], []
    root = document['Plan']
    _walk_postgres(root, 0, lines, summary)
    lines.append(f"Planning: {document.get('Planning Time')} ms  Execution: {document.get('Execution Time')} ms")
    return {
        'engine': 'postgres',
        'method': 'EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)',
        'text': '\n'.join(lines),
        'operators': summary,
        'planning_ms': document.get('Planning Time'),
        'execution_ms': document.get('Execution Time'),
        'seq_scan': any(item['operator'] == 'Seq Scan' for item in summary),
        'index_used': any('Index' in item['operator'] for item in summary),
    }


def spark(backend, query, params):
    frame = backend.session.sql(query, args=params)
    plan = frame._jdf.queryExecution().executedPlan().toString()
    operators, seen = [], set()
    for line in plan.splitlines():
        text = line.strip().lstrip('+-:! ').strip()
        match = SPARK_OPERATORS.match(text)
        if not match:
            continue
        name = match.group(1)
        if name in seen or name in ('Scan',):
            continue
        seen.add(name)
        operators.append({'operator': name})
    text = plan
    if len(text) > 6000:
        text = text[:6000] + '\n...（计划过长已截断）'
    return {
        'engine': 'spark',
        'method': 'DataFrame.queryExecution().executedPlan()',
        'text': text,
        'operators': operators,
        'shuffle': 'Exchange' in plan or 'ShuffleExchange' in plan,
        'broadcast_join': 'BroadcastHashJoin' in plan or 'BroadcastNestedLoopJoin' in plan,
        'pushed_filters': 'PushedFilters' in plan,
        'partition_filters': 'PartitionFilters' in plan,
        'adaptive': 'AdaptiveSparkPlan' in plan,
    }


def _walk_neo4j(node, depth, lines, summary):
    operator = (node.get('operatorType') or '').split('@')[0]
    args = node.get('args', {}) or {}
    hits = node.get('dbHits')
    rows = node.get('rows')
    identifier = args.get('Details') or args.get('Index') or args.get('label') or ''
    lines.append(f'{"  " * depth}{operator}'
                 + (f'  {identifier}' if identifier else '')
                 + (f'  dbHits={hits}' if hits is not None else '')
                 + (f'  rows={rows}' if rows is not None else ''))
    summary.append({'operator': operator, 'detail': str(identifier)[:80],
                    'db_hits': hits, 'rows': rows})
    for child in node.get('children', []):
        _walk_neo4j(child, depth + 1, lines, summary)


def neo4j(backend, query, params):
    result = backend.session.run(backend.query('EXPLAIN ' + query, timeout=60),
                                 {**params, 'snapshot': backend.snapshot})
    summary_info = result.consume()
    plan = summary_info.plan or {}
    lines, summary = [], []
    if plan:
        _walk_neo4j(plan, 0, lines, summary)
    text = '\n'.join(lines) or '该语句未返回执行计划'
    return {
        'engine': 'neo4j',
        'method': 'EXPLAIN（估算计划，不执行查询）',
        'text': text,
        'operators': summary,
        'db_hits_estimated': sum(item['db_hits'] or 0 for item in summary),
        'label_scan': any('LabelScan' in item['operator'] for item in summary),
        'index_seek': any('IndexSeek' in item['operator'] for item in summary),
        'expand': any(item['operator'].startswith('Expand') for item in summary),
    }


def describe(payload):
    """把原始计划压成一行结论，供界面顶部显示。"""
    parts = []
    pg = payload['engines'].get('postgres')
    if pg:
        parts.append('PostgreSQL ' + ('使用索引' if pg.get('index_used') else '无索引') +
                     ('，存在全表扫描' if pg.get('seq_scan') else ''))
    sp = payload['engines'].get('spark')
    if sp:
        parts.append('Spark ' + ('有 Shuffle' if sp.get('shuffle') else '无 Shuffle') +
                     ('，广播连接' if sp.get('broadcast_join') else '') +
                     ('，谓词已下推' if sp.get('pushed_filters') else ''))
    neo = payload['engines'].get('neo4j')
    if neo:
        parts.append('Neo4j ' + ('索引查找' if neo.get('index_seek') else '标签扫描') +
                     ('，含多跳扩展' if neo.get('expand') else ''))
    return '；'.join(parts)


def dump(payload):
    return json.dumps(payload, ensure_ascii=False)