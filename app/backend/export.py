"""app.backend.export — 对话导出（A-034）。

职责：把一份会话（session dict）转成 Markdown / HTML 文本。
不碰 HTTP、不碰文件系统 —— 路由（在 session.py 侧挂）只负责取会话和包响应。

设计：
- Markdown 面向"粘进笔记工具"：标题 + 元信息 + 逐条消息 + 分隔线。
- HTML 是**单文件自包含**（内联样式），双击就能看，不依赖任何资产。
- 一律做 HTML 转义，导出文件在自己的浏览器里打开也不怕消息内容带标签。
"""
from __future__ import annotations

from app.backend.config import _safe_client_error

import base64
import io
import re
import json
import zipfile
from datetime import datetime
from html import escape
from typing import Any, Dict, List, Tuple

from fastapi import Depends, Request

# 支持导出的格式 → (扩展名, MIME)
EXPORT_FORMATS: Dict[str, tuple] = {
    "md": (".md", "text/markdown; charset=utf-8"),
    "markdown": (".md", "text/markdown; charset=utf-8"),
    "html": (".html", "text/html; charset=utf-8"),
    "tex": (".tex", "application/x-tex; charset=utf-8"),
    "latex": (".tex", "application/x-tex; charset=utf-8"),
    "docx": (
        ".docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    "word": (
        ".docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    "pptx": (
        ".pptx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ),
    "slides": (
        ".pptx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ),
}


def _role_label(role: str) -> str:
    return {"user": "用户", "assistant": "助手", "system": "系统"}.get(
        role, role or "未知"
    )


# ────────────────────── 出处（sources）渲染 ──────────────────────
#
# ★ 缺陷 D7：正文里的 [n] 角标是模型照着注入提示词的检索块写的，而 sources
# 跟消息一起落盘（chat.py 的 extra = {"sources": sources}），但导出把整份
# sources 丢了 ⇒ 导出文件里只剩悬空的 [3]，读的人无处可查。
#
# sources 的真实形状见 app/backend/chat.py retrieve_sources_detailed()：
#   {"n": 1, "paper_id": str, "title": str, "title_en": str, "section": str,
#    "snippet": str, "score": float | None,
#    "match": "exact" | "relaxed" | "diffuse" | "", "exact_hits": int,
#    "source": str, "dropped_refs": int}
# 下面**只渲染非空的字段**：没有就整项不出现，绝不填占位符假装有。

# match 三个取值的含义见 chat.py:715-718（exact 精确且该词有区分度 /
# relaxed 只命中部分词 / diffuse 逐字命中但该词全库泛用）。直接把裸值
# relaxed 扔给读导出文件的人，他没法知道这一条是放宽召回才召回的。
_MATCH_LABEL = {
    "exact": "精确命中",
    "relaxed": "只命中了部分词",
    "diffuse": "该词全库泛用，没有筛选力",
}

# 正文里的角标形态：[1] / [12]
_CITE_RE = re.compile(r"\[\d+\]")

# Markdown 里会破坏一行结构的字符（`  * _ [ ]`）—— 转义顺序无关，
# 但 & < > 必须先转，否则下面补的实体又被二次转义。
_MD_SPECIAL = "\\`*_[]"


def _one_line(value: Any) -> str:
    """外部数据压成单行：换行会把「一个字段一行」的列表结构撑坏。"""
    return " ".join(str("" if value is None else value).split())


def _md_escape(value: Any) -> str:
    """Markdown 路径的转义。标题 / 作者名是**外部数据**，两条注入面都要堵：

    1. HTML 注入：导出的 .md 迟早被某个 markdown 渲染器打开，
       裸 `<script>` 会被当 HTML 执行 ⇒ 先把 & < > 变成实体。
    2. 结构注入：`*_[]` 能把一行变成强调 / 链接（`[x](url)` 凭空造链接）
       ⇒ 反斜杠转义。

    `_` 单独开了个口子：**词内**的下划线在 CommonMark 里本来就不成强调
    （`dpr_001` 渲染出来就是 `dpr_001`）。照样转义的话，导出的
    paper_id 变成 `dpr\\_001`，读的人复制回搜索框就搜不到了 ——
    而 paper_id 出现在导出里的全部意义就是让人拿它去查。
    词外的 `_`（`_foo_`、句末 `_`）仍能成强调，照样转义。
    注意 `*` 不享受这个豁免：CommonMark 的 `*` 是允许词内强调的。
    """
    s = _one_line(value)
    if not s:
        return ""
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    out: List[str] = []
    for i, c in enumerate(s):
        if c == "_":
            prev_word = i > 0 and s[i - 1].isalnum()
            next_word = i + 1 < len(s) and s[i + 1].isalnum()
            if prev_word and next_word:
                out.append(c)
                continue
        out.append("\\" + c if c in _MD_SPECIAL else c)
    return "".join(out)


def _md_block(value: Any) -> str:
    """多行外部文本（snippet）的 Markdown 转义：逐行转义，换行用 <br> 接。

    换行不能原样留着——缩进不一致会让 snippet 从所属的列表项里跑出去，
    后面那条 `---` 分隔线也就跟着失位。
    """
    s = str("" if value is None else value)
    if not s.strip():
        return ""
    return "<br>".join(_md_escape(line) for line in s.splitlines() if line.strip())


def _html_escape(value: Any) -> str:
    """HTML 路径的转义（引号一并转，反正不靠引号断开属性）。"""
    return escape(_one_line(value), quote=True)


def _source_entries(raw: Any) -> List[Tuple[str, Dict[str, Any] | None]]:
    """把任意形状的 sources 归一成 [(编号字符串, source dict | None), ...]。

    - `raw` 不是 list（None / dict / 字符串…）⇒ 返回 []，
      调用方按「无出处」降级，不抛。
    - list 里的元素不是 dict（字符串 / 数字 / None）⇒ 记 `(n, None)`，
      **照样渲染一条**。把认不出的条目静默丢掉，正文的 [n] 就变成悬空角标 ——
      papers.js:2753 修的是同一个病（「3 条来源第 2 条字段空 ⇒ 界面只剩
      [1] [3]」，用户分不清是这条丢了还是模型多引了一个）。
    - 元素是 dict 但一个可用字段都没有 ⇒ 同上，只留编号。

    编号以 `s["n"]` 为准、**不按下标重排**，理由两条：
    1. 正文里的 [n] 是模型照着注入块的头写的，而那个头就是同一个 s["n"]
       （chat.py build_context_text(): `head = f"[{s['n']}]"`）。
       按下标重排 = 把角标和它指的那条出处错位，比乱序更糟。
    2. 界面已经这么定了：papers.js:2760「序号沿用原值不重排」。
    `n` 取不到 / 不是正整数才退回 `i + 1`，否则两条空号角标谁也分不开。
    生产路径上 n 恒等于 i + 1（chat.py:701 `"n": i + 1`），
    所以这个兜底只在手工构造或脏数据时才真正触发。
    """
    if not isinstance(raw, list):
        return []
    out: List[Tuple[str, Dict[str, Any] | None]] = []
    for i, item in enumerate(raw):
        src: Dict[str, Any] | None = item if isinstance(item, dict) else None
        n_raw = src.get("n") if src is not None else None
        try:
            n_int = int(n_raw) if n_raw is not None else 0
        except (TypeError, ValueError):
            n_int = 0
        out.append((str(n_int) if n_int >= 1 else str(i + 1), src))
    return out


def _has_cite_markers(content: str) -> bool:
    return bool(_CITE_RE.search(content or ""))


def _source_head_md(src: Dict[str, Any]) -> str:
    """出处条目的首行（标题行），Markdown 版。"""
    parts: List[str] = []
    title = _md_escape(src.get("title"))
    if title:
        parts.append(f"《{title}》")
    section = _md_escape(src.get("section"))
    if section:
        parts.append(f"（{section}）")
    # 原题与中文标题同时存在才有意义（title 本身就是中文优先回落的结果）
    title_en = _md_escape(src.get("title_en"))
    if title_en and title_en != title:
        parts.append(f"　原题：{title_en}")
    # 标题和 section 都空时写明「没有」，不编一个占位标题出来。
    # 口径照抄界面：papers.js:2778 也是 `String(s.title || '').trim() || '(无标题)'`。
    return "".join(parts) if parts else "（无标题）"


def _md_sources(raw: Any, content: str = "") -> List[str]:
    """Markdown 版出处块，返回要追加的行（没有就返回 []）。"""
    entries = _source_entries(raw)
    if not entries:
        # 降级要**说清**，不能静默。sources 丢了但正文角标还在的话，
        # 读的人看到的还是那个悬空的 [3] —— 和没修一模一样。
        if _has_cite_markers(content):
            return [
                "> ⚠ 这条回答里有 [n] 引用标记，但本条消息没有随附出处记录"
                "（未落盘或已丢失）——角标无处可查。",
                "",
            ]
        return []

    lines: List[str] = ["**出处**", ""]
    for n, src in entries:
        if src is None:
            lines.append(f"- **[{n}]** 来源结构异常，未能识别出字段（保留编号以对齐正文角标）")
            continue
        lines.append(f"- **[{n}]** {_source_head_md(src)}")

        meta: List[str] = []
        paper_id = _md_escape(src.get("paper_id"))
        if paper_id:
            meta.append(f"paper_id：`{paper_id}`")
        match = _one_line(src.get("match"))
        if match:
            label = _MATCH_LABEL.get(match, "")
            meta.append(f"匹配：`{match}`" + (f"（{label}）" if label else ""))
        path = _md_escape(src.get("source"))
        if path:
            meta.append(f"文件：`{path}`")
        if meta:
            lines.append("  - " + "　".join(meta))

        # snippet 是分块正文，可能多行；压成单行（<br> 分段），
        # 免得 snippet 自带的换行 / markdown 结构把下面的分隔线吃掉。
        snip = _md_block(src.get("snippet"))
        if snip:
            lines.append(f"  - 摘要：{snip}")

    lines.append("")
    return lines


def _html_sources(raw: Any, content: str = "") -> str:
    """HTML 版出处块（没有就返回空串）。"""
    entries = _source_entries(raw)
    if not entries:
        if _has_cite_markers(content):
            return (
                '<div class="srcs srcs-missing">'
                "⚠ 这条回答里有 [n] 引用标记，但本条消息没有随附出处记录"
                "（未落盘或已丢失）——角标无处可查。"
                "</div>"
            )
        return ""

    items: List[str] = []
    for n, src in entries:
        # <ul> 而不是 <ol>：编号是正文里那个 [n]，浏览器再自动编一遍号
        # 反而会出现两个号，且在 n 缺失退回下标时两者可能对不上。
        if src is None:
            items.append(
                f'<li><span class="src-n">[{escape(n, quote=True)}]</span> '
                "来源结构异常，未能识别出字段（保留编号以对齐正文角标）</li>"
            )
            continue

        head: List[str] = []
        title = _html_escape(src.get("title"))
        if title:
            head.append(f"《{title}》")
        section = _html_escape(src.get("section"))
        if section:
            head.append(f"（{section}）")
        title_en = _html_escape(src.get("title_en"))
        if title_en and title_en != title:
            head.append(f"　原题：{title_en}")
        head_html = "".join(head) if head else "（无标题）"

        meta: List[str] = []
        paper_id = _html_escape(src.get("paper_id"))
        if paper_id:
            meta.append(f"paper_id：<code>{paper_id}</code>")
        match = _one_line(src.get("match"))
        if match:
            label = _MATCH_LABEL.get(match, "")
            meta.append(
                f"匹配：<code>{_html_escape(match)}</code>"
                + (f"（{_html_escape(label)}）" if label else "")
            )
        path = _html_escape(src.get("source"))
        if path:
            meta.append(f"文件：<code>{path}</code>")
        meta_html = (
            f'<div class="src-meta">{"　".join(meta)}</div>' if meta else ""
        )

        # snippet 保留换行（靠 .src-snip 的 white-space:pre-wrap 呈现），
        # 但仍走 escape()：它同样是从 PDF 抽出来的外部数据。
        snip_html = ""
        if _one_line(src.get("snippet")):
            snip_html = f'<div class="src-snip">{escape(str(src["snippet"]))}</div>'

        items.append(
            f'<li><span class="src-n">[{escape(n, quote=True)}]</span> {head_html}'
            f"{meta_html}{snip_html}</li>"
        )

    return (
        '<div class="srcs"><div class="srcs-h">出处</div>'
        f'<ul class="srcs-list">{"".join(items)}</ul></div>'
    )


def _generation_record(msg):
    trace = msg.get('generation_provenance')
    if not isinstance(trace, dict) or type(trace.get('version')) is not int or trace['version'] != 1:
        return json.dumps({'identity_status': 'not_recorded', 'note': '模型身份未留档；无法用当前设置补齐这条历史回答。'}, ensure_ascii=False)
    return json.dumps(trace, ensure_ascii=False, indent=2)


def _qualifier_lines(message):
    report = (message.get('citation_audit') or {}).get('qualifier_review') if isinstance(message.get('citation_audit'),dict) else None
    if report is None:return []
    from app.backend.method_qualifiers import bound_entries, SCOPE
    entries=bound_entries(report,message.get('content'),message.get('sources'))
    lines=['限定词回看（有限字面规则，未判科学错误）',SCOPE]
    if entries is None:return lines+['报告与本条原答或保存来源无法绑定，状态未知。']
    for e in entries:
        lines.append('回复原字：'+e['claim'])
        for check in e['source_checks']:
            for candidate in check['candidates']:
                lines.append(f"[{check['n']}] 保存原文候选：\n"+candidate['raw'])
    if not entries:lines.append('未触发这项有限限定词规则；其它条件和语义未核对。')
    if report['coverage']=='partial':lines.append('限定词回看受处理预算限制，未处理部分未核对。')
    return lines



def _reading_status_lines(message):
    report=(message.get('citation_audit') or {}).get('reading_status_evidence') if isinstance(message.get('citation_audit'),dict) else None
    if report is None:return []
    from app.backend.reading_status_evidence import bound_report, SCOPE, LABELS
    bound=bound_report(report,message.get('content'),message.get('sources'))
    lines=['结果状态与验证计划原文',bound['scope'] if bound else SCOPE]
    if bound is None:return lines+['报告与保存原答/来源无法绑定，状态未知。']
    for row in bound['entries']:
        label='独立数字角标' if bound['version']==1 else '数字引用组编号'
        cited=f'回答含该来源{label}；不证明语义支持' if row['source_cited'] else f'回答未检测到该来源{label}；不证明内容已遗漏'
        lines.append(f"[{row['n']}] {LABELS[row['kind']]}：{cited}。\n"+row['raw'])
    if not bound['entries']:lines.append('本轮状态来源未定位完整候选句，不代表论文没有结果或验证。')
    if bound['coverage']=='partial':lines.append('处理预算或来源不足，未处理部分未知。')
    return lines

def _method_relation_lines(message):
    report=(message.get('citation_audit') or {}).get('method_relation_evidence') if isinstance(message.get('citation_audit'),dict) else None
    if report is None:return []
    from app.backend.method_relation_evidence import bound_report,SCOPE,LABELS
    bound=bound_report(report,message.get('content'),message.get('sources'))
    lines=['方法关系原文回看',bound['scope'] if bound else SCOPE]
    if bound is None:return lines+['报告与保存原答/来源无法绑定，状态未知。']
    for row in bound['entries']:
        label='独立数字角标' if bound['version']==1 else '数字引用组编号'
        cited=f'回答含该来源{label}，不证明语义支持' if row['source_cited'] else f'回答未检测到该来源{label}，不证明内容遗漏'
        lines.append(f"[{row['n']}] {' / '.join(LABELS[k] for k in row['kinds'])}：{cited}。\n"+row['raw'])
    if not bound['entries']:lines.append('本轮未定位完整方法关系原句，不能据此判断回答完整或论文没有该关系。')
    if bound['coverage']=='partial':lines.append('处理预算或来源不足，未处理部分未知。')
    return lines


def _method_claim_lines(message):
    audit=message.get('citation_audit')
    report=audit.get('method_review') if isinstance(audit,dict) else None
    if report is None:return []
    from app.backend.method_claim_review import bound_report,SCOPE
    bound=bound_report(report,message.get('content'),message.get('sources'))
    lines=['方法断言回看（有限字面规则）',SCOPE]
    if bound is None:return lines+['报告与保存原答/来源无法绑定，状态未知。']
    labels={
        'literal_candidate':'保存片段找到同类字面候选，具体对象与条件仍需核对。',
        'not_located':'保存片段未定位同类字面线索，不代表论文没有或论断已判错。',
        'unknown':'可读原文或编号不足，状态未知。',
    }
    for entry in bound['entries']:
        lines.append('需核对的回复原字：'+entry['claim'])
        if not entry['source_checks']:lines.append('没有同句编号线索，未代填来源；请核对该断言的依据。')
        for check in entry['source_checks']:
            lines.append(f"[{check['n']}] "+labels[check['state']])
            for candidate in check['candidates']:
                lines.append(f"[{check['n']}] 保存原文中的同类字词候选：\n"+candidate['raw'])
    if not bound['entries']:lines.append('未触发这项有限规则，其它方法论断未核对。')
    if bound['coverage']=='partial':lines.append('方法回看受处理预算限制，未处理部分仍未知。')
    length=bound['length']
    if length['requested_max'] is not None:
        lines.append(f"保存文字 {length['saved_characters']} 字符；用户上限 {length['requested_max']} 字符（含引用和标记）。字数不证明答复完整或内容正确。")
        if length['state']=='over_limit':lines.append('超出所要求篇幅；原答原字保留。')
    return lines


def to_markdown(session: Dict[str, Any]) -> str:
    """会话 → Markdown 文本。"""
    title = (session.get("title") or "对话").strip() or "对话"
    lines = [
        f"# {title}",
        "",
        f"> 导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}　"
        f"消息数：{len(session.get('messages') or [])}",
        "",
    ]
    for msg in session.get("messages") or []:
        role = _role_label(str(msg.get("role") or ""))
        ts = str(msg.get("ts") or "").replace("T", " ")[:16]
        content = str(msg.get("content") or "")
        lines.append(f"## {role}{('　' + ts) if ts else ''}")
        lines.append("")
        lines.append(content)
        lines.append("")
        if msg.get("role") == "assistant":
            lines.extend(["**模型留档（请求与服务商报告分列）**", "", "```json", _generation_record(msg), "```", ""])
        if msg.get("role") == "assistant":
            for note in _qualifier_lines(msg)+_reading_status_lines(msg)+_method_relation_lines(msg)+_method_claim_lines(msg):
                lines.extend(["> "+_md_escape(part) for part in note.splitlines()]+[""])
        lines.extend(_md_sources(msg.get("sources"), content))
        lines.append("---")
        lines.append("")
    return "\n".join(lines)


def to_html(session: Dict[str, Any]) -> str:
    """会话 → 单文件自包含 HTML。"""
    title = escape((session.get("title") or "对话").strip() or "对话")
    parts = [
        "<!DOCTYPE html>",
        '<html lang="zh"><head><meta charset="utf-8">',
        f"<title>{title}</title>",
        "<style>",
        "body{max-width:760px;margin:40px auto;padding:0 16px;"
        "font-family:-apple-system,'PingFang SC',sans-serif;line-height:1.7;color:#222}",
        "h1{border-bottom:2px solid #eee;padding-bottom:8px}",
        ".meta{color:#888;font-size:13px;margin-bottom:24px}",
        ".msg{margin:16px 0;padding:12px 16px;border-radius:8px;white-space:pre-wrap;word-break:break-word}",
        ".msg.user{background:#f0f6ff}",
        ".msg.assistant{background:#f7f7f7}",
        ".msg.system{background:#fff8e1;font-size:13px;color:#795548}",
        ".role{font-weight:600;font-size:12px;color:#666;display:block;margin-bottom:4px}",
        ".srcs{margin:8px 0 4px;padding:10px 14px;border-left:3px solid #dcdcdc;"
        "background:rgba(0,0,0,.02);font-size:14px;line-height:1.6}",
        ".srcs-h{font-weight:600;font-size:12px;color:#666;margin-bottom:6px}",
        ".srcs-list{margin:0;padding-left:0;list-style:none}",
        ".srcs-list>li{margin:0 0 10px}",
        ".srcs-list>li:last-child{margin-bottom:0}",
        ".src-n{font-weight:600}",
        ".src-meta{color:#888;font-size:12px;word-break:break-word}",
        ".src-snip{color:#555;font-size:13px;white-space:pre-wrap;word-break:break-word}",
        ".srcs-missing{color:#8a6d3b;background:#fff8e1;border-left-color:#e0c068;font-size:13px}",
        "</style></head><body>",
        f"<h1>{title}</h1>",
        f'<div class="meta">导出时间：{datetime.now().strftime("%Y-%m-%d %H:%M")}　'
        f"消息数：{len(session.get('messages') or [])}</div>",
    ]

    for msg in session.get("messages") or []:
        role = str(msg.get("role") or "")
        cls = role if role in ("user", "assistant", "system") else "assistant"
        ts = str(msg.get("ts") or "").replace("T", " ")[:16]
        content = str(msg.get("content") or "")
        parts.append(
            f'<div class="msg {cls}">'
            f'<span class="role">{escape(_role_label(role))}{("　" + ts) if ts else ""}</span>'
            f"{escape(content)}"
            "</div>"
        )
        if role == "assistant":
            parts.append("<details><summary>模型留档（请求与服务商报告分列）</summary><pre>" + escape(_generation_record(msg)) + "</pre></details>")
        if role == "assistant":
            for note in _qualifier_lines(msg)+_reading_status_lines(msg)+_method_relation_lines(msg)+_method_claim_lines(msg):
                parts.append('<div class="src-snip">'+escape(note)+'</div>')
        block = _html_sources(msg.get("sources"), content)
        if block:
            parts.append(block)

    parts.append("</body></html>")
    return "\n".join(parts)


# ────────────────── 轻量 Markdown 解析 & 专业文档导出 ──────────────────

_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]")
_BOLD_SPLIT_RE = re.compile(r"(\*\*[^*\n]+\*\*)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


def _xml_safe(value: Any) -> str:
    """过滤 XML 1.0 非法控制字符。"""
    return _XML_ILLEGAL_RE.sub("", str("" if value is None else value))


def _strip_md_inline(value: Any) -> str:
    """将常见 Markdown 行内标记转为纯文本，保留可读内容。"""
    s = _xml_safe(value)
    s = _MD_LINK_RE.sub(r"\1 (\2)", s)
    s = re.sub(r"`([^`\n]+)`", r"\1", s)
    s = re.sub(r"\*\*([^*\n]+)\*\*", r"\1", s)
    s = re.sub(r"__([^_\n]+)__", r"\1", s)
    return s


def _split_inline_bold(value: Any) -> List[Tuple[str, bool]]:
    """按 **bold** 拆分成 [(text, is_bold), ...] 供 Word runs 使用。"""
    s = _xml_safe(value)
    s = _MD_LINK_RE.sub(r"\1 (\2)", s)
    s = re.sub(r"`([^`\n]+)`", r"\1", s)
    parts: List[Tuple[str, bool]] = []
    for chunk in _BOLD_SPLIT_RE.split(s):
        if not chunk:
            continue
        if chunk.startswith("**") and chunk.endswith("**") and len(chunk) > 4:
            parts.append((chunk[2:-2], True))
        else:
            parts.append((chunk, False))
    return parts or [("", False)]


def _is_table_sep(line: str) -> bool:
    s = line.strip()
    if "|" not in s:
        return False
    cells = [c.strip() for c in s.strip("|").split("|")]
    return bool(cells) and all(re.match(r"^:?-{2,}:?$", c) for c in cells if c or len(cells) == 1)


def _split_table_row(line: str) -> List[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _parse_markdown_blocks(text: str) -> List[Dict[str, Any]]:
    """轻量解析 Markdown 块：heading / code / table / list / quote / hr / paragraph。"""
    lines = str("" if text is None else text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: List[Dict[str, Any]] = []
    i = 0
    n = len(lines)

    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        if not stripped:
            i += 1
            continue

        # 1. Fenced code block
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            code_lines: List[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            blocks.append({"type": "code", "lang": lang, "text": "\n".join(code_lines)})
            continue

        # 2. Horizontal rule
        if re.match(r"^([-*_])(?:\s*\1){2,}\s*$", stripped):
            blocks.append({"type": "hr"})
            i += 1
            continue

        # 3. Heading (# .. ####)
        hm = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if hm:
            blocks.append({"type": "heading", "level": len(hm.group(1)), "text": hm.group(2).strip()})
            i += 1
            continue

        # 4. Markdown pipe table
        if "|" in stripped and i + 1 < n and _is_table_sep(lines[i + 1]):
            headers = _split_table_row(stripped)
            rows: List[List[str]] = []
            i += 2
            while i < n and lines[i].strip() and "|" in lines[i]:
                row = _split_table_row(lines[i])
                if len(row) < len(headers):
                    row.extend([""] * (len(headers) - len(row)))
                rows.append(row[:len(headers)])
                i += 1
            blocks.append({"type": "table", "headers": headers, "rows": rows})
            continue

        # 5. Blockquote
        if stripped.startswith(">"):
            q_lines: List[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(lines[i].strip()[1:].lstrip())
                i += 1
            blocks.append({"type": "quote", "text": "\n".join(q_lines)})
            continue

        # 6. List (unordered or ordered)
        lm = re.match(r"^(?:[-*+]|\d+\.)\s+(.+)$", stripped)
        if lm:
            items: List[str] = []
            ordered = bool(re.match(r"^\d+\.\s+", stripped))
            while i < n:
                cur = lines[i].strip()
                m_item = re.match(r"^(?:[-*+]|\d+\.)\s+(.+)$", cur)
                if not m_item:
                    break
                items.append(m_item.group(1).strip())
                i += 1
            blocks.append({"type": "list", "ordered": ordered, "items": items})
            continue

        # 7. Paragraph
        p_lines: List[str] = [stripped]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt.startswith("```")
                or nxt.startswith(">")
                or re.match(r"^(#{1,4})\s+", nxt)
                or re.match(r"^(?:[-*+]|\d+\.)\s+", nxt)
                or re.match(r"^([-*_])(?:\s*\1){2,}\s*$", nxt)
                or ("|" in nxt and i + 1 < n and _is_table_sep(lines[i + 1]))
            ):
                break
            p_lines.append(nxt)
            i += 1
        blocks.append({"type": "paragraph", "text": " ".join(p_lines)})

    return blocks


def _session_to_clean_markdown_body(session: Dict[str, Any]) -> Tuple[str, str, str]:
    """把 session 转为供 Word / LaTeX / PPT 复用的 (title, meta_line, body_markdown)。"""
    title = (session.get("title") or "对话").strip() or "对话"
    messages = session.get("messages") or []
    meta_line = f"导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M')} · 消息数：{len(messages)}"
    lines: List[str] = []
    for idx, msg in enumerate(messages, start=1):
        role = _role_label(str(msg.get("role") or ""))
        ts = str(msg.get("ts") or "").replace("T", " ")[:16]
        content = str(msg.get("content") or "").strip()
        heading = f"## {idx}. {role}" + (f" ({ts})" if ts else "")
        lines.append(heading)
        lines.append("")
        if content:
            lines.append(content)
            lines.append("")
        entries = _source_entries(msg.get("sources"))
        if entries:
            lines.append("### 参考文献 / 出处")
            lines.append("")
            for n_str, src in entries:
                if src is None:
                    lines.append(f"- [{n_str}] 来源结构异常（保留编号）")
                    continue
                head_parts: List[str] = []
                if src.get("title"):
                    head_parts.append(f"《{_one_line(src.get('title'))}》")
                if src.get("section"):
                    head_parts.append(f"（{_one_line(src.get('section'))}）")
                if src.get("paper_id"):
                    head_parts.append(f"ID: {_one_line(src.get('paper_id'))}")
                line_text = f"- [{n_str}] " + ("".join(head_parts) if head_parts else "（无标题）")
                lines.append(line_text)
            lines.append("")
    return title, meta_line, "\n".join(lines)


# ────────────────────────── LaTeX (.tex) 导出 ──────────────────────────

_LATEX_ESCAPES = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "$": r"\$",
    "&": r"\&",
    "%": r"\%",
    "#": r"\#",
    "_": r"\_",
    "^": r"\textasciicircum{}",
    "~": r"\textasciitilde{}",
}
_LATEX_ESCAPE_RE = re.compile(r"[\\{}$&%#_^~]")


def _latex_escape(value: Any) -> str:
    """单遍转义 LaTeX 特殊字符，避免 \\textbackslash{} 的花括号被二次转义。"""
    s = _xml_safe(value)
    return _LATEX_ESCAPE_RE.sub(lambda m: _LATEX_ESCAPES[m.group(0)], s)


def to_latex_document(title: str, body: str, meta_line: str = "") -> str:
    """将任意 Markdown 正文渲染为可编译的学术 LaTeX (.tex) 文档。"""
    clean_title = (title or "研究文档").strip() or "研究文档"
    blocks = _parse_markdown_blocks(body)
    out: List[str] = [
        r"\documentclass[11pt,a4paper]{article}",
        r"\usepackage[UTF8]{ctex}",
        r"\usepackage{geometry}",
        r"\geometry{margin=2.4cm}",
        r"\usepackage{booktabs}",
        r"\usepackage{hyperref}",
        r"\usepackage{listings}",
        r"\usepackage{xcolor}",
        r"\lstset{basicstyle=\ttfamily\small,breaklines=true,frame=single,backgroundcolor=\color{black!3}}",
        "",
        rf"\title{{{_latex_escape(_strip_md_inline(clean_title))}}}",
        rf"\date{{{_latex_escape(meta_line or datetime.now().strftime('%Y-%m-%d %H:%M'))}}}",
        r"\begin{document}",
        r"\maketitle",
        "",
    ]

    for blk in blocks:
        btype = blk["type"]
        if btype == "heading":
            lvl = blk["level"]
            txt = _latex_escape(_strip_md_inline(blk["text"]))
            cmd = {1: "section", 2: "subsection", 3: "subsubsection"}.get(lvl, "paragraph")
            out.append(rf"\{cmd}{{{txt}}}")
            out.append("")
        elif btype == "paragraph":
            out.append(_latex_escape(_strip_md_inline(blk["text"])))
            out.append("")
        elif btype == "quote":
            out.append(r"\begin{quote}")
            out.append(_latex_escape(_strip_md_inline(blk["text"])))
            out.append(r"\end{quote}")
            out.append("")
        elif btype == "list":
            env = "enumerate" if blk.get("ordered") else "itemize"
            out.append(rf"\begin{{{env}}}")
            for item in blk["items"]:
                out.append(rf"  \item {_latex_escape(_strip_md_inline(item))}")
            out.append(rf"\end{{{env}}}")
            out.append("")
        elif btype == "code":
            out.append(r"\begin{lstlisting}")
            out.append(_xml_safe(blk["text"]).replace(r"\end{lstlisting}", r"\end {lstlisting}"))
            out.append(r"\end{lstlisting}")
            out.append("")
        elif btype == "table":
            headers = blk["headers"]
            cols = "l" * max(1, len(headers))
            out.append(r"\begin{table}[h]")
            out.append(r"\centering")
            out.append(rf"\begin{{tabular}}{{{cols}}}")
            out.append(r"\toprule")
            out.append(" & ".join(_latex_escape(_strip_md_inline(h)) for h in headers) + r" \\")
            out.append(r"\midrule")
            for row in blk["rows"]:
                out.append(" & ".join(_latex_escape(_strip_md_inline(c)) for c in row) + r" \\")
            out.append(r"\bottomrule")
            out.append(r"\end{tabular}")
            out.append(r"\end{table}")
            out.append("")
        elif btype == "hr":
            out.append(r"\medskip\hrule\medskip")
            out.append("")

    out.append(r"\end{document}")
    return "\n".join(out)


def to_latex(session: Dict[str, Any]) -> str:
    """会话 → 学术 LaTeX (.tex) 文本。"""
    title, meta_line, body = _session_to_clean_markdown_body(session)
    return to_latex_document(title, body, meta_line=meta_line)


# ────────────────────── Word (.docx) 纯标准库 OOXML 导出 ──────────────────────

_DOCX_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""

_DOCX_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

_DOCX_DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

_DOCX_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults>
    <w:rPrDefault><w:rPr>
      <w:rFonts w:ascii="Calibri" w:eastAsia="PingFang SC" w:hAnsi="Calibri"/>
      <w:sz w:val="22"/><w:szCs w:val="22"/>
      <w:color w:val="1F2328"/>
    </w:rPr></w:rPrDefault>
    <w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="300" w:lineRule="auto"/></w:pPr></w:pPrDefault>
  </w:docDefaults>
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
  <w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/>
    <w:pPr><w:spacing w:before="0" w:after="120"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="40"/><w:szCs w:val="40"/><w:color w:val="111827"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>
    <w:pPr><w:spacing w:before="240" w:after="100"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="30"/><w:szCs w:val="30"/><w:color w:val="111827"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>
    <w:pPr><w:spacing w:before="200" w:after="80"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="26"/><w:szCs w:val="26"/><w:color w:val="1F2937"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/>
    <w:pPr><w:spacing w:before="160" w:after="60"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="23"/><w:szCs w:val="23"/><w:color w:val="374151"/></w:rPr>
  </w:style>
</w:styles>"""


def _w_runs_from_inline(text: str, *, color: str = "", mono: bool = False, size: int = 0) -> str:
    runs: List[str] = []
    for seg, is_bold in _split_inline_bold(text):
        rpr_parts: List[str] = []
        if is_bold:
            rpr_parts.append("<w:b/>")
        if mono:
            rpr_parts.append('<w:rFonts w:ascii="Consolas" w:eastAsia="PingFang SC" w:hAnsi="Consolas"/>')
        if color:
            rpr_parts.append(f'<w:color w:val="{color}"/>')
        if size:
            rpr_parts.append(f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>')
        rpr = f"<w:rPr>{''.join(rpr_parts)}</w:rPr>" if rpr_parts else ""
        runs.append(f'<w:r>{rpr}<w:t xml:space="preserve">{escape(_xml_safe(seg))}</w:t></w:r>')
    return "".join(runs)


def _w_paragraph(text: str, *, style: str = "", color: str = "", mono: bool = False,
                 size: int = 0, shade: str = "", indent_left: int = 0) -> str:
    ppr_parts: List[str] = []
    if style:
        ppr_parts.append(f'<w:pStyle w:val="{style}"/>')
    if indent_left:
        ppr_parts.append(f'<w:ind w:left="{indent_left}"/>')
    if shade:
        ppr_parts.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>')
    ppr = f"<w:pPr>{''.join(ppr_parts)}</w:pPr>" if ppr_parts else ""
    return f"<w:p>{ppr}{_w_runs_from_inline(text, color=color, mono=mono, size=size)}</w:p>"


def _w_table(headers: List[str], rows: List[List[str]]) -> str:
    ncols = max(1, len(headers))
    col_w = max(1200, 9000 // ncols)
    grid = "".join(f'<w:gridCol w:w="{col_w}"/>' for _ in range(ncols))
    tbl_pr = (
        '<w:tblPr><w:tblW w:w="9000" w:type="dxa"/>'
        '<w:tblBorders>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="D0D7DE"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="D0D7DE"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E5E7EB"/>'
        '<w:left w:val="none"/><w:right w:val="none"/><w:insideV w:val="none"/>'
        "</w:tblBorders></w:tblPr>"
    )

    def _row_xml(cells: List[str], header: bool = False) -> str:
        tcs: List[str] = []
        for idx in range(ncols):
            val = cells[idx] if idx < len(cells) else ""
            shd = '<w:shd w:val="clear" w:color="auto" w:fill="F3F4F6"/>' if header else ""
            txt = f"**{_strip_md_inline(val)}**" if header else val
            tcs.append(
                f'<w:tc><w:tcPr><w:tcW w:w="{col_w}" w:type="dxa"/>{shd}</w:tcPr>'
                f"{_w_paragraph(txt, size=20)}</w:tc>"
            )
        return f"<w:tr>{''.join(tcs)}</w:tr>"

    row_xmls = [_row_xml(headers, header=True)] + [_row_xml(r, header=False) for r in rows]
    return f"<w:tbl>{tbl_pr}<w:tblGrid>{grid}</w:tblGrid>{''.join(row_xmls)}</w:tbl>"


def to_docx_bytes_from_markdown(title: str, body: str, meta_line: str = "") -> bytes:
    """用纯 Python 标准库生成标准 OOXML Word (.docx) 字节流（零额外依赖）。"""
    clean_title = (title or "研究文档").strip() or "研究文档"
    meta = meta_line or f"导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}"
    blocks = _parse_markdown_blocks(body)

    body_xml: List[str] = [
        _w_paragraph(_strip_md_inline(clean_title), style="Title"),
        _w_paragraph(meta, color="6B7280", size=19),
    ]
    for blk in blocks:
        btype = blk["type"]
        if btype == "heading":
            style = {1: "Heading1", 2: "Heading2"}.get(blk["level"], "Heading3")
            body_xml.append(_w_paragraph(_strip_md_inline(blk["text"]), style=style))
        elif btype == "paragraph":
            body_xml.append(_w_paragraph(blk["text"]))
        elif btype == "quote":
            body_xml.append(_w_paragraph(blk["text"], color="4B5563", shade="F9FAFB", indent_left=360))
        elif btype == "list":
            for idx, item in enumerate(blk["items"], start=1):
                prefix = f"{idx}. " if blk.get("ordered") else "• "
                body_xml.append(_w_paragraph(prefix + item, indent_left=360))
        elif btype == "code":
            for cline in (blk["text"] or "").split("\n"):
                body_xml.append(_w_paragraph(cline or " ", mono=True, size=18, shade="F3F4F6", indent_left=240))
        elif btype == "table":
            body_xml.append(_w_table(blk["headers"], blk["rows"]))
        elif btype == "hr":
            body_xml.append(_w_paragraph("────────────────────────────────────", color="9CA3AF", size=18))

    body_xml.append(
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr>'
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body_xml)}</w:body></w:document>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _DOCX_CONTENT_TYPES.encode("utf-8"))
        zf.writestr("_rels/.rels", _DOCX_RELS.encode("utf-8"))
        zf.writestr("word/_rels/document.xml.rels", _DOCX_DOC_RELS.encode("utf-8"))
        zf.writestr("word/styles.xml", _DOCX_STYLES.encode("utf-8"))
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
    return buf.getvalue()


def to_docx_bytes(session: Dict[str, Any]) -> bytes:
    """会话 → Word (.docx) 字节流。"""
    title, meta_line, body = _session_to_clean_markdown_body(session)
    return to_docx_bytes_from_markdown(title, body, meta_line=meta_line)


# ──────────────────── PowerPoint (.pptx) 16:9 汇报导出 ────────────────────


def _pptx_style_slide(slide, prs, page_num: int, accent_rgb, bg_rgb, muted_rgb) -> None:
    from pptx.util import Inches, Pt

    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = bg_rgb

    bar = slide.shapes.add_shape(1, Inches(0), Inches(0), prs.slide_width, Inches(0.08))
    bar.fill.solid()
    bar.fill.fore_color.rgb = accent_rgb
    bar.line.fill.background()

    footer = slide.shapes.add_textbox(Inches(11.6), Inches(7.05), Inches(1.2), Inches(0.3))
    tf = footer.text_frame
    p = tf.paragraphs[0]
    p.text = str(page_num)
    p.font.size = Pt(10)
    p.font.color.rgb = muted_rgb


def _pptx_add_bullets_slide(prs, slide_title: str, lines: List[str], page_num: int,
                            *, accent_rgb, bg_rgb, fg_rgb, body_rgb, muted_rgb) -> None:
    from pptx.util import Inches, Pt

    slide = prs.slides.add_slide(prs.slide_layouts[6])
    _pptx_style_slide(slide, prs, page_num, accent_rgb, bg_rgb, muted_rgb)

    title_box = slide.shapes.add_textbox(Inches(0.8), Inches(0.45), Inches(11.7), Inches(0.75))
    ttf = title_box.text_frame
    ttf.word_wrap = True
    tp = ttf.paragraphs[0]
    tp.text = _strip_md_inline(slide_title)[:90]
    tp.font.size = Pt(24)
    tp.font.bold = True
    tp.font.color.rgb = fg_rgb

    body_box = slide.shapes.add_textbox(Inches(0.85), Inches(1.3), Inches(11.6), Inches(5.5))
    btf = body_box.text_frame
    btf.word_wrap = True
    for idx, line in enumerate(lines):
        p = btf.paragraphs[0] if idx == 0 else btf.add_paragraph()
        p.text = _strip_md_inline(line)
        p.space_after = Pt(10)
        p.font.size = Pt(15)
        p.font.color.rgb = body_rgb


def to_pptx_bytes_from_markdown(title: str, body: str, meta_line: str = "") -> bytes:
    """将 Markdown 正文渲染为 16:9 学术/专业汇报幻灯片 (.pptx)。"""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    bg_rgb = RGBColor(0xFA, 0xFA, 0xF9)
    fg_rgb = RGBColor(0x18, 0x18, 0x1B)
    body_rgb = RGBColor(0x3F, 0x3F, 0x46)
    muted_rgb = RGBColor(0x71, 0x71, 0x7A)
    accent_rgb = RGBColor(0x25, 0x63, 0xEB)

    clean_title = (title or "研究汇报").strip() or "研究汇报"
    meta = meta_line or f"导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}"

    # Cover slide
    cover = prs.slides.add_slide(prs.slide_layouts[6])
    _pptx_style_slide(cover, prs, 1, accent_rgb, bg_rgb, muted_rgb)
    cbox = cover.shapes.add_textbox(Inches(1.0), Inches(2.2), Inches(11.3), Inches(2.2))
    ctf = cbox.text_frame
    ctf.word_wrap = True
    cp = ctf.paragraphs[0]
    cp.text = _strip_md_inline(clean_title)[:100]
    cp.font.size = Pt(36)
    cp.font.bold = True
    cp.font.color.rgb = fg_rgb

    mbox = cover.shapes.add_textbox(Inches(1.0), Inches(4.5), Inches(11.3), Inches(0.8))
    mtf = mbox.text_frame
    mp = mtf.paragraphs[0]
    mp.text = _strip_md_inline(meta)
    mp.font.size = Pt(15)
    mp.font.color.rgb = muted_rgb

    blocks = _parse_markdown_blocks(body)
    sections: List[Dict[str, Any]] = []
    current_sec: Dict[str, Any] = {"title": clean_title, "blocks": []}
    for blk in blocks:
        if blk["type"] == "heading" and blk["level"] <= 3:
            if current_sec["blocks"]:
                sections.append(current_sec)
            current_sec = {"title": blk["text"], "blocks": []}
        else:
            current_sec["blocks"].append(blk)
    if current_sec["blocks"]:
        sections.append(current_sec)

    page_num = 1
    for sec in sections:
        sec_title = sec["title"] or clean_title
        bullets: List[str] = []

        def _flush_bullets() -> None:
            nonlocal page_num, bullets
            if not bullets:
                return
            chunk: List[str] = []
            char_count = 0
            part_idx = 0
            for item in bullets:
                if chunk and (len(chunk) >= 7 or char_count + len(item) > 650):
                    page_num += 1
                    suffix = f" ({part_idx + 1})" if part_idx > 0 else ""
                    _pptx_add_bullets_slide(
                        prs, sec_title + suffix, chunk, page_num,
                        accent_rgb=accent_rgb, bg_rgb=bg_rgb, fg_rgb=fg_rgb,
                        body_rgb=body_rgb, muted_rgb=muted_rgb,
                    )
                    part_idx += 1
                    chunk = []
                    char_count = 0
                chunk.append(item)
                char_count += len(item)
            if chunk:
                page_num += 1
                suffix = f" ({part_idx + 1})" if part_idx > 0 else ""
                _pptx_add_bullets_slide(
                    prs, sec_title + suffix, chunk, page_num,
                    accent_rgb=accent_rgb, bg_rgb=bg_rgb, fg_rgb=fg_rgb,
                    body_rgb=body_rgb, muted_rgb=muted_rgb,
                )
            bullets = []

        for blk in sec["blocks"]:
            btype = blk["type"]
            if btype == "paragraph":
                bullets.append(blk["text"])
            elif btype == "quote":
                bullets.append("“" + blk["text"].replace("\n", " ") + "”")
            elif btype == "list":
                for item in blk["items"]:
                    bullets.append("• " + item)
            elif btype == "code":
                first_lines = "\n".join((blk["text"] or "").splitlines()[:8])
                bullets.append("[代码片段]\n" + first_lines)
            elif btype == "table":
                _flush_bullets()
                page_num += 1
                tslide = prs.slides.add_slide(prs.slide_layouts[6])
                _pptx_style_slide(tslide, prs, page_num, accent_rgb, bg_rgb, muted_rgb)
                tbox = tslide.shapes.add_textbox(Inches(0.8), Inches(0.45), Inches(11.7), Inches(0.7))
                ttf = tbox.text_frame
                tp = ttf.paragraphs[0]
                tp.text = _strip_md_inline(sec_title)[:90]
                tp.font.size = Pt(22)
                tp.font.bold = True
                tp.font.color.rgb = fg_rgb

                headers = blk["headers"][:6]
                rows = blk["rows"][:10]
                nrows = 1 + len(rows)
                ncols = max(1, len(headers))
                tbl_shape = tslide.shapes.add_table(
                    nrows, ncols, Inches(0.8), Inches(1.35), Inches(11.7), Inches(min(5.4, 0.55 * nrows))
                )
                tbl = tbl_shape.table
                for c_idx, h_val in enumerate(headers):
                    cell = tbl.cell(0, c_idx)
                    cell.text = _strip_md_inline(h_val)
                    for p in cell.text_frame.paragraphs:
                        p.font.size = Pt(12)
                        p.font.bold = True
                        p.font.color.rgb = fg_rgb
                for r_idx, row in enumerate(rows, start=1):
                    for c_idx in range(ncols):
                        val = row[c_idx] if c_idx < len(row) else ""
                        cell = tbl.cell(r_idx, c_idx)
                        cell.text = _strip_md_inline(val)
                        for p in cell.text_frame.paragraphs:
                            p.font.size = Pt(11)
                            p.font.color.rgb = body_rgb

        _flush_bullets()

    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def to_pptx_bytes(session: Dict[str, Any]) -> bytes:
    """会话 → 16:9 汇报 PPT (.pptx) 字节流。"""
    title, meta_line, body = _session_to_clean_markdown_body(session)
    return to_pptx_bytes_from_markdown(title, body, meta_line=meta_line)


def export_markdown_artifact(title: str, content: str, fmt: str, meta_line: str = "") -> Tuple[str | bytes, str, str]:
    """将单篇 Markdown 产物或单条回复导出为 md / html / tex / docx / pptx。"""
    key = (fmt or "md").lower().strip()
    if key not in EXPORT_FORMATS:
        raise ValueError(f"不支持的导出格式: {fmt}（可选 md / html / tex / docx / pptx）")
    ext, media = EXPORT_FORMATS[key]
    clean_title = (title or "研究文档").strip() or "研究文档"
    body = str("" if content is None else content)
    if ext == ".md":
        if body.lstrip().startswith("# "):
            return body, ext, media
        return f"# {clean_title}\n\n{body}", ext, media
    if ext == ".html":
        html_doc = (
            "<!DOCTYPE html>\n<html lang=\"zh\"><head><meta charset=\"utf-8\">"
            f"<title>{escape(clean_title)}</title>"
            "<style>body{max-width:780px;margin:40px auto;padding:0 16px;"
            "font-family:-apple-system,'PingFang SC',sans-serif;line-height:1.7;color:#222}"
            "pre{background:#f6f6f7;padding:12px;border-radius:8px;white-space:pre-wrap}</style>"
            f"</head><body><h1>{escape(clean_title)}</h1>"
            f"<pre>{escape(body)}</pre></body></html>"
        )
        return html_doc, ext, media
    if ext == ".tex":
        return to_latex_document(clean_title, body, meta_line=meta_line), ext, media
    if ext == ".docx":
        return to_docx_bytes_from_markdown(clean_title, body, meta_line=meta_line), ext, media
    return to_pptx_bytes_from_markdown(clean_title, body, meta_line=meta_line), ext, media


def export_session(session: Dict[str, Any], fmt: str) -> tuple:
    """按格式导出。

    Args:
        session: 会话 dict
        fmt: md / markdown / html / tex / latex / docx / word / pptx / slides

    Returns:
        (content: str | bytes, extension: str, media_type: str)

    Raises:
        ValueError: 不支持的格式
    """
    key = (fmt or "md").lower().strip()
    if key not in EXPORT_FORMATS:
        raise ValueError(f"不支持的导出格式: {fmt}（可选 md / html / tex / docx / pptx）")
    ext, media = EXPORT_FORMATS[key]
    if ext == ".md":
        content: str | bytes = to_markdown(session)
    elif ext == ".html":
        content = to_html(session)
    elif ext == ".tex":
        content = to_latex(session)
    elif ext == ".docx":
        content = to_docx_bytes(session)
    else:
        content = to_pptx_bytes(session)
    return content, ext, media


def safe_filename(title: str, ext: str) -> str:
    """把会话标题变成安全的下载文件名。"""
    base = "".join(
        c for c in (title or "对话").strip() if c not in '\\/:*?"<>|\n\r\t'
    ).strip() or "对话"
    return base[:60] + ext


# ────────────────────────── FastAPI 路由 ──────────────────────────


def register_export_routes(app) -> None:
    """注册导出端点。

        GET /api/chat/sessions/{sid}/export?format=md|html|tex|docx|pptx
        → JSON {"status", "filename", "content", "media_type"}（二进制附带 "encoding": "base64"）

        POST /api/export/document
        → 将单篇 Markdown 产物导出为 md / html / tex / docx / pptx
    """
    from fastapi.responses import Response

    from app.backend.security import require_local_origin
    from app.backend.session import get_store

    def _attachment_headers(filename: str, fallback_stem: str, ext: str) -> Dict[str, str]:
        from urllib.parse import quote

        ascii_fallback = f"{fallback_stem}{ext}"
        encoded = quote(filename, safe="")
        return {
            "Content-Disposition": (
                f'attachment; filename="{ascii_fallback}"; '
                f"filename*=UTF-8''{encoded}"
            )
        }

    @app.get("/api/chat/sessions/{session_id}/export")
    async def export_session_route(session_id: str, format: str = "md", download: int = 0):
        session = get_store().load(session_id)
        if session is None:
            return {"status": "error", "error": "会话不存在"}
        try:
            content, ext, media = export_session(session, format)
        except ValueError as e:
            return {"status": "error", "error": _safe_client_error(e)}

        filename = safe_filename(session.get("title") or "对话", ext)
        raw_bytes = content if isinstance(content, bytes) else content.encode("utf-8")
        if download:
            return Response(
                content=raw_bytes,
                media_type=media,
                headers=_attachment_headers(filename, f"chat-{session_id[:8]}", ext),
            )
        if isinstance(content, bytes):
            return {
                "status": "ok",
                "filename": filename,
                "content": base64.b64encode(content).decode("ascii"),
                "encoding": "base64",
                "media_type": media,
            }
        return {
            "status": "ok",
            "filename": filename,
            "content": content,
            "media_type": media,
        }

    @app.post("/api/export/document", dependencies=[Depends(require_local_origin)])
    async def export_document_route(request: Request):
        try:
            payload = await request.json()
        except Exception:
            return {"status": "error", "error": "请求体必须是合法 JSON"}
        if not isinstance(payload, dict):
            return {"status": "error", "error": "请求体必须是 JSON 对象"}

        title = str(payload.get("title") or "研究文档")
        body = str(payload.get("content") or "")
        fmt = str(payload.get("format") or "docx")
        meta = str(payload.get("meta") or "")
        download = bool(payload.get("download"))

        if len(body) > 2_000_000:
            return {"status": "error", "error": "导出内容过长"}

        try:
            content, ext, media = export_markdown_artifact(title, body, fmt, meta_line=meta)
        except ValueError as e:
            return {"status": "error", "error": _safe_client_error(e)}

        filename = safe_filename(title, ext)
        raw_bytes = content if isinstance(content, bytes) else content.encode("utf-8")
        if download:
            return Response(
                content=raw_bytes,
                media_type=media,
                headers=_attachment_headers(filename, "document", ext),
            )
        if isinstance(content, bytes):
            return {
                "status": "ok",
                "filename": filename,
                "content": base64.b64encode(content).decode("ascii"),
                "encoding": "base64",
                "media_type": media,
            }
        return {
            "status": "ok",
            "filename": filename,
            "content": content,
            "encoding": "utf-8",
            "media_type": media,
        }


# ══════════════════════ 论文库 → BibTeX ══════════════════════
#
# 缺陷 D1：库里唯一的 BibTeX 生成器（`skills/arxiv_search.papers_to_bibtex`）
# 吃的是 **arXiv 在线检索结果**，从不读 `papers` 表。而 837 篇是
# `db/dpr_source.ingest_dpr` 写进 `meta_json` 的 —— 两条路从没接上。
# 用户攒了半年文献，唯一能引用的入口要重新联网搜一遍。
#
# 取姓规则**不在这里重写**：`skills/arxiv_search._bibtex_surname` 是
# 2026-10-02 刚修的（b02f45f：arXiv 的 `"Vaswani, Ashish"` 原来取到的是**名**）。
# 库里同时有三种 author 格式（实测 837 篇）。两套取姓逻辑迟早分叉，
# 而 D3 那个 bug 就是分叉的产物。
#
# 真库实测的字段完整度（决定了哪些字段会缺）：
#   id/title 837 · year 834 · url 834 · abstract 833
#   **venue 只有 22** · meta_json.authors 834（另 3 篇是手工加的）
# 缺的就**整项不出现**，绝不填占位符。

# arXiv 的新式编号：2305.16291 / 2305.16291v2
_ARXIV_ID_RE = re.compile(r"^\d{4}\.\d{4,5}(v\d+)?$")

# 判定「这是会议不是期刊」用的词。命中即 @inproceedings + booktitle。
# ⚠ 这是**启发式**，不是权威分类：命中不到的一律按 @article。
#   实测 22 篇有 venue 的里 20 篇是 Nature/Science（期刊）、
#   2 篇是 ACL / ICLR 2025（会议）—— 两种都覆盖到了。
#   猜错的代价很小（文献管理软件里改一下类型），而**编造** venue 的
#   代价很大（参考文献直接错）。所以宁可保守。
_CONFERENCE_HINTS = (
    "conference", "proceedings", "symposium", "workshop", "congress",
    "annual", "symp.", "proc.", "conf.",
    "iclr", "icml", "neurips", "nips", "cvpr", "iccv", "eccv", "acl",
    "emnlp", "naacl", "coling", "aaai", "ijcai", "kdd", "sigir", "www",
    "interspeech", "icassp", "iros", "icra", "rss", "corl",
)

# 导出条数上限。一条 BibTeX 约 600 字节，2000 条 ≈ 1.2 MB，
# 再多就是"把整个库倒出来"而不是"引用我筛出来的那批"。
BIBTEX_MAX_ROWS = 2000

# 截断时写进 .bib 顶部的说明。BibTeX 把 `%%` 开头当注释。
BIBTEX_TRUNCATED_NOTICE = (
    "%% 本文件被截断：筛选结果超过导出上限，只包含前 {kept} 篇（共 {total} 篇）。\n"
    "%% 缩小筛选范围后重新导出即可拿到全部。\n"
)


# ── 「这条引用缺字段」清单（2026-10-04）────────────────────────────
#
# ## 要说的不是「条目里少了什么」，而是「这份参考文献表有 N 条是残的」
#
# 真实库 837 篇实测（`GET /api/papers/export.bib`）：**3 条**被写成
#
#     @misc{anon0000dense,
#       title = {{Dense Passage Retrieval for Open-Domain Question Answering}},
#     }
#
# 没有 `author`、没有 `year`，条目类型退化成 `@misc`（因为判定类型的
# 是 venue，缺作者/年份的记录往往也没有 venue）。BibTeX 本身**没有编造**
# 字段是对的（`test_没有year就不写year字段` 钉的就是这个），
# 但**把这份 .bib 静默交出去**是另一回事：
#
# · 粘进 LaTeX，参考文献里那三条渲染成 `[?]`
# · 拖进 Zotero / EndNote，那三条显示成 Anonymous
# · 而 837 条的 .bib 是一堵墙，**用户看不出是哪 3 条**
#
# 发现得太晚 —— 引用已经在稿子里了。
#
# ## 与列表里那个徽章是同一件事的两条路
#
# 列表侧已有「⚠️ 无法引用」徽章（作者/年份/摘要三者全空时出现），
# 但它**只活在列表这一条路**。同一个缺陷在导出这条路完全静默
# ⇒ 「载荷正确 ≠ 投递发生」的第 N 次。
#
# ## 为什么写进 .bib 里而不只写在界面上
#
# 用户点了「导出」之后，界面上那行字就**不在他的视线里了** ——
# 他打开的是编辑器里那个 .bib。所以这句话必须跟着文件走。
# `%%` 是 BibTeX 注释，不影响解析，也不会进排版结果。
BIBTEX_INCOMPLETE_NOTICE = (
    "%% 下面 {n} 条缺作者或年份（共 {total} 条）。缺作者的条目在 LaTeX 里会\n"
    "%% 渲染成 [?]，拖进文献管理器会显示成 Anonymous。\n"
    "{list}"
    "%% 缺字段通常是这批记录的元数据没抓全（导入时只拿到了标题）。\n"
    "%% 在论文库里把它们删掉重新导入，或补上作者与年份后再导出。\n"
)


def bibtex_entry_gaps(row: Dict[str, Any], authors: List[str] | None = None) -> List[str]:
    """这一条 BibTeX entry 缺了哪些**用户会在稿子里看出来**的字段。

    只看两个：`author` 与 `year`。

    为什么只看这两个：它们是 BibTeX 里**唯二**会被排版工具直接渲染成
    占位符的字段（`[?]` / `Anonymous`）。`venue` 缺失只让条目退化成
    `@misc`，排版结果里看不出来（`bibtex_entry_type` 的 docstring 说
    那是诚实的默认值）；`eprint` 缺失同理。

    ⚠ 判据**不要手抄** `row_to_bibtex_entry` 的内部逻辑。
    那里是 `if names:` / `if year:`，这里必须与之逐位一致 ——
    两份判定各写各的就会出现「清单说有、条目里其实有」或反过来。
    所以两边都从 `authors` 与 `row["year"]` 出发，且本函数的 docstring
    里钉着这个约定；`tests/e1/test_library_bibtex_export.py` 里有一条
    判据专门对着**真实 `row_to_bibtex_entry` 的输出**核对本函数。
    """
    from skills.research.arxiv_search import _bibtex_escape  # noqa: F401  （同源校验用）

    meta = row.get("meta_json")
    names = list(authors) if authors is not None else _meta_authors(meta)
    gaps: List[str] = []
    if not [n for n in names if str(n).strip()]:
        gaps.append("作者")
    year_raw = row.get("year")
    try:
        year = int(year_raw) if year_raw not in (None, "") else 0
    except (TypeError, ValueError):
        year = 0
    if not year:
        gaps.append("年份")
    return gaps


def build_incomplete_notice(gaps: List[Tuple[str, str]], total: int,
                            limit: int = 8) -> str:
    """把 `[(key, 缺什么), ...]` 变成 .bib 顶部的说明块；没有就返回 `""`。

    列出前 `limit` 条，多出来的只报数 —— 一份残了 500 条的 .bib 不该被
    说明块本身撑爆（那比不说明还糟）。
    """
    n = len(gaps)
    if n <= 0:
        return ""
    lines = []
    for key, missing in gaps[:limit]:
        lines.append("%%%% 缺%s：%s\n" % (missing, key))
    if n > limit:
        lines.append("%%%% ……另有 %d 条同样缺字段，未逐条列出。\n" % (n - limit))
    return BIBTEX_INCOMPLETE_NOTICE.format(
        n=n, total=total, list="".join(lines))


def bibtex_entry_type(venue: Any) -> str:
    """按 venue 判定条目类型：`inproceedings` / `article` / `misc`。

    没有 venue ⇒ `@misc`。这是**诚实的默认值**：真库 815/837 没有
    发表信息，预印本就该是 misc，而不是编一个 journal 出来。
    """
    v = str(venue or "").strip()
    if not v:
        return "misc"
    low = v.lower()
    for hint in _CONFERENCE_HINTS:
        if hint in low:
            return "inproceedings"
    return "article"


def _meta_authors(raw: Any) -> List[str]:
    """从 meta_json 的原始文本里取出作者列表。**任何异常都退化成空列表**。

    实测库里 3 篇的 meta_json 里根本没有 authors，另有一批是
    `dpr_*` 的大对象 —— 都不是数组就当没有，**不猜**。
    """
    data: Any = raw
    if isinstance(raw, (str, bytes)):
        try:
            import json

            data = json.loads(raw) if raw else None
        except Exception:
            return []
    if not isinstance(data, dict):
        return []
    authors = data.get("authors")
    if not isinstance(authors, list):
        return []
    out: List[str] = []
    for a in authors:
        s = str(a or "").strip()
        if s:
            out.append(s)
    return out


def row_to_bibtex_entry(row: Dict[str, Any], authors: List[str] | None = None) -> str:
    """论文库的一行 → 一条 BibTeX entry。

    `authors` 由调用方给（可以来自 `paper_authors` 表，也可以来自
    `meta_json`）；不给就从 row 里的 `meta_json` 取。
    """
    from skills.research.arxiv_search import _bibtex_escape, _bibtex_surname

    meta = row.get("meta_json")
    names = list(authors) if authors is not None else _meta_authors(meta)
    title = str(row.get("title") or "")
    pid = str(row.get("id") or "")

    # key 与 arXiv 在线导出**必须一致** —— 否则同一篇论文从两条路
    # 拿到的 bib 对不上，合并进同一个 .bib 时会打架。
    key = _bibtex_surname(names[0]) if names else "anon"
    year_raw = row.get("year")
    try:
        year = int(year_raw) if year_raw not in (None, "") else 0
    except (TypeError, ValueError):
        year = 0
    first_word = ""
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9]*", title):
        if tok.lower() not in _BIB_TITLE_STOPWORDS:
            first_word = tok.lower()
            break
    key = f"{key}{year if year else '0000'}{first_word or 'untitled'}"

    etype = bibtex_entry_type(row.get("venue"))
    fields: List[Tuple[str, str]] = [
        # 标题的花括号转义是**BibTeX 约定**（`{}` 是分组，裸写会消失），
        # 外层那对 `{{…}}` 才是大小写保护。见 _bibtex_escape 的 docstring。
        ("title", "{" + _bibtex_escape(title) + "}"),
    ]
    if names:
        fields.append(("author", " and ".join(_bibtex_escape(n) for n in names)))
    if year:
        fields.append(("year", str(year)))
    venue = str(row.get("venue") or "").strip()
    if venue:
        # 会议是 booktitle、期刊是 journal —— 放错字段引用管理器会报错。
        fields.append(("booktitle" if etype == "inproceedings" else "journal",
                       _bibtex_escape(venue)))
    url = str(row.get("url") or "").strip()
    if url:
        fields.append(("url", url))
    if _ARXIV_ID_RE.match(pid):
        # 只有真 arXiv 编号才写 eprint：biorxiv 的 DOI、手工加的哈希 id
        # 写成 eprint 是**假的**，文献管理器会拿着它去找一篇不存在的论文。
        fields.append(("eprint", pid))
        fields.append(("archivePrefix", "arXiv"))

    body = [f"  {n} = {{{v}}}," for n, v in fields if v]
    return "\n".join([f"@{etype}{{{key},", *body, "}"])


_BIB_TITLE_STOPWORDS = {
    "a", "an", "the", "on", "of", "for", "in", "to", "with", "and", "via",
    "is", "are", "we", "our",
}


def paper_rows_to_bibtex(rows: List[Dict[str, Any]], cap: int = BIBTEX_MAX_ROWS
                         ) -> Tuple[str, Dict[str, Any]]:
    """一批行 → 完整 .bib 文本 + 如实的条数信息。

    返回的 info 里有 `count` / `total` / `truncated`，调用方**必须**把
    `truncated` 告诉用户 —— 悄悄只给前 N 篇是最难发现的一种骗人。
    key 冲突按 a/b/c 追加后缀（与 `papers_to_bibtex` 同一套做法）。
    """
    total = len(rows)
    keep = min(total, max(0, int(cap)))
    chosen = rows[:keep]
    out: List[str] = []
    seen: Dict[str, int] = {}
    for r in chosen:
        e = row_to_bibtex_entry(r)
        m = re.match(r"@\w+\{([^,]+),", e)
        base = m.group(1) if m else "untitled"
        seen[base] = seen.get(base, 0) + 1
        if seen[base] > 1:
            suffix = chr(ord("a") + seen[base] - 2)
            e = e.replace(f"{{{base},", f"{{{base}{suffix},", 1)
        out.append(e)
    text = "\n\n".join(out)
    if total > keep:
        text = (BIBTEX_TRUNCATED_NOTICE.format(kept=keep, total=total) + "\n" + text)
    return text, {"count": keep, "total": total, "truncated": total > keep}
