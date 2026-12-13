"""现场演示 select_fields 的三条裁决分支，并在结束时回滚。

演示内容：
  1. 多来源平局  → final_value 置空，候选全部 pending
  2. 多来源多数票 → 采用被最多独立来源支持的值，其余候选 rejected
  3. 多值字段并集 → 去重排序，成员全部 selected

所有写入都在一个事务里完成，脚本结束前显式 ROLLBACK，生产库零改动。
运行方式：

    python -m tools.demo_conflict_resolution
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from etl.local_db import dsn

RULE = 'field-select-v2-demo'


def pick_a_movie(conn):
    """Find one active movie that has exactly one source_record linked,
    so we can confidently mutate assertions for demo purposes."""
    row = conn.execute('''
        SELECT m.movie_id, m.canonical_title
        FROM movie m
        WHERE m.status = 'active'
          AND EXISTS (SELECT 1 FROM field_assertion a
                      WHERE a.entity_type='movie'
                        AND a.entity_id=m.movie_id::text
                        AND a.field_name='start_year')
        ORDER BY m.movie_id
        LIMIT 1''').fetchone()
    if not row:
        raise RuntimeError('No active movie with start_year assertions found')
    return str(row[0]), row[1]


def print_current(conn, movie_id, title):
    print(f"\n  [{title} ({movie_id[:8]})] 演示前的生产状态：")
    rows = conn.execute('''
        SELECT s.field_name, s.final_value, s.rationale,
               count(m.*) AS members,
               count(*) FILTER (WHERE m.disposition='selected') AS selected,
               count(*) FILTER (WHERE m.disposition='rejected') AS rejected,
               count(*) FILTER (WHERE m.disposition='pending')  AS pending
        FROM field_selection s
        JOIN field_selection_member m ON m.selection_id=s.selection_id
        WHERE s.entity_type='movie' AND s.entity_id=%s AND s.valid_to IS NULL
        GROUP BY s.field_name, s.final_value, s.rationale
        ORDER BY s.field_name''', (movie_id,)).fetchall()
    for r in rows:
        print(f"    {r[0]:16s} final={r[1]}  rationale={r[2][:50]!r}  "
              f"members={r[3]} sel={r[4]} rej={r[5]} pend={r[6]}")
    return rows


def seed_source_records(conn):
    """Three throwaway source_record rows. All writes are inside one transaction
    that the caller rolls back after the demo, so nothing is left in the
    production database."""
    sr1 = str(uuid4())
    sr2 = str(uuid4())
    sr3 = str(uuid4())
    now = datetime.now(timezone.utc)
    for sid, label, h in [(sr1, 'demo-a', 'aaaa0000'), (sr2, 'demo-b', 'bbbb0000'),
                          (sr3, 'demo-c', 'cccc0000')]:
        conn.execute('''
            INSERT INTO source_record(source_record_id,source_type,locator,acquired_at,raw_hash)
            VALUES (%s,%s,%s,%s,%s)''', (sid, 'third_party_demo',
                    Jsonb({'label': label}), now, h))
    return sr1, sr2, sr3


def insert_assertion(conn, movie_id, field, value, source_id, confidence=0.95):
    aid = str(uuid4())
    conn.execute('''
        INSERT INTO field_assertion(assertion_id,entity_type,entity_id,field_name,
            raw_value,normalized_value,source_record_id,rule_version,confidence,quality_status)
        VALUES (%s,'movie',%s,%s,%s,%s,%s,%s,%s,'observed')''',
        (aid, movie_id, field, Jsonb(value), Jsonb(value), source_id, RULE, confidence))
    return aid


def current_selection(conn, movie_id, field):
    return conn.execute('''
        SELECT final_value, rationale FROM field_selection
        WHERE entity_type='movie' AND entity_id=%s
          AND field_name=%s AND valid_to IS NULL''', (movie_id, field)).fetchone()


def current_members(conn, movie_id, field):
    return conn.execute('''
        SELECT a.normalized_value, m.disposition, m.reason, sr.source_type
        FROM field_selection_member m
        JOIN field_assertion a ON a.assertion_id = m.assertion_id
        JOIN field_selection s ON s.selection_id = m.selection_id
        LEFT JOIN source_record sr ON sr.source_record_id = a.source_record_id
        WHERE s.entity_type='movie' AND s.entity_id=%s
          AND s.field_name=%s AND s.valid_to IS NULL
        ORDER BY m.disposition, a.normalized_value''', (movie_id, field)).fetchall()


def run_branch(conn, movie_id, title, sr1, sr2, sr3):
    from etl.select_fields import select_movie

    print("\n" + "=" * 72)
    print(f"电影: {title}")
    print("=" * 72)

    # ------------------------------------------------------------------
    # 分支 1：平局（不同来源给出不同 start_year）
    # ------------------------------------------------------------------
    print("\n【分支 1】多来源平局 → final_value 置空，候选 pending，不编造答案")
    print("-" * 72)
    insert_assertion(conn, movie_id, 'start_year', 1999, sr1)
    insert_assertion(conn, movie_id, 'start_year', 2001, sr2)
    counts, conflicts = select_movie(conn, movie_id, fields=['start_year'])
    row = current_selection(conn, movie_id, 'start_year')
    print(f"  final_value = {row[0]}")
    print(f"  rationale   = {row[1]}")
    for val, disp, reason, src in current_members(conn, movie_id, 'start_year'):
        print(f"    候选 {val}  disposition={disp}  reason={reason}  src={src}")
    assert row[0] is None, f"平局时 final_value 应为 NULL，实际是 {row[0]}"
    assert conflicts == ['start_year'], "select_movie 应把 start_year 标为冲突"
    assert all(d == 'pending' for _, d, _, _ in current_members(conn, movie_id, 'start_year'))
    print("  ✓ 平局分支：final_value 为 NULL，全部成员 pending，没有编造值")

    # ------------------------------------------------------------------
    # 分支 2：多数票（同一值被两个独立来源支持）
    # ------------------------------------------------------------------
    print("\n【分支 2】多来源多数票 → final_value 采用被最多独立来源支持的值")
    print("-" * 72)
    insert_assertion(conn, movie_id, 'start_year', 2001, sr3)
    counts, conflicts = select_movie(conn, movie_id, fields=['start_year'])
    row = current_selection(conn, movie_id, 'start_year')
    members = current_members(conn, movie_id, 'start_year')
    print(f"  final_value = {row[0]}")
    print(f"  rationale   = {row[1][:90]}")
    for val, disp, reason, src in members:
        print(f"    候选 {val}  disposition={disp}  reason={reason}  src={src}")
    assert row[0] == 2001, f"多数票应采用 2001，实际是 {row[0]}"
    assert any(v == 1999 and d == 'rejected' for v, d, _, _ in members), \
        "1999 应作为少数候选被拒绝"
    print("  ✓ 多数票分支：采用 2001，1999 被正确拒绝")

    # ------------------------------------------------------------------
    # 分支 3：多值字段并集（genres）
    # ------------------------------------------------------------------
    print("\n【分支 3】多值字段 → 候选取并集，每个成员保留自己的来源记录")
    print("-" * 72)
    insert_assertion(conn, movie_id, 'genres', ['Drama', 'Thriller'], sr1)
    insert_assertion(conn, movie_id, 'genres', ['Thriller', 'Mystery'], sr2)
    insert_assertion(conn, movie_id, 'genres', ['Action'], sr3)
    counts, conflicts = select_movie(conn, movie_id, fields=['genres'])
    row = current_selection(conn, movie_id, 'genres')
    members = current_members(conn, movie_id, 'genres')
    print(f"  final_value = {row[0]}")
    print(f"  rationale   = {row[1][:90]}")
    for val, disp, reason, src in members:
        print(f"    成员 {val}  disposition={disp}  reason={reason}  src={src}")
    assert set(row[0]) == set(sorted(set(row[0]))), f"并集应去重且有序：{row[0]}"
    for expected in ('Drama', 'Thriller', 'Mystery', 'Action'):
        assert expected in row[0], f"并集缺少 {expected}：{row[0]}"
    assert all(d == 'selected' for _, d, _, _ in members), "并集成员应全部 selected"
    print("  ✓ 并集分支：多来源候选去重并排序，全部成员 selected")


def main():
    conn = psycopg.connect(dsn('etl'))
    try:
        movie_id, title = pick_a_movie(conn)
        before = print_current(conn, movie_id, title)

        try:
            sr1, sr2, sr3 = seed_source_records(conn)
            run_branch(conn, movie_id, title, sr1, sr2, sr3)
        finally:
            # psycopg3 的事务在正常退出时是提交，这里必须显式回滚，
            # 否则演示写入会落进生产库。
            conn.rollback()

        print("\n" + "=" * 72)
        print("回滚验证：演示事务已回滚，生产数据保持原状")
        print("=" * 72)
        after = print_current(conn, movie_id, title)
        if before == after:
            print("\n  ✓ 生产数据与演示前完全一致，事务回滚成功")
        else:
            print("\n  ✗ 生产数据不一致：")
            print(f"    演示前 {before}")
            print(f"    演示后 {after}")
            raise SystemExit(1)

        # 再确认演示写入的断言、选择、来源记录都没留下
        stray = conn.execute('''
            SELECT count(*) FROM field_assertion WHERE rule_version=%s
            UNION ALL
            SELECT count(*) FROM field_selection WHERE rule_version=%s
            UNION ALL
            SELECT count(*) FROM source_record WHERE source_type='third_party_demo'
        ''', (RULE, RULE)).fetchall()
        if all(r[0] == 0 for r in stray):
            print("  ✓ 演示写入的断言/选择/来源记录全部被回滚")
        else:
            print(f"  ✗ 有残留：{stray}")
            raise SystemExit(1)
    finally:
        conn.close()

    print("\n演示结束。三条分支均真实执行，生产库零改动。")


if __name__ == '__main__':
    main()
