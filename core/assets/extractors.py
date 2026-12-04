"""确定性提取；LLM 注入点保留，不依赖模型可用性。"""
import json
from typing import Any

from .importers import parse_skill_markdown, slug, workflow_preview
from .schema import AssetValidationError, redact_secrets


def _text(value):
    return redact_secrets(json.dumps(value, ensure_ascii=False, default=str))


def extract_skill_from_messages(messages: list[dict], *, name='', description='', source_origin='chat_session', llm_client: Any = None):
    if not messages:
        raise AssetValidationError('没有可提取的消息')
    import yaml
    body = '\n\n'.join(f"### 阶段 {i}\n{_text(m)}" for i, m in enumerate(messages, 1))
    text = '---\n' + yaml.safe_dump({'name': name or 'extracted-skill', 'description': description}, allow_unicode=True) + '---\n'
    text += '# 可复用任务 SOP\n\n## 目标与前置条件\n根据以下用户目标确认输入、环境与权限。\n\n## 步骤与示例\n' + body
    text += '\n\n## 注意事项\n历史工具调用仅作示例；执行前重新确认参数、权限与校验结果。'
    result = parse_skill_markdown(text, source_origin=redact_secrets(source_origin), source_format='extracted_chat')
    result.warnings.append('对话与工具参数已经脱敏；历史结果不能替代本次验证')
    return result


def extract_skill_from_task_envelope(envelope: dict, *, name='', llm_client: Any = None):
    result = extract_skill_from_messages([envelope], name=name, source_origin='task_envelope', llm_client=llm_client)
    result.asset.source_format = 'extracted_task'
    from dataclasses import asdict
    from .schema import canonical_asset_hash
    result.asset.content_sha256 = canonical_asset_hash(asdict(result.asset))
    return result


def extract_workflow_from_messages(messages: list[dict], *, name='', description='', registered_skills: set[str] | None = None, source_origin='chat_session', llm_client: Any = None):
    if not messages:
        raise AssetValidationError('没有可提取的消息')
    steps = []
    for message in messages:
        traces = message.get('tool_trace', [])
        traces = traces if isinstance(traces, list) else [traces]
        for item in traces or [message]:
            step = {'id': f'step_{len(steps)+1}', 'depends_on': [steps[-1]['id']] if steps else []}
            skill = item.get('skill', item.get('name')) if isinstance(item, dict) else None
            if skill and skill in (registered_skills or set()):
                step.update(type='skill', skill=skill, params={})
            else:
                step.update(type='prompt', prompt='确认并执行任务步骤：' + _text(item))
            steps.append(step)
    result = workflow_preview({'name': slug(name or 'extracted-workflow'), 'description': redact_secrets(description), 'steps': steps}, redact_secrets(source_origin), 'extracted_chat', '')
    result.warnings.append('工具参数已脱敏；注册技能参数需用户重新填写确认')
    return result


def extract_workflow_from_task_envelope(envelope: dict, *, name='', registered_skills: set[str] | None = None, llm_client: Any = None):
    messages = [{'content': envelope.get('goal', envelope.get('objective', '确认任务目标'))}]
    messages += [{'content': _text(p)} for p in envelope.get('plan_steps', [])]
    messages.append({'tool_trace': envelope.get('tool_events', []), 'content': _text({k: envelope.get(k) for k in ('decisions', 'constraints', 'verification_state')})})
    return extract_workflow_from_messages(messages, name=name, registered_skills=registered_skills, source_origin='task_envelope', llm_client=llm_client)
