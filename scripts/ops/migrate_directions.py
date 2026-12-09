"""旧订阅迁入课题方向；默认试跑，原配置与 seen 始终保留。"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import stat
import time

from app.backend.project_directions import DirectionStore
from app.backend.research_projects import ProjectStore, ProjectConflict
from core.directions import validate_body
from skills.research import arxiv_daily as ad


class CountMismatch(ValueError):
    """写后回读的方向与迁入前不相符。"""


def migration_body(config):
    directions, disabled = [], []
    for name, subscription in config['subscriptions'].items():
        if not isinstance(subscription, dict):
            raise ValueError(f'订阅 {name} 须为对象')
        if subscription.get('enabled', True) is False:
            disabled.append(name)
            continue
        if subscription.get('enabled', True) is not True:
            raise ValueError(f'订阅 {name} 的 enabled 须为布尔值')
        if not isinstance(name, str) or not 1 <= len(name) <= 40 or '/' in name:
            raise ValueError(f'订阅名 {name!r} 须为 1 至 40 字且不含 /；未自动改名')
        profile = subscription.get('profile')
        if profile is not None:
            if not isinstance(profile, dict) or not isinstance(profile.get('lanes'), list):
                raise ValueError(f'订阅 {name} 的 profile 无法判读')
            lanes = []
            for lane in profile['lanes']:
                if not isinstance(lane, dict):
                    raise ValueError(f'订阅 {name} 的 lane 须为对象')
                lanes.append(dict(query_en=lane.get('query_en'), requirement=lane.get('requirement', '')))
            description = profile.get('description')
        else:
            keywords = subscription.get('keywords')
            if isinstance(keywords, str):
                keywords = [keywords]
            if not isinstance(keywords, list):
                raise ValueError(f'订阅 {name} 的 keywords 须为字符串或列表')
            lanes = [dict(query_en=query, requirement=query) for query in keywords]
            description = name
        directions.append(dict(tag=name, description=description,
                               categories=subscription.get('categories', []), lanes=lanes, exclude=[]))
    if not directions:
        return dict(directions=[], note=''), disabled
    body = validate_body(dict(directions=directions, note=''))
    # 试跑同样拒绝规范化后会丢失原名的配置，避免无声改名。
    if [d['tag'] for d in body['directions']] != [d['tag'] for d in directions]:
        raise ValueError('订阅名带首尾空白；请先手工更正，不自动改名')
    return body, disabled


def counts(body):
    directions = body['directions']
    return (len(directions), sum(len(d['lanes']) for d in directions),
            len({category for d in directions for category in d['categories']}))


def verify_counts(expected, actual):
    names = ('订阅/方向数', '检索式条数', '去重分类数')
    differences = [f'{name}：迁移前 {left}，回读 {right}'
                   for name, left, right in zip(names, counts(expected), counts(actual)) if left != right]
    for index, (left, right) in enumerate(zip(expected['directions'], actual['directions']), 1):
        if left != right:
            differences.append(f'第 {index} 个方向的名称、描述、检索式或分类不一致')
    if differences:
        raise CountMismatch('；'.join(differences))


def _backup(path):
    backup = path.with_name(path.name+'.premigrate-'+time.strftime('%Y%m%d%H%M%S'))
    # 独占创建，重跑同秒也不覆盖已经只读的备份。
    try:
        with backup.open('xb') as target, path.open('rb') as source:
            shutil.copyfileobj(source, target)
    except FileExistsError:
        if backup.read_bytes() != path.read_bytes():
            raise ValueError('同秒备份已存在且内容不同，请稍后重跑')
    backup.chmod(backup.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    return backup


def apply_migration(path, config, body, disabled):
    backup = _backup(path)
    print(f'只读备份：{backup}')
    encoded = json.dumps(config['subscriptions'], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    request_id = hashlib.sha256(encoded.encode()).hexdigest()[:32]
    projects = ProjectStore()
    objective = '由旧订阅迁入的关注方向'
    if disabled:
        objective += '；跳过未启用订阅：'+ '、'.join(disabled)
    project = projects.create(dict(title='关注方向（迁入）', objective=objective, request_id=request_id))
    store = DirectionStore(projects)
    created_version = None
    try:
        direction = store.create_draft(project['id'], body, source='migrated', request_id=request_id)
        if not direction['replayed']:
            created_version = direction['version']
        if direction['version'] != 1:
            raise ProjectConflict('迁入目标已有其他方向版本，未覆盖')
        if direction['status'] == 'draft':
            store.confirm(project['id'], 1, project['revision'])
        elif direction['status'] != 'active':
            raise ProjectConflict('原迁入版本已取消或被替换，未重新激活')
        actual = store.get(project['id'], 1)['body']
        verify_counts(body, actual)
    except Exception:
        # 只撤销本次新写的数据；幂等重跑绝不删除此前已经存在的课题。
        if created_version is not None or not project['replayed']:
            with projects.connection() as conn:
                conn.execute('BEGIN IMMEDIATE')
                if created_version is not None:
                    conn.execute('DELETE FROM project_directions WHERE project_id=? AND version=?',
                                 (project['id'], created_version))
                if not project['replayed']:
                    conn.execute('DELETE FROM research_projects WHERE id=?', (project['id'],))
        raise
    print(f'对数一致：{counts(actual)}；课题 {project["id"]}，方向版本 1')


def main(argv=None):
    parser = argparse.ArgumentParser(description='将旧订阅迁入课题方向（默认仅试跑）')
    parser.add_argument('--config')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    try:
        path = ad._config_path(args.config)
        with ad._CONFIG_LOCK:
            config = ad._load(path)
            body, disabled = migration_body(config)
            n, m, k = counts(body)
            print(f'{n} 条订阅 → 1 个新课题「关注方向（迁入）」、{n} 个方向、{m} 条检索式、{k} 个分类')
            for direction in body['directions']:
                print(f'  {direction["tag"]}：{len(direction["lanes"])} 条检索式；分类 {", ".join(direction["categories"])}')
                for lane in direction['lanes']:
                    print(f'    {lane["query_en"]}')
            for name in disabled:
                print(f'  跳过未启用订阅：{name}')
            if args.apply:
                if not body['directions']:
                    raise ValueError('没有启用的订阅，未创建空方向课题')
                apply_migration(path, config, body, disabled)
            else:
                print('试跑：未写入配置、备份或数据库')
        return 0
    except CountMismatch as exc:
        print('对数失败，已撤销本次写入：'+str(exc))
        return 2
    except Exception as exc:
        print('迁移失败：'+str(exc))
        return 3


if __name__ == '__main__':
    raise SystemExit(main())
