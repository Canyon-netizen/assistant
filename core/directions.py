"""课题方向契约与只读画像；缺少库或表时保留旧读取路径。"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from core.paths import data_path

logger = logging.getLogger(__name__)

ARXIV_CATEGORY_WHITELIST = (
    'cs.AI', 'cs.CL', 'cs.CV', 'cs.LG', 'cs.MA', 'cs.RO', 'cs.IR', 'cs.NE',
    'cs.CR', 'cs.DC', 'cs.HC', 'cs.GT', 'cs.SE', 'stat.ML', 'eess.AS', 'eess.IV',
    'math.OC', 'q-bio.NC',
)


def _text(value, label, minimum, maximum):
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise ValueError(f'{label} 须为 {minimum} 至 {maximum} 字符的文本')
    return value.strip()


def validate_body(body) -> dict:
    if not isinstance(body, dict):
        raise ValueError('方向正文须为对象')
    directions = body.get('directions')
    if not isinstance(directions, list) or not 1 <= len(directions) <= 8:
        raise ValueError('directions 须包含 1 至 8 个方向')
    result, tags = [], set()
    for i, item in enumerate(directions, 1):
        label = f'directions[{i}]'
        if not isinstance(item, dict):
            raise ValueError(f'{label} 须为对象')
        tag = _text(item.get('tag'), label+'.tag', 1, 40)
        if '/' in tag or tag in tags:
            raise ValueError(f'{label}.tag 不得含 /，且课题内须唯一')
        tags.add(tag)
        description = _text(item.get('description'), label+'.description', 1, 300)
        categories = item.get('categories', [])
        if not isinstance(categories, list) or len(categories) > 10:
            raise ValueError(f'{label}.categories 须为至多 10 个分类')
        categories = [_text(c, label+'.categories', 1, 40) for c in categories]
        if any(not re.fullmatch(r'[A-Za-z][A-Za-z0-9.-]{0,39}', c) for c in categories):
            raise ValueError(f'{label}.categories 分类格式不合法')
        lanes = item.get('lanes')
        if not isinstance(lanes, list) or not 1 <= len(lanes) <= 6:
            raise ValueError(f'{label}.lanes 须包含 1 至 6 条检索式')
        normalized = []
        for j, lane in enumerate(lanes, 1):
            if not isinstance(lane, dict) or lane.get('kind', 'keyword') != 'keyword':
                raise ValueError(f'{label}.lanes[{j}] 须为 keyword 对象')
            query = _text(lane.get('query_en'), f'{label}.lanes[{j}].query_en', 1, 300)
            requirement = lane.get('requirement', '')
            if not isinstance(requirement, str):
                raise ValueError(f'{label}.lanes[{j}].requirement 须为文本')
            normalized.append(dict(lane_id=f'{tag}/k{j}', kind='keyword', query_en=query,
                                   requirement=requirement.strip()))
        exclude = item.get('exclude', [])
        if not isinstance(exclude, list) or len(exclude) > 20:
            raise ValueError(f'{label}.exclude 须为至多 20 项')
        exclude = [_text(x, label+'.exclude', 1, 60) for x in exclude]
        result.append(dict(tag=tag, description=description, categories=list(dict.fromkeys(categories)),
                           lanes=normalized, exclude=exclude))
    return dict(directions=result, note=_text(body.get('note', ''), 'note', 0, 500))


def active_rows(path=None):
    """只读返回 active 行，body 为规整对象；坏记录记录原因并跳过。"""
    path = Path(path) if path is not None else data_path('research_projects.db')
    if not path.exists():
        return []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("""SELECT d.*, p.title FROM project_directions d
                JOIN research_projects p ON p.id=d.project_id
                WHERE p.status='active' AND d.status='active'
                ORDER BY p.created_at,p.id,d.version""").fetchall()
    except sqlite3.OperationalError as exc:
        if str(exc).startswith('no such table:'):
            return []
        raise
    valid = []
    for row in rows:
        try:
            body = validate_body(json.loads(row['body']))
        except (ValueError, TypeError) as exc:
            logger.warning('跳过无效课题方向 project_id=%s version=%s：%s',
                           row['project_id'], row['version'], exc)
            continue
        valid.append(dict(row, body=body))
    return valid


def active_profiles(path=None) -> list[dict]:
    profiles, used = [], set()
    rows = active_rows(path)
    # 先保留原名，避免自动后缀挤占另一课题本来叫 X-2 的方向。
    bodies = [row['body'] for row in rows]
    reserved = {d['tag'] for body in bodies for d in body['directions']}
    for row, body in zip(rows, bodies):
        for direction in body['directions']:
            tag, suffix = direction['tag'], 2
            if tag in used:
                while f'{tag}-{suffix}' in used or f'{tag}-{suffix}' in reserved:
                    suffix += 1
                tag = f'{tag}-{suffix}'
            used.add(tag)
            lanes = [dict(lane, lane_id=f'{tag}/k{i}') for i, lane in enumerate(direction['lanes'], 1)]
            profiles.append(dict(direction, tag=tag, lanes=lanes,
                                 project_id=row['project_id'], version=row['version']))
    return profiles


def active_versions(path=None) -> dict[str, int]:
    return {row['project_id']: row['version'] for row in active_rows(path)}


def to_subscription(profile) -> dict:
    return dict(name=profile['tag'], keywords=[lane['query_en'] for lane in profile['lanes']],
                categories=profile['categories'], max_results=5, enabled=True,
                profile={key: profile[key] for key in ('description', 'lanes')})
