"""G-006-36：同一原文窗口生成、复核并单独保存修订草稿。"""
import json
import uuid
from datetime import datetime

from agents import SourceClaimReviewer
from core.claim_revision import parse_revision, parse_qualifier_patch, compose_qualifier_patch
from core.citation_groups import numeric_markers
from core.evidence_catalog import build_catalog
from prompts import get_prompt
from app.backend import claim_review as review
from app.backend.citation_audit import _prose

SCOPE = ("修订草稿仅使用原句引用的已保存片段；复核是同一模型的支持关系建议，需人工核对。"
         "原回答保留；拟替换后的其它段落未重新核查，不代表整条回答或论文科学正确。")


def _selection(message, fingerprint, body):
    report = review.cached_report(message, fingerprint)
    if report is None or body.get("report_id") != report.get("report_id"):
        raise LookupError("核查报告已改变或尚未保存，请重新打开结果")
    qualifier_edit = "qualifier_span" in body
    claims, sources, _ = review.prepare(message)
    if qualifier_edit:
        claim, _ = review.select_claim(body, message, claims)
        cid = claim["id"]
    else:
        cid = body.get("claim_id")
    if type(cid) is not int:
        raise ValueError("所选句编号无效")
    claims, sources, _ = review.prepare(message)
    claim = next((c for c in claims if c["id"] == cid), None)
    entry = next((e for e in report.get("entries", []) if isinstance(e, dict) and e.get("id") == cid), None)
    if (claim is None or entry is None or claim["reason"]
            or any(entry.get(k) != claim[k] for k in ("text", "span", "citations"))
            or (not qualifier_edit and entry.get("verdict") not in {"insufficient", "contradicted"})):
        raise ValueError("只能修订有原文且已报告证据不足或矛盾的所选句")
    selected = {n: sources[n] for n in claim["citations"]}
    ids = {s.get("paper_id") for s in selected.values() if isinstance(s.get("paper_id"), str) and s["paper_id"].strip()}
    if (message.get("scoped") is not True or len(message["content"]) > review.MAX_TEXT
            or len(ids) != 1 or any(s.get("paper_id") not in ids for s in selected.values())):
        raise ValueError("修订仅用于已保存的单篇论文定向阅读回复")
    return report, claim, entry, selected



def qualifier_patch_targets(message, claim):
    """重绑同句保存提示及原文候选；不接受客户端指定目标或模型选跨度。"""
    from app.backend.method_qualifiers import bound_entries
    entries = bound_entries(message['citation_audit']['qualifier_review'], message['content'], message['sources'])
    selected = sorted((e for e in entries if claim['span'][0] <= e['span'][0] < e['span'][1] <= claim['span'][1]), key=lambda e: e['span'])
    if not 1 <= len(selected) <= 16:
        raise ValueError('没有可绑定的局部限定目标或超过预算')
    targets, end = [], 0
    for i, e in enumerate(selected, 1):
        a, b = [n - claim['span'][0] for n in e['span']]
        candidates = [dict(n=c['n'], quote=q['raw'], source_span=q['source_span'])
                      for c in e['source_checks'] if c['state'] == 'literal_candidate' and c['n'] in claim['citations']
                      for q in c['candidates']]
        if a < end or claim['text'][a:b] != e['claim'] or not candidates:
            raise ValueError('目标重叠、原字改变或原文候选不可用')
        targets.append(dict(target_id=f't{i}', span=[a,b], text=e['claim'], kind=e['kind'], candidates=candidates))
        end = b
    return targets

def cached_revision(message, fingerprint):
    draft = message.get("claim_revision")
    if not isinstance(draft, dict) or draft.get("fingerprint") != fingerprint:
        return None
    try:
        selection = dict(report_id=draft.get("review_report_id"))
        if draft.get("mode")=="preserve_qualifier": selection["qualifier_span"]=draft.get("qualifier_span")
        else: selection["claim_id"]=draft.get("claim_id")
        _, claim, _, _ = _selection(message, fingerprint, selection)
        if draft.get("patch_protocol") == "v1":
            targets = qualifier_patch_targets(message, claim)
            if (draft.get("patch_targets") != targets or compose_qualifier_patch(claim["text"], targets, draft.get("patch_replacements")) != draft.get("proposed_text")):
                return None
        if draft.get("original_text") != claim["text"] or draft.get("original_span") != claim["span"]:
            return None
    except (ValueError, LookupError, KeyError, TypeError):
        return None
    return draft


def run_revision(body, store=None, *, preserve_qualifier=False):
    from app.backend.chat import build_llm_client
    store = store or review.get_store()
    if ('qualifier_span' in body) != preserve_qualifier:
        raise ValueError('限定编辑仅使用专用草稿入口')
    sid, index, message, fingerprint = review._target(store, body)
    report, claim, entry, sources = _selection(message, fingerprint, body)
    key = (str(store.dir.resolve()), sid, index)
    with review._guard:
        if key in review._running or len(review._running) >= 2:
            return {"status": "busy", "error": "核查或修订正在运行，请稍后重试"}
        review._running.add(key)
    try:
        try:
            client, _ = build_llm_client()
        except Exception:
            client = None
        if client is None:
            return {"status": "unavailable", "error": "当前模型不可用，未生成修订草稿"}
        qualifier_edit = "qualifier_span" in body
        prompt = get_prompt("claim_review.qualifier_patch" if qualifier_edit else "claim_review.revision")
        advisory = {k: str(entry.get(k) or "")[:800] for k in ("verdict", "reason")}
        advisory["parts"] = [{k: str(p.get(k) or "")[:2_000 if k == "text" else 800]
                              for k in ("text", "verdict", "reason")}
                             for p in (entry.get("parts") or [])[:8] if isinstance(p, dict)]
        payload = {"claim": {k: claim[k] for k in ("id", "text", "citations")},
                   "review_advice": advisory, "evidence_catalog": build_catalog(sources, claim["citations"])}
        if qualifier_edit:
            targets = qualifier_patch_targets(message, claim)
            payload['editing_intent'] = '用户希望按原文保留范围措辞的草稿，不预判原句科学错误'
            payload['patch_targets'] = targets
        try:
            output = client.chat_full(system=("仅根据提供原文返回指定短语的JSON替换草稿，不重写整句。" if qualifier_edit else "仅根据提供原文修订一个句子，返回JSON草稿。"),
                user=prompt.render(payload=json.dumps(payload, ensure_ascii=False)),
                temperature=0.0, thinking=False, max_tokens=4096)
            if qualifier_edit:
                text, replacements = parse_qualifier_patch(output, claim["text"], targets)
            else:
                text = parse_revision(output)
            markers = numeric_markers(_prose(text))
            citations = sorted({n for m in markers for n in m["numbers"]})
            if (not citations or any(m["reason"] for m in markers)
                    or not set(citations).issubset(claim["citations"]) or text == claim["text"]):
                raise ValueError("修订未改变原句，或引用缺失/编号不属于原句来源")
        except Exception:
            return {"status": "invalid", "error": "模型未返回有效修订（可能截断、引用错误或未改写），未保存草稿"}
        candidate = dict(id=claim["id"], text=text, span=[0, len(text)], citations=citations,
                         citation_spans=[m["span"] for m in markers], reason="")
        reviewer = SourceClaimReviewer()
        result = (reviewer.review_single_indexed(candidate, sources, client)
                  if qualifier_edit or entry.get("prompt_id")=="claim_review.single_indexed"
                  else reviewer.review_single(candidate, sources, client))
        from app.backend.claim_scope import apply_qualifier_scope
        apply_qualifier_scope(result.entries,sources,scoped=True)
        revised_entry = result.entries[0]
        revised_entry.update(prompt_id=result.prompt_id, prompt_version=result.prompt_version,
                             prompt_digest=result.prompt_digest, review_model=str(getattr(client, "model", "") or "")[:200])
        a, b = claim["span"]
        draft = dict(version=1, revision_id=uuid.uuid4().hex, fingerprint=fingerprint,
                     review_report_id=report["report_id"], claim_id=claim["id"],
                     original_text=claim["text"], original_span=claim["span"], proposed_text=text,
                     proposed_answer=message["content"][:a]+text+message["content"][b:],
                     review=revised_entry, review_reason=result.reason, scope=(("按原文保留限定的用户编辑草稿，不预判原句科学错误。软件逐字保留替换目标之外的原字；这不证明原句本身或新短语科学正确，须对照原文核查。"+SCOPE) if qualifier_edit else SCOPE),
                     created_at=datetime.now().isoformat(timespec="seconds"),
                     generation_model=str(getattr(client, "model", "") or "")[:200],
                     prompt_id=prompt.key, prompt_version=prompt.version, prompt_digest=prompt.digest())
        if qualifier_edit:
            draft.update(mode='preserve_qualifier',qualifier_span=list(body['qualifier_span']),
                         patch_protocol='v1',patch_targets=targets,patch_replacements=replacements)
        saved = store.set_message_revision(sid, index, fingerprint, report["report_id"], draft)
        if saved == "changed":
            return {"status": "changed", "error": "修订期间回复、来源或核查报告改变，未保存草稿"}
        if saved != "saved":
            return {"status": "storage_error", "error": "修订已生成，但草稿保存失败", "revision": draft}
        return {"status": "ok", "revision": draft}
    finally:
        with review._guard:
            review._running.discard(key)


def revision_markdown(draft, *, sources=None):
    # 模型/原文字串均放入长度足够的文本围栏，不能注入报告结构。
    import re
    def block(text):
        fence = "`" * max(3, max((len(m[0])+1 for m in re.finditer(r"`+", text)), default=3))
        return fence+"text\n"+text+"\n"+fence
    entry = draft["review"]
    report = dict(scope=draft["scope"], created_at=draft["created_at"], fingerprint=draft["fingerprint"],
                  model=entry.get("review_model"), prompt_version=entry.get("prompt_version"),
                  prompt_digest=entry.get("prompt_digest"), coverage={"included":1,"scope":"只复核修订句"},
                  reason=draft.get("review_reason"), entries=[entry])
    return "\n\n".join(["# 论文单句修订草稿", draft["scope"],
        "原核查报告："+draft["review_report_id"], "原句", block(draft["original_text"]),
        "修订候选句", block(draft["proposed_text"]),
        "修订生成："+draft["prompt_id"]+" / "+draft["prompt_version"]+" / "+draft["prompt_digest"],
        "拟替换后的回答（其它段落未重新核查）", block(draft["proposed_answer"]),
        review.report_markdown(report,sources=sources)])
