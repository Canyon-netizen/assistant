"""将自动推进的交付物发布为可续聊的独立会话。"""
from __future__ import annotations

import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path


def _safe_md_excerpt(text: str, limit: int = 800) -> str:
    """按完整行/词边界截断 Markdown 摘要，并闭合或清理未配对的围栏与强调符。"""
    raw = str(text or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    if not raw:
        return ''
    if len(raw) > limit:
        cut = raw[:limit]
        nl = cut.rfind('\n')
        sp = cut.rfind(' ')
        if nl >= int(limit * 0.55):
            cut = cut[:nl]
        elif sp >= int(limit * 0.7):
            cut = cut[:sp]
        raw = cut.rstrip() + '…'

    # 1. 闭合未闭合的代码围栏
    if raw.count('```') % 2 == 1:
        raw = raw + '\n```'

    # 2. 清理末行因截断产生的未闭合 ** 或行内 `（仅在非代码块末尾行处理）
    lines = raw.split('\n')
    in_fence = False
    for idx in range(len(lines) - 1):
        if lines[idx].strip().startswith('```'):
            in_fence = not in_fence
    if lines and not in_fence and not lines[-1].strip().startswith('```'):
        last = lines[-1]
        if last.count('**') % 2 == 1:
            pos = last.rfind('**')
            last = last[:pos] + last[pos + 2:]
        if last.count('`') % 2 == 1:
            pos = last.rfind('`')
            last = last[:pos] + last[pos + 1:]
        lines[-1] = last
    return '\n'.join(lines)


def build_structured_summary(*, profile, executed_units, deliverables, proposals_created,
                             plan_summary, pacing_reason, tokens_used, cache_hit_rate_pct,
                             stopped_reason):
    papers = []
    for paper in plan_summary.get('web_papers', []):
        if isinstance(paper, dict):
            papers.append({key: paper.get(key, '') for key in ('id', 'title', 'year', 'url')})
    papers = papers[:8]
    tracks = list(dict.fromkeys(u.get('track', '') for u in executed_units if u.get('track')))
    what = '；'.join(u.get('title', u.get('unit_id', '研究问题')) for u in executed_units)
    papers_desc = (f"联网新论文 {len(papers)} 篇：" + '、'.join(str(p['title']) for p in papers)
                   if papers else '联网新论文 0 篇')
    how = (f"触发：{profile.get('pacing_mode', 'auto')} / {pacing_reason}；"
           f"API 档案：{profile.get('profile_id', '')}；模型：{profile.get('model', '')}；"
           f"{papers_desc}；阶段/算子：" + '、'.join(u.get('operator_id', '') for u in executed_units) +
           f"；缓存命中率 {cache_hit_rate_pct}%；消耗 Token {tokens_used}。")
    unit_blocks = []
    for u in executed_units:
        utitle = str(u.get('title') or '').strip()
        excerpt = _safe_md_excerpt(u.get('output', ''), limit=800)
        if utitle and excerpt:
            unit_blocks.append(f"#### {utitle}\n\n{excerpt}")
        elif utitle or excerpt:
            unit_blocks.append(utitle or excerpt)
    result = '\n\n'.join(unit_blocks)
    next_step = ('在科研雷达把候选作为探索线索，核对同任务证据后审阅预实验。'
                 if 'new_problem_plan' in tracks else '审阅交付物，选择最小实验并继续追问。')
    result += (f"\n\n交付物 {len(deliverables)} 个，新增提案 {proposals_created} 个；"
               f"停止原因：{stopped_reason or '本轮完成'}。下一步：{next_step}")
    markdown = (f"## 📌 AutoResearch 推进总结\n\n### 1. 推进的任务 / 问题是什么\n\n{what}"
                f"\n\n### 2. 如何推进的\n\n{how}\n\n### 3. 推进结果是什么\n\n{result}")
    return dict(what=what, how=how, result=result, web_papers=papers, tracks=tracks, markdown=markdown)


def publish_run_to_session(data_dir, *, profile, executed_units, deliverables, proposals_created,
                           plan_summary, pacing_reason, tokens_used, cache_hit_rate_pct,
                           stopped_reason, now_ts=None):
    from app.backend.session import SessionStore

    now = time.time() if now_ts is None else now_ts
    store = SessionStore(Path(data_dir) / 'sessions')
    summary = build_structured_summary(
        profile=profile, executed_units=executed_units, deliverables=deliverables,
        proposals_created=proposals_created, plan_summary=plan_summary, pacing_reason=pacing_reason,
        tokens_used=tokens_used, cache_hit_rate_pct=cache_hit_rate_pct, stopped_reason=stopped_reason)
    project_ids = {u.get('project_id', '') for u in executed_units}
    project_id = next(iter(project_ids)) if len(project_ids) == 1 else ''
    binding = None
    if project_id and re.fullmatch(r'[a-fA-F0-9]{32}', project_id):
        db = Path(data_dir) / 'research_projects.db'
        try:
            with sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True) as conn:
                row = conn.execute("SELECT title FROM research_projects WHERE id=? AND status='active'",
                                   (project_id,)).fetchone()
            if row:
                binding = dict(id=project_id, title_at_bind=row[0])
        except sqlite3.Error:
            pass
    kind = 'new_problem_plan' if 'new_problem_plan' in summary['tracks'] or any(
        u.get('operator_id') in ('problem_discovery', 'plan_redteam_finalize') for u in executed_units) else 'project_advance'
    mode = profile.get('session_mode', 'new_thread')
    fallback = ''
    # 同一存储锁覆盖空闲检查和追加，避免检查后用户消息插入。
    with store._lock:
        session = None
        if mode == 'append_session':
            session = store.load(profile.get('target_session_id', ''))
            if not session:
                fallback = 'target_session_missing'
            elif session.get('archived'):
                fallback = 'target_session_archived'
            else:
                try:
                    updated = session.get('updated_at', '')
                    stamp = datetime.fromisoformat(updated).timestamp() if isinstance(updated, str) else float(updated)
                    if now - stamp <= profile.get('yield_cooldown_seconds', 180):
                        fallback = 'target_session_active'
                except (ValueError, TypeError):
                    fallback = 'target_session_active'
            if fallback:
                session = None
        elif mode == 'reuse_project_thread':
            candidates = store.list(origin='autoresearch', include_archived=False, limit=1000)
            candidates.sort(key=lambda s: s.get('updated_at') or '', reverse=True)
            for candidate in candidates:
                meta = candidate.get('autoresearch') or {}
                if (meta.get('project_id') == project_id if project_id else meta.get('kind') == kind):
                    session = store.load(candidate['id'])
                    break
        created = session is None
        metadata = dict(origin='autoresearch', profile_id=profile.get('profile_id', ''),
                        project_id=project_id, kind=kind, tokens_used=tokens_used, updated_at=now,
                        **{k: summary[k] for k in ('what', 'how', 'result', 'web_papers')})
        if created:
            topic = binding['title_at_bind'] if binding else summary['what'][:60]
            title = '[AutoResearch] ' + ('新问题探索' if kind == 'new_problem_plan' else '课题推进') + ' · ' + topic
            session = store.create(title=title, research_project=binding, autoresearch=metadata)
            if session is None:
                raise OSError('创建推进会话失败')
            if store.append_message(session['id'], 'user', f"自动触发：{pacing_reason}。目标：{summary['what']}") is None:
                raise OSError('写入推进背景失败')
        else:
            session['autoresearch'] = metadata
            if not store.save(session):
                raise OSError('更新推进元数据失败')
        content = summary['markdown'] + '\n\n---\n\n' + '\n\n'.join(
            f"### {u.get('title', '')} · {u.get('operator_id', '')}\n\n{u.get('output', '')}"
            for u in executed_units)
        saved = store.append_message(session['id'], 'assistant', content, autoresearch=True,
                                     model=profile.get('model', ''))
        if saved is None:
            raise OSError('写入推进正文失败')
        return dict(session_id=saved['id'], session_title=saved['title'],
                    session_mode_used='new_thread' if created else mode, created_new=created,
                    fallback_reason=fallback, summary=summary)
