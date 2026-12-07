"""显式迁移论文反馈；默认只读试跑，--apply 才备份、升级并追加。"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from core.paths import data_path
from mcp_server.state import (
    add_feedback, connect_state, feedback_schema_version, upgrade_feedback_schema,
)

ACTOR = 'migrate-feedback-v1'


class ReconciliationError(AssertionError):
    """对数不等，调用方须回滚本次追加。"""


def readonly(path):
    # mode=ro 不会因为路径不存在而建出一个空库，也不调用 connect_state 建表。
    return sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)


def source_rows(path, table):
    if not Path(path).exists():
        return []
    with closing(readonly(path)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is None:
            return []
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute('SELECT * FROM ' + table)]


def iso_utc(value):
    return datetime.fromtimestamp(float(value), timezone.utc).isoformat()


def migration_rows(reading, shelf):
    """按迁移幂等键折叠前缀别名；同一来源的重复键保留最新时间。"""
    planned = {}
    for row in reading:
        if row['is_read'] == 1:
            key = (row['paper_id'].removeprefix('arxiv:'), 'read', None)
            ts = iso_utc(row['marked_at'])
            planned[key] = max(planned.get(key, ts), ts)
    for row in shelf:
        if row['state'] != 'active':
            continue
        paper = row['paper_id'].removeprefix('arxiv:')
        key = (paper, 'project', row['project_id'])
        ts = iso_utc(row['created_at'])
        planned[key] = max(planned.get(key, ts), ts)
        if row['reading_status'] == 'read':
            key = (paper, 'read', row['project_id'])
            ts = iso_utc(row['updated_at'])
            planned[key] = max(planned.get(key, ts), ts)
    return planned


def imported_keys(conn):
    if feedback_schema_version(conn) == 1:
        rows = conn.execute('SELECT paper_id,state,NULL FROM paper_feedback WHERE actor=?', (ACTOR,))
    else:
        rows = conn.execute('SELECT paper_id,state,project_id FROM paper_feedback WHERE actor=?', (ACTOR,))
    return set(rows)


def check_equal(label, actual, expected):
    print(f'{label}：实际 {actual} / 预期 {expected}')
    if actual != expected:
        raise ReconciliationError(f'{label}不等：{actual} != {expected}')


def check_final(conn, expected_read, expected_projects):
    migrated = imported_keys(conn)
    migrated_read = {paper for paper, state, project in migrated if state == 'read'}
    migrated_projects = {(project, paper) for paper, state, project in migrated if state == 'project'}
    read_rows = conn.execute(
        "SELECT paper_id,on_value,actor FROM paper_feedback WHERE state='read' "
        "AND id IN (SELECT MAX(id) FROM paper_feedback WHERE state='read' GROUP BY paper_id)").fetchall()
    project_rows = conn.execute(
        "SELECT project_id,paper_id,on_value,actor FROM paper_feedback WHERE state='project' "
        "AND id IN (SELECT MAX(id) FROM paper_feedback WHERE state='project' GROUP BY paper_id,project_id)").fetchall()
    read = {paper for paper, on, actor in read_rows if on == 1}
    projects = {(project, paper) for project, paper, on, actor in project_rows if on == 1}
    # 终态按追加 id 判定；已有迁移记录而最后一条来自其他来源，取消就发生在迁入之后。
    cancelled_read = {paper for paper, on, actor in read_rows
                      if on == 0 and actor != ACTOR and paper in migrated_read and paper in expected_read}
    cancelled_projects = {(project, paper) for project, paper, on, actor in project_rows
                          if on == 0 and actor != ACTOR and (project, paper) in migrated_projects
                          and (project, paper) in expected_projects}
    extra_read = {paper for paper, on, actor in read_rows if on == 1 and actor != ACTOR} - expected_read
    extra_projects = {(project, paper) for project, paper, on, actor in project_rows
                      if on == 1 and actor != ACTOR} - expected_projects
    missing_read = expected_read - read - cancelled_read
    missing_projects = expected_projects - projects - cancelled_projects
    print(f'read 非迁移多出：{len(extra_read)}；project 非迁移多出：{len(extra_projects)}')
    print(f'read 迁入后被取消：{len(cancelled_read)}；{sorted(cancelled_read)}')
    print(f'project 迁入后被取消：{len(cancelled_projects)}；{sorted(cancelled_projects)}')
    print('read 迁移终态缺少：', sorted(missing_read))
    print('project 迁移终态缺少：', sorted(missing_projects))
    check_equal('read 迁移记录不同论文数', len(migrated_read), len(expected_read))
    check_equal('project 迁移记录不同配对数', len(migrated_projects), len(expected_projects))
    check_equal('read 迁移记录集合', migrated_read == expected_read, True)
    check_equal('project 迁移记录集合', migrated_projects == expected_projects, True)
    check_equal('read 迁移终态缺少数', len(missing_read), 0)
    check_equal('project 迁移终态缺少数', len(missing_projects), 0)


def migrate(args):
    state_path = Path(args.state_db).resolve()
    sources = [args.reading_db, args.projects_db]
    if args.papers_db is not None:
        sources.append(args.papers_db)
    if any(state_path == Path(path).resolve() for path in sources):
        raise ValueError('状态库须与只读来源库使用不同文件')
    reading = source_rows(args.reading_db, 'paper_reading')
    shelf = source_rows(args.projects_db, 'project_papers')
    active = [row for row in shelf if row['state'] == 'active']
    a = {row['paper_id'].removeprefix('arxiv:') for row in reading if row['is_read'] == 1}
    b = {row['paper_id'].removeprefix('arxiv:') for row in active if row['reading_status'] == 'read'}
    expected_projects = {(row['project_id'], row['paper_id'].removeprefix('arxiv:')) for row in active}
    planned = migration_rows(reading, shelf)
    print(f'A 原行数：{len(reading)}；B 原行数：{len(shelf)}')
    print(f'曾读后取消：{sum(row["is_read"] == 0 for row in reading)}')
    print(f'已移出：{sum(row["state"] == "removed" for row in shelf)}')
    print(f'只在 A：{len(a-b)}；只在 B：{len(b-a)}；两边都有：{len(a&b)}')
    print(f'read 目标论文数：{len(a|b)}；project 目标配对数：{len(active)}')
    if args.papers_db is not None:
        with closing(readonly(args.papers_db)) as conn:
            orphan = {paper for paper in {key[0] for key in planned}
                      if conn.execute('SELECT 1 FROM papers WHERE id=?', (paper,)).fetchone() is None}
        print(f'孤立 id：{len(orphan)}；{sorted(orphan)}')
    else:
        print('孤立 id：未检查（未传 --papers-db）')
    if not args.apply:
        existing = set()
        if Path(args.state_db).exists():
            with closing(readonly(args.state_db)) as conn:
                version = feedback_schema_version(conn)
                existing = imported_keys(conn)
            print(f'反馈结构版本：{version}')
        print(f'试跑：计划唯一记录 {len(planned)}；已有 {len(planned.keys() & existing)}；待写 {len(planned.keys() - existing)}')
        print('未写入；加 --apply 才会备份和迁移')
        return

    # 已有库先原样备份，不能先调用 connect_state 为它增建其他表。
    conn = sqlite3.connect(str(args.state_db), timeout=30) if Path(args.state_db).exists() else connect_state(args.state_db)
    with closing(conn):
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        backup = str(args.state_db) + '.pre-feedback-v2-' + stamp
        conn.execute('VACUUM INTO ?', (backup,))
        print('状态库备份：' + backup)
        if feedback_schema_version(conn) == 2:
            print('已是新结构')
        else:
            upgrade_feedback_schema(conn)
        conn.execute('BEGIN IMMEDIATE')
        try:
            existing = imported_keys(conn)
            pending = planned.keys() - existing
            before = conn.execute('SELECT count(*) FROM paper_feedback').fetchone()[0]
            counts = {'A read': 0, 'B read': 0, 'B project': 0}
            for paper, state, project in sorted(pending, key=migration_order):
                add_feedback(conn, paper, state, ts=planned[(paper, state, project)],
                             project_id=project, actor=ACTOR, source='migrate')
                origin = 'B project' if state == 'project' else 'A read' if project is None else 'B read'
                counts[origin] += 1
            print('本次各项新增：' + str(counts) + f'；已迁跳过 {len(planned.keys() & existing)}')
            check_final(conn, a | b, expected_projects)
            check_equal('B active 行数与不同配对数', len(expected_projects), len(active))
            after = conn.execute('SELECT count(*) FROM paper_feedback').fetchone()[0]
            check_equal('本次新增行数与待迁唯一键数', after - before, len(pending))
            check_equal('本次新增行数与各项之和', after - before, sum(counts.values()))
            check_equal('A 旧库只读行数', len(source_rows(args.reading_db, 'paper_reading')), len(reading))
            check_equal('B 旧库只读行数', len(source_rows(args.projects_db, 'project_papers')), len(shelf))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    print('迁移成功')


def migration_order(key):
    return key[0], key[1], key[2] or ''


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-db', type=Path, default=data_path('assistant_state.db'))
    parser.add_argument('--reading-db', type=Path, default=data_path('paper_reading.db'))
    parser.add_argument('--projects-db', type=Path, default=data_path('research_projects.db'))
    parser.add_argument('--papers-db', type=Path)
    parser.add_argument('--apply', action='store_true')
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        migrate(args)
        return 0
    except AssertionError as exc:
        print('对数失败，本次新增已回滚：' + str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        print('迁移失败：' + str(exc), file=sys.stderr)
        return 3


if __name__ == '__main__':
    sys.exit(main())
