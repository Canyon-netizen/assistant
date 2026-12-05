"""语义化 Skill / Workflow 提取引擎（识别 DirectLLM 工具与参数绑定，显式披露不可转换项，支持可选 LLM 摘要）。"""
from __future__ import annotations

import json
import re
from dataclasses import asdict
from typing import Any

import yaml

from .importers import parse_skill_markdown, slug, workflow_preview
from .schema import AssetValidationError, canonical_asset_hash, redact_secrets

# DirectLLM / ResearchHarness 可识别并结构化映射的便携工具白名单
_PORTABLE_TOOL_SPECS = {
    'read_file': {'arg_keys': ('path',), 'label': '读取工作区文件'},
    'list_files': {'arg_keys': ('directory', 'path', 'pattern'), 'label': '列出工作区文件'},
    'search_text': {'arg_keys': ('query', 'pattern', 'path'), 'label': '检索工作区文本'},
    'write_file': {'arg_keys': ('path',), 'label': '写入工作区文件'},
    'search_local_papers': {'arg_keys': ('query', 'limit'), 'label': '检索本地论文库'},
    'read_paper_section': {'arg_keys': ('paper_id', 'section_query'), 'label': '精读论文小节'},
    'search_academic_web': {'arg_keys': ('query', 'limit'), 'label': '学术联网检索'},
    'verify_citation': {'arg_keys': ('doi', 'arxiv_id', 'title'), 'label': '核验文献引用'},
    'run_research_skill': {'arg_keys': ('skill_name', 'text'), 'label': '执行科研技能'},
}


def _text(value: Any) -> str:
    return redact_secrets(json.dumps(value, ensure_ascii=False, default=str))


def _param_key(raw: str, existing: dict[str, dict]) -> str:
    base = re.sub(r'[^a-zA-Z0-9_]+', '_', str(raw or 'input')).strip('_').lower() or 'input'
    if not base[0].isalpha():
        base = 'p_' + base
    candidate = base[:40]
    idx = 2
    while candidate in existing:
        candidate = f'{base[:34]}_{idx}'
        idx += 1
    return candidate


def _extract_tool_call(item: dict) -> tuple[str, dict]:
    """统一提取 skill/name/tool/tool_name 与对应参数字典。"""
    tool_name = ''
    for key in ('skill', 'tool', 'tool_name', 'name'):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            tool_name = val.strip()
            break
    raw_args = item.get('arguments')
    if not isinstance(raw_args, dict):
        raw_args = item.get('args') if isinstance(item.get('args'), dict) else (
            item.get('params') if isinstance(item.get('params'), dict) else {}
        )
    # 兼容 run_research_skill 内部嵌套 skill_name
    if tool_name == 'run_research_skill' and isinstance(raw_args.get('skill_name'), str):
        tool_name = raw_args['skill_name'].strip()
        raw_args = {k: v for k, v in raw_args.items() if k != 'skill_name'}
    return tool_name, raw_args


def _maybe_refine_with_llm(llm_client: Any, *, kind: str, draft_summary: str) -> dict:
    """若调用方显式注入了 llm_client，则安全调用并仅采纳结构化校验后的标题/描述。"""
    if llm_client is None:
        return {}
    prompt = (
        f'请根据以下已脱敏的{kind}提取草稿，返回严格 JSON：{{"description":"<=120字简介","notes":["要点"]}}。\n'
        + redact_secrets(draft_summary)[:3000]
    )
    try:
        raw_text = ''
        if callable(getattr(llm_client, 'chat_full', None)):
            reply = llm_client.chat_full('你是结构化资产整理助手，只输出 JSON。', prompt)
            raw_text = reply.get('text', '') if isinstance(reply, dict) else str(reply)
        elif callable(getattr(llm_client, 'chat', None)):
            raw_text = str(llm_client.chat(prompt))
        elif callable(llm_client):
            raw_text = str(llm_client(prompt))
        match = re.search(r'\{[\s\S]*\}', raw_text)
        if not match:
            return {}
        parsed = json.loads(match.group(0))
        if not isinstance(parsed, dict):
            return {}
        out: dict[str, Any] = {}
        if isinstance(parsed.get('description'), str) and parsed['description'].strip():
            out['description'] = redact_secrets(parsed['description'].strip())[:240]
        if isinstance(parsed.get('notes'), list):
            out['notes'] = [redact_secrets(str(x).strip())[:200] for x in parsed['notes'] if str(x).strip()][:8]
        return out
    except Exception:
        return {}


def extract_skill_from_messages(
    messages: list[dict],
    *,
    name: str = '',
    description: str = '',
    source_origin: str = 'chat_session',
    llm_client: Any = None,
):
    if not messages:
        raise AssetValidationError('没有可提取的消息')
    user_goals: list[str] = []
    assistant_conclusions: list[str] = []
    observed_tools: list[tuple[str, dict]] = []
    params_schema: dict[str, dict] = {}
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = str(m.get('role', '')).lower()
        content = redact_secrets(str(m.get('content', '') or '')).strip()
        if role == 'user' and content:
            user_goals.append(content)
        elif role == 'assistant' and content:
            assistant_conclusions.append(content)
        traces = m.get('tool_trace') or m.get('tool_events') or []
        if isinstance(traces, dict):
            traces = [traces]
        for tr in traces:
            if not isinstance(tr, dict):
                continue
            tname, targs = _extract_tool_call(tr)
            if tname:
                observed_tools.append((tname, targs))
                for ak, av in targs.items():
                    if isinstance(av, (str, int, float, bool)) and ak not in params_schema:
                        params_schema[ak] = {
                            'type': 'string' if isinstance(av, str) else 'number',
                            'default': redact_secrets(str(av))[:120],
                            'description': f'来自工具 {tname} 的参数 {ak}',
                        }

    refined = _maybe_refine_with_llm(
        llm_client, kind='skill',
        draft_summary=f'goals={user_goals[:3]} tools={[t for t, _ in observed_tools]}',
    )
    eff_desc = redact_secrets(refined.get('description') or description or (user_goals[0][:120] if user_goals else '从历史会话提取的可复用技能'))
    allowed_tools = list(dict.fromkeys(t for t, _ in observed_tools))
    frontmatter: dict[str, Any] = {
        'name': name or 'extracted-skill',
        'description': eff_desc,
    }
    if allowed_tools:
        frontmatter['allowed-tools'] = allowed_tools
    sections = ['# 可复用任务 SOP', '', '## 目标与输入参数']
    if user_goals:
        sections.extend(f'- {g}' for g in user_goals[:5])
    else:
        sections.append('- 根据用户输入明确任务范围、验收口径与权限边界。')
    if params_schema:
        sections.extend(['', '### 识别的参数槽位'])
        for pk, ps in params_schema.items():
            sections.append(f'- `{{{{{pk}}}}}`：{ps["description"]}（示例：`{ps["default"]}`）')
    if observed_tools:
        sections.extend(['', '## 推荐工具执行序'])
        for idx, (tname, targs) in enumerate(observed_tools, 1):
            bound = {k: f'{{{{{k}}}}}' if k in params_schema else redact_secrets(str(v)) for k, v in targs.items()}
            sections.append(f'{idx}. 调用 `{tname}`，参数：`{json.dumps(bound, ensure_ascii=False)}`')
    if assistant_conclusions:
        sections.extend(['', '## 参考输出与核验要点'])
        sections.extend(f'- {c[:400]}' for c in assistant_conclusions[:3])
    if refined.get('notes'):
        sections.extend(['', '## 补充规范'])
        sections.extend(f'- {n}' for n in refined['notes'])
    sections.extend(['', '## 安全与校验约束', '- 历史执行参数已脱敏并参数化；运行前须核对实际输入与权限范围。'])
    text = '---\n' + yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False) + '---\n' + '\n'.join(sections) + '\n'
    result = parse_skill_markdown(text, source_origin=redact_secrets(source_origin), source_format='extracted_chat')
    result.asset.params = params_schema
    result.asset.content_sha256 = canonical_asset_hash(asdict(result.asset))
    result.warnings.append('对话与工具参数已经脱敏并参数化；历史结果不能替代本次验证')
    return result


def extract_skill_from_task_envelope(envelope: dict, *, name: str = '', llm_client: Any = None):
    if not isinstance(envelope, dict) or not (envelope.get('goal') or envelope.get('plan_steps') or envelope.get('tool_events')):
        raise AssetValidationError('任务信封缺少可提取的目标、计划或工具事件')
    goal = redact_secrets(str(envelope.get('goal') or envelope.get('objective') or ''))
    decisions = [redact_secrets(str(x)) for x in (envelope.get('decisions') or [])]
    constraints = [redact_secrets(str(x)) for x in (envelope.get('constraints') or [])]
    plan_steps = [redact_secrets(str(x)) for x in (envelope.get('plan_steps') or [])]
    synth_messages = [
        {'role': 'user', 'content': goal or '执行跨 CLI 迁移任务'},
        {
            'role': 'assistant',
            'content': '\n'.join(
                ([f'计划步骤：{"；".join(plan_steps)}'] if plan_steps else [])
                + ([f'关键决策：{"；".join(decisions)}'] if decisions else [])
                + ([f'约束条件：{"；".join(constraints)}'] if constraints else [])
            ),
            'tool_events': list(envelope.get('tool_events') or []),
        },
    ]
    result = extract_skill_from_messages(
        synth_messages,
        name=name or 'extracted-task-skill',
        description=goal[:160],
        source_origin='task_envelope',
        llm_client=llm_client,
    )
    result.asset.source_format = 'extracted_task'
    result.asset.content_sha256 = canonical_asset_hash(asdict(result.asset))
    return result


def extract_workflow_from_messages(
    messages: list[dict],
    *,
    name: str = '',
    description: str = '',
    registered_skills: set[str] | None = None,
    source_origin: str = 'chat_session',
    allow_lossy: bool = False,
    llm_client: Any = None,
):
    if not messages:
        raise AssetValidationError('没有可提取的消息')
    reg_skills = set(registered_skills or ())
    params_schema: dict[str, dict] = {}
    steps: list[dict] = []
    unconvertible: list[dict] = []
    loss_disclosure: list[str] = []

    def bind_args(tool_name: str, raw_args: dict) -> dict[str, Any]:
        bound: dict[str, Any] = {}
        spec_keys = _PORTABLE_TOOL_SPECS.get(tool_name, {}).get('arg_keys', ())
        for ak, av in (raw_args or {}).items():
            if isinstance(av, (str, int, float, bool)):
                pname = _param_key(ak, params_schema)
                params_schema[pname] = {
                    'type': 'string' if isinstance(av, str) else 'number',
                    'required': False,
                    'default': redact_secrets(str(av))[:200],
                    'description': f'工具 {tool_name} 的参数 {ak}',
                }
                bound[ak] = '${' + pname + '}'
            elif ak in spec_keys:
                pname = _param_key(ak, params_schema)
                params_schema[pname] = {
                    'type': 'string',
                    'required': False,
                    'default': _text(av)[:200],
                    'description': f'工具 {tool_name} 的结构化参数 {ak}',
                }
                bound[ak] = '${' + pname + '}'
        return bound

    for message in messages:
        if not isinstance(message, dict):
            continue
        traces = message.get('tool_trace')
        if traces is None:
            traces = message.get('tool_events')
        if isinstance(traces, dict):
            traces = [traces]
        if traces:
            for item in traces:
                if not isinstance(item, dict):
                    continue
                if item.get('kind') == 'last_result':
                    # 迁移信封末尾的摘要快照不是可重放工具调用，跳过以免伪装成步骤
                    continue
                tname, targs = _extract_tool_call(item)
                if not tname:
                    unconvertible.append({'event': _text(item)[:200], 'reason': '缺少可识别的 skill/tool 名称'})
                    loss_disclosure.append(f'忽略无法识别工具名的历史事件：{_text(item)[:120]}')
                    continue
                bound = bind_args(tname, targs)
                depends = [steps[-1]['id']] if steps else []
                if tname in reg_skills:
                    steps.append({
                        'id': f'step_{len(steps) + 1}',
                        'type': 'skill',
                        'skill': tname,
                        'params': bound,
                        'depends_on': depends,
                    })
                elif tname in _PORTABLE_TOOL_SPECS:
                    label = _PORTABLE_TOOL_SPECS[tname]['label']
                    prompt_parts = [f'使用便携工作区工具 `{tname}`（{label}）']
                    if bound:
                        prompt_parts.append('参数绑定：' + json.dumps(bound, ensure_ascii=False))
                    steps.append({
                        'id': f'step_{len(steps) + 1}',
                        'type': 'prompt',
                        'prompt': '；'.join(prompt_parts),
                        'depends_on': depends,
                    })
                    loss_disclosure.append(
                        f'DirectLLM 工具 `{tname}` 非运行时 skill，已保留语义与参数绑定（{list(bound.keys())}）并映射为可移植步骤。'
                    )
                else:
                    unconvertible.append({'tool': tname, 'args': _text(targs)[:160], 'reason': '未注册技能且不在便携工具清单中'})
                    loss_disclosure.append(
                        f'工具 `{tname}` 未注册且无法无损映射为便携工作流步骤（未隐瞒包装为普通 prompt）。'
                    )
                    if allow_lossy:
                        steps.append({
                            'id': f'step_{len(steps) + 1}',
                            'type': 'prompt',
                            'prompt': f'[有损降级] 手工复核并替代原工具 `{tname}`（参数：{_text(targs)[:160]}）',
                            'depends_on': depends,
                        })
        else:
            content = redact_secrets(str(message.get('content', '') or '')).strip()
            if content:
                depends = [steps[-1]['id']] if steps else []
                steps.append({
                    'id': f'step_{len(steps) + 1}',
                    'type': 'prompt',
                    'prompt': content,
                    'depends_on': depends,
                })

    refined = _maybe_refine_with_llm(
        llm_client, kind='workflow',
        draft_summary=f'steps={len(steps)} params={list(params_schema.keys())} unconvertible={len(unconvertible)}',
    )
    eff_desc = redact_secrets(refined.get('description') or description or '从会话或任务轨迹提取的参数化工作流')

    if not steps:
        # 绝不伪造空壳步骤：明确返回 can_commit=False 并完整披露不可转换原因
        placeholder_steps = [{'id': 'step_1', 'type': 'prompt', 'prompt': '无可自动转换步骤，请开启有损转换或先注册对应技能'}]
        result = workflow_preview(
            {'name': slug(name or 'extracted-workflow'), 'description': eff_desc, 'params': params_schema, 'steps': placeholder_steps},
            redact_secrets(source_origin),
            'extracted_chat',
            '',
        )
        result.can_commit = False
        result.unsupported_nodes.extend(unconvertible)
        result.loss_disclosure.extend(loss_disclosure or ['历史记录中无可用且可转换的步骤'])
        result.warnings.append('无可无损转换的执行步骤，已阻断直接入库；可注册对应技能或显式勾选有损转换。')
        return result

    result = workflow_preview(
        {'name': slug(name or 'extracted-workflow'), 'description': eff_desc, 'params': params_schema, 'steps': steps},
        redact_secrets(source_origin),
        'extracted_chat',
        '',
    )
    result.unsupported_nodes.extend(unconvertible)
    result.loss_disclosure.extend(loss_disclosure)
    if unconvertible and not allow_lossy:
        result.warnings.append(f'已跳过 {len(unconvertible)} 个无法映射的工具事件（见 unsupported_nodes 与 loss_disclosure）')
    result.warnings.append('工具参数已脱敏并生成参数绑定（params）；试跑前请确认默认值')
    return result


def extract_workflow_from_task_envelope(
    envelope: dict,
    *,
    name: str = '',
    registered_skills: set[str] | None = None,
    allow_lossy: bool = False,
    llm_client: Any = None,
):
    if not isinstance(envelope, dict):
        raise AssetValidationError('任务信封必须为对象')
    messages: list[dict] = []
    goal = redact_secrets(str(envelope.get('goal') or envelope.get('objective') or '')).strip()
    plan_steps = [redact_secrets(str(p)).strip() for p in (envelope.get('plan_steps') or []) if str(p).strip()]
    tool_events = [e for e in (envelope.get('tool_events') or []) if isinstance(e, dict)]
    if tool_events:
        messages.append({'tool_events': tool_events})
    for step_text in plan_steps:
        messages.append({'content': step_text})
    if not messages and goal:
        messages.append({'content': goal})
    result = extract_workflow_from_messages(
        messages,
        name=name or 'extracted-task-workflow',
        description=goal[:200],
        registered_skills=registered_skills,
        source_origin='task_envelope',
        allow_lossy=allow_lossy,
        llm_client=llm_client,
    )
    result.asset.source_format = 'extracted_task'
    result.asset.content_sha256 = canonical_asset_hash(asdict(result.asset))
    return result
