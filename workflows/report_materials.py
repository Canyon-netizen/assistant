"""用户明确选择后，把批准时的文献材料加入实际报告快照；不重读论文或输入目录。"""
import base64
import copy
import hashlib
import json

from core.report_delivery import MAX_DELIVERY_BYTES, MAX_SOURCE_BYTES, MAX_SOURCES


def selected(name, context, enabled):
    if type(enabled) is not bool:
        raise ValueError('report_literature 须为布尔值')
    if not enabled:
        return None
    if name != 'experiment_report' or context is None:
        raise ValueError('文献材料入包只支持明确关联任务的实验报告')
    from workflows.history import _task_context
    frozen = _task_context(context)
    material = (frozen.get('plan') or {}).get('literature')
    if material is None:
        raise ValueError('该任务没有批准时文献材料，不能附加或猜测来源')
    # _task_context 验证身份、有限材料和指纹；返回历史副本，不接触当前库。
    return material


def attach(result, material, task_id):
    """只改返回副本，完整材料由现有 ZIP 守卫交付；未保存不能声称下载包成功。"""
    if not isinstance(result, dict) or result.get('error'):
        return result
    from app.backend.project_materials import validate
    material = validate(material, material['packet']['project_id'])
    delivery = result.get('report_delivery')
    if (not isinstance(result.get('markdown'), str) or not result['markdown'].strip()
            or not isinstance(delivery, dict) or set(delivery) != {'directory','files','manifest'}
            or not isinstance(delivery['files'], list) or not isinstance(delivery['manifest'], list)):
        raise ValueError('报告没有完整的材料交付快照，不能附加文献来源')
    raw = (json.dumps(material, ensure_ascii=False, indent=2, allow_nan=False)+'\n').encode('utf-8')
    name = 'task-literature-'+material['sha256']+'.json'
    if len(delivery['files']) >= MAX_SOURCES or len(delivery['manifest']) >= MAX_SOURCES:
        raise ValueError('加入任务文献后超过 100 项材料上限')
    for item in delivery['files']+delivery['manifest']:
        path = item.get('path') if isinstance(item, dict) else None
        if not isinstance(path, str):
            raise ValueError('原报告材料路径非法')
        if path.casefold() == name.casefold() or path.casefold().startswith(name.casefold()+'/'):
            raise ValueError('报告输入与任务文献材料名称冲突；未覆盖原材料')
    total = len(raw)
    if len(raw) > MAX_SOURCE_BYTES:
        raise ValueError('任务文献材料超过单项交付上限')
    for item in delivery['files']:
        encoded = item.get('data')
        if not isinstance(encoded, str) or len(encoded) > (MAX_SOURCE_BYTES+2)*4//3:
            raise ValueError('原报告材料大小或编码非法')
        data = base64.b64decode(encoded, validate=True)
        if len(data) > MAX_SOURCE_BYTES:
            raise ValueError('原报告材料超过单项交付上限')
        total += len(data)
        if total > MAX_DELIVERY_BYTES:
            raise ValueError('加入任务文献后超过 16 MiB 材料上限')
    out = copy.deepcopy(result)
    digest = hashlib.sha256(raw).hexdigest()
    source = dict(path=name,sha256=digest,size_bytes=len(raw),state='ok',reason='')
    out['report_delivery']['files'].append(dict(path=name,sha256=digest,data=base64.b64encode(raw).decode('ascii')))
    out['report_delivery']['manifest'].append(source)
    out['sources'] = list(out.get('sources') or [])+[dict(source)]
    packet = material['packet']
    out['task_literature'] = dict(state='prepared',task_id=task_id,material_sha256=material['sha256'],
        file_sha256=digest,path=name,papers=len(packet['papers']),excerpts=len(packet.get('excerpts',[])),scope='approved_background_only')
    # 这是背景附件，不改变 assets_total、missing、warnings 或实验章节的缺失判定。
    from core.report_compose import fenced
    notes = ['\n## 用户选择纳入的批准时文献材料\n',
        '来源是本次受理时固定的科研任务材料；不是当前论文库重新检索结果。摘要、备注和索引文本选段只是背景；索引可能含生成摘要或提取缺陷，未作 PDF 保真或事实核查。不据此补齐配置、指标或宣称实验已完成。',
        f"任务：`{task_id}`；材料 SHA-256：`{material['sha256']}`。",
        f"材料快照：[{name}]({delivery['directory']}/{name})；文件 SHA-256：`{digest}`。原始 JSON 与来源清单随材料包保存，实际交付以下载项为准。"]
    for paper in packet['papers']:
        notes.append(fenced(paper['label']+' · '+paper['title']+' · '+paper['paper_id']))
    for excerpt in packet.get('excerpts',[]):
        notes += [f"{excerpt['label']} · {excerpt['paper_label']} · 块 {excerpt['chunk_id']} · 原始字符 {excerpt['start']}–{excerpt['end']}（末端不含）",fenced(excerpt['text'])]
    out['markdown'] += '\n\n'.join(notes)+'\n'
    return out
