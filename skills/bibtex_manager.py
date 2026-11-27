r"""bibtex_manager skill — BibTeX 解析 / 去重 / 合并 / key 冲突处理。

依赖：纯 stdlib。

功能：
1. 解析 .bib 文件（括号配对扫描，支持嵌套）
2. 按 DOI 精确去重 + 归一化标题相似度去重
3. 多文件合并（key 冲突自动重命名）
4. 正文 \cite{} 按 key_map 改写
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

SKILL_NAME = "bibtex_manager"
SKILL_VERSION = "1.2.0"

# 匹配 BibTeX entry 头部：@type{key, 或 @type{key}
ENTRY_RE = re.compile(r"@(\w+)\s*\{\s*([^,\s}]+)\s*,?", re.IGNORECASE)
# 匹配字段（处理引号和花括号包围的值）
FIELD_RE = re.compile(r"(\w+)\s*=\s*", re.IGNORECASE)
# 归一化：去除 LaTeX 命令和花括号，只留字母数字和空格
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
# 提取 DOI（去掉 https://doi.org/ 前缀和大小写差异）
DOI_RE = re.compile(r"10\.\d{4,}/[^\s]+", re.IGNORECASE)


def _unwrap_braces(text: str) -> str:
    """移除 LaTeX 格式控制花括号：只去整块被 {} 包裹的内层分组。

    例如：
      {A paper about {Deep} Learning} → A paper about Deep Learning
      {foo, {bar}, baz}               → foo, {bar}, baz（保留实际嵌套）

    原理：逐层从内向外展开只有一对花括号包裹的部分。
    """
    changed = True
    while changed:
        changed = False
        # 找形如 {xxx} 的最内层（前后是空格或特定分隔符）
        new_text = re.sub(r"\{([^{}]+)\}", lambda m: m.group(1), text)
        if new_text != text:
            text = new_text
            changed = True
    return text


def parse_bib(text: str) -> List[Dict[str, Any]]:
    """极简 BibTeX 解析：括号配对扫描，支持嵌套花括号。

    返回 [{type, key, fields, raw}]，fields 全小写化。
    """
    entries: List[Dict[str, Any]] = []
    for m in ENTRY_RE.finditer(text):
        entry_type = m.group(1).lower()
        key = m.group(2).strip()
        start = m.end()
        depth = 1
        i = start
        while i < len(text) and depth > 0:
            depth += 1 if text[i] == "{" else -1 if text[i] == "}" else 0
            i += 1
        body = text[start:i - 1]
        raw = f"@{entry_type}{{{key},{body}}}"

        fields: Dict[str, str] = {}
        for field_match in FIELD_RE.finditer(body):
            fname = field_match.group(1).lower()
            val_start = field_match.end()
            # 跳过空白
            while val_start < len(body) and body[val_start] in " \t\n":
                val_start += 1
            if val_start >= len(body):
                continue
            # 提取值（引号或花括号包围，或裸值到逗号）
            if body[val_start] in ('"', "'"):
                delim = body[val_start]
                val_end = body.index(delim, val_start + 1)
                value = body[val_start + 1:val_end]
            elif body[val_start] == "{":
                depth = 1
                val_end = val_start + 1
                while val_end < len(body) and depth > 0:
                    depth += 1 if body[val_end] == "{" else -1 if body[val_end] == "}" else 0
                    val_end += 1
                value = body[val_start + 1:val_end - 1]
                # 展开嵌套花括号（LaTeX 分组语法，如 {Deep} 用于格式控制）
                value = _unwrap_braces(value)
            else:
                # 裸值，截到逗号
                comma = body.find(",", val_start)
                end = comma if comma != -1 else len(body)
                value = body[val_start:end].strip().rstrip(",")
            fields[fname] = " ".join(value.split())  # 折叠空白

        entries.append({
            "type": entry_type,
            "key": key,
            "fields": fields,
            "raw": raw,
        })
    return entries


def _has_real_content(text: str) -> bool:
    """文件里除了空白和 % 注释之外还有没有东西。

    决定「0 条 = 失败」还是「0 条 = 本来就是空」的分界线。
    0 字节 / 纯空白 / 纯注释的 .bib 是合法输入（上游检索 0 命中、
    工具生成的空文献库都会这样），跟 merge 分支的口径一致 ——
    test_可读但没有条目的bib不算失败 说的就是这个。
    """
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("%"):
            return True
    return False


def render_entry(entry: Dict[str, Any]) -> str:
    """把 entry dict 渲染回 BibTeX 字符串。"""
    lines = [f"@{entry['type']}{{{entry['key']},"]
    for name, value in entry["fields"].items():
        lines.append(f"  {name} = {{{value}}},")
    lines.append("}")
    return "\n".join(lines)


def _normalize_title(title: str) -> str:
    """小写 + 去 LaTeX 转义/花括号，只留字母数字，消除导出格式差异。"""
    plain = re.sub(r"\\[a-zA-Z]+|[{}]", " ", title or "")
    return _NON_ALNUM.sub(" ", plain.lower()).strip()


def title_similarity(a: str, b: str) -> float:
    """两个标题的归一化相似度（0.0 ~ 1.0）。"""
    return SequenceMatcher(None, _normalize_title(a), _normalize_title(b)).ratio()


def _extract_doi(fields: Dict[str, str]) -> str:
    """从 fields 里提取 DOI（小写，去前缀）。"""
    raw = fields.get("doi", "").strip().lower()
    if not raw:
        return ""
    # 去掉 https://doi.org/ 前缀
    if raw.startswith("https://doi.org/"):
        raw = raw[16:]
    elif raw.startswith("http://doi.org/"):
        raw = raw[15:]
    elif raw.startswith("doi:"):
        raw = raw[4:]
    return DOI_RE.search(raw).group(0) if DOI_RE.search(raw) else raw


def find_duplicates(
    entries: List[Dict[str, Any]],
    threshold: float = 0.92,
) -> List[Dict[str, Any]]:
    """DOI 精确匹配优先，其次归一化标题相似度；同组保留先出现的条目。"""
    dups: List[Dict[str, Any]] = []
    for i, entry in enumerate(entries):
        doi = _extract_doi(entry["fields"])
        for prev in entries[:i]:
            prev_doi = _extract_doi(prev["fields"])
            if doi and doi == prev_doi:
                dups.append({
                    "kept_key": prev["key"],
                    "dup_key": entry["key"],
                    "reason": "doi",
                    "similarity": 1.0,
                })
                break
        else:
            # DOI 没命中才做标题相似度
            for prev in entries[:i]:
                sim = title_similarity(
                    entry["fields"].get("title", ""),
                    prev["fields"].get("title", ""),
                )
                if sim >= threshold:
                    dups.append({
                        "kept_key": prev["key"],
                        "dup_key": entry["key"],
                        "reason": "title",
                        "similarity": round(sim, 4),
                    })
                    break
    return dups


# ── 合并与 key 重命名 ──────────────────────────────────────────────────────────


def make_key(entry: Dict[str, Any], taken: Set[str]) -> str:
    """生成 author+year 风格 key，冲突时追加 a/b/c 后缀（wang2023 -> wang2023a）。

    依赖 author 和 year 字段；两者缺失时退化为 anon0000。
    """
    author_raw = entry["fields"].get("author", "").split(" and ")[0].strip()
    if "," in author_raw:
        last = author_raw.split(",")[0]
    else:
        last = author_raw.split()[-1] if author_raw.split() else "anon"
    last = _NON_ALNUM.sub("", last.lower()) or "anon"
    year = re.sub(r"\D", "", entry["fields"].get("year", ""))[:4] or "0000"
    base = f"{last}{year}"
    key = base
    suffix = 0
    while key in taken:
        suffix += 1
        key = f"{base}{chr(ord('a') + suffix - 1)}"
    return key


def merge_bib(
    paths: List[str],
    dedupe: bool = True,
    key_style: str = "author_year",
) -> Dict[str, Any]:
    """按顺序合并多个 .bib：DOI 去重 + key 冲突重命名。

    Args:
        paths: .bib 文件路径列表
        dedupe: 是否跨文件按 DOI 去重
        key_style: preserve（原样保留）| author_year（自动生成）

    Returns:
        {entries, renamed, key_map, total, files}，外加：
        - 读到一部分：missing / unreadable 列出**没读进来的**路径（无 error 键）
        - 一个都没读到：error 键（带真实原因）+ errors 逐条说明，引擎判 failed
        `files` 是**真正读到内容的文件**，不是"调用方给了什么"：全部读不到时它是空的
        （非空路径列表在引擎的 _has_substantive_output 里算实质产出，会把 failed 抬成 partial）。
    """
    merged: List[Dict[str, Any]] = []
    renamed: List[Dict[str, Any]] = []
    key_map: Dict[str, str] = {}
    taken: Set[str] = set()
    doi_to_key: Dict[str, str] = {}
    read_files: List[str] = []
    missing: List[str] = []      # 路径不存在
    unreadable: List[Dict[str, str]] = []   # 存在但读不出来（权限 / 是目录 / 解析炸了）

    for path in paths:
        p = Path(path).expanduser()
        if not p.exists():
            # 修复前是裸 continue：路径不存在不留任何痕迹。
            # 所有输入都缺时返回 {"entries": [], "total": 0} 且无 error 键 →
            # 引擎判 ok → 前端画 ✅，用户以为合并成功，实际上一个字节都没读到。
            missing.append(str(p))
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
            file_entries = parse_bib(text)
        except Exception as e:
            # 读不了（权限 / 是目录）或解析炸了（引号不配对会让 parse_bib 抛 ValueError）。
            # 记一笔继续合并其余文件，别让一份坏 .bib 把已经读到的条目全带走。
            unreadable.append({"file": str(p),
                               "error": "%s: %s" % (type(e).__name__, str(e) or repr(e))})
            continue
        read_files.append(str(p))

        for entry in file_entries:
            doi = _extract_doi(entry["fields"])
            # 跨文件 DOI 去重：遇到已见过的 DOI，跳过（用第一条的 key）
            if dedupe and doi and doi in doi_to_key:
                renamed.append({
                    "file": str(p),
                    "old_key": entry["key"],
                    "new_key": doi_to_key[doi],
                    "reason": "duplicate_doi",
                })
                continue

            old_key = entry["key"]
            new_key = old_key
            if new_key in taken:
                if key_style == "author_year":
                    new_key = make_key(entry, taken)
                else:
                    new_key = f"{new_key}-{len(taken)}"
                renamed.append({
                    "file": str(p),
                    "old_key": old_key,
                    "new_key": new_key,
                    "reason": "key_conflict",
                })
                key_map[old_key] = new_key

            if doi:
                doi_to_key[doi] = new_key
            taken.add(new_key)
            merged.append({**entry, "key": new_key})

    result: Dict[str, Any] = {
        "entries": merged,
        "renamed": renamed,
        "key_map": key_map,
        "total": len(merged),
        "files": read_files,
    }

    if read_files:
        # 部分成功：把没读进来的如实报出去，调用方能说"只合并了 2/3 个来源"。
        if missing:
            result["missing"] = missing
        if unreadable:
            result["unreadable"] = unreadable
        return result

    # 一个文件都没读到 → 这次合并什么都没做，必须报错而不是返回 total=0 的"成功"。
    # 路径逐个写进 error / errors：只报"合并失败"没有任何排查价值。
    reason = "、".join(
        ["%s（不存在）" % m for m in missing]
        + ["%s（%s）" % (u["file"], u["error"]) for u in unreadable]
    )
    result["error"] = "bibtex_manager 没读到任何输入文件（共 %d 个）：%s" % (len(paths), reason)
    result["errors"] = (
        ["%s 不存在" % m for m in missing]
        + ["%s 读不出来：%s" % (u["file"], u["error"]) for u in unreadable]
    )
    return result


def rewrite_citations(tex: str, key_map: Dict[str, str]) -> str:
    """把正文 \\cite{old1,old2} 按 key_map 改写，未命中的 key 原样保留。"""
    def _sub(m: "re.Match[str]") -> str:
        keys = [k.strip() for k in m.group(1).split(",")]
        return "\\cite{" + ",".join(key_map.get(k, k) for k in keys) + "}"
    return re.sub(r"\\cite\{([^}]+)\}", _sub, tex)


# ── run() 入口 ────────────────────────────────────────────────────────────────


def run(
    input: Optional[str] = None,
    inputs: Optional[List[str]] = None,
    dedupe: bool = False,
    similarity_threshold: float = 0.92,
    merge: bool = False,
    key_style: str = "author_year",
    output: Optional[str] = None,
    rewrite_tex: Optional[str] = None,
) -> Dict[str, Any]:
    """BibTeX 管理入口。

    单文件去重：input + dedupe
    多文件合并：inputs + merge

    Args:
        input: 单文件路径（与 inputs 二选一）
        inputs: 多文件路径，merge=true 时必填
        dedupe: 开启 DOI/标题相似度去重
        similarity_threshold: 标题相似度阈值（0.5-1.0）
        merge: 多文件合并模式
        key_style: preserve | author_year（冲突 key 重命名风格）
        output: 结果写回路径
        rewrite_tex: 把该 .tex 里的 \\cite{} 按 key_map 改写并另存
    """
    if merge:
        if not inputs:
            return {"error": "merge=true 需要 inputs 参数"}
        result = merge_bib(inputs, dedupe=dedupe, key_style=key_style)
        entries = result["entries"]
        key_map = result.get("key_map", {})
        if result.get("error"):
            # 一个输入都没读到：到此为止。
            # 别再写一个空 .bib 出去（那是个看着像交付物的 0 字节文件），
            # 也别让 output_file 这个非空字符串把引擎的 failed 抬成 partial。
            return result
    elif input:
        path = Path(input).expanduser()
        if not path.exists():
            return {"error": f".bib 不存在: {path}"}
        raw = path.read_text(encoding="utf-8", errors="replace")
        entries = parse_bib(raw)
        if not entries and _has_real_content(raw):
            # 有内容却一条都扫不出来 = 解析失败，不是"这个 .bib 本来就是空的"。
            #
            # 修复前这两种情况返回的 dict **只差 input 路径**
            # （total/kept/entries 全 0），_classify_result 都判 ok：
            # 实测 2026-10-01 拿 29 字节的 `this is not bibtex at all {{{`
            # 当输入，output= 照样写出 1 字节的 o5.bib 当交付物。
            # 跟 merge 分支同一个早退口径：别写空 .bib 出去，
            # 也别让 output_file 这个非空字符串把 failed 抬成 partial。
            # 只带 error 不带 input —— input 是路径字符串，
            # 在 _has_substantive_output 里算"实质产出"，会把 failed 抬成 partial。
            return {
                "error": (
                    "从 %s 解析出 0 条 BibTeX 条目，但文件有 %d 字节非注释内容，"
                    "它可能不是 BibTeX 文件（或已损坏）。开头内容：%r"
                    % (path, len(raw.encode("utf-8")), raw.strip()[:80])
                ),
            }
        if dedupe:
            duplicates = find_duplicates(entries, threshold=similarity_threshold)
            dup_keys = {d["dup_key"] for d in duplicates}
            kept = [e for e in entries if e["key"] not in dup_keys]
            result = {
                "input": str(path),
                "total": len(entries),
                "kept": len(kept),
                "removed": len(duplicates),
                "duplicates": duplicates,
                "entries": kept,
            }
            entries = kept
        else:
            result = {
                "input": str(path),
                "total": len(entries),
                "kept": len(entries),
                "removed": 0,
                "duplicates": [],
                "entries": entries,
            }
        key_map = {}
    else:
        return {"error": "需要 input 或 inputs 参数"}

    # 写回
    if output:
        out_path = Path(output).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            "\n\n".join(render_entry(e) for e in entries) + "\n",
            encoding="utf-8",
        )
        result["output_file"] = str(out_path)

    # 改写 \cite{}
    if rewrite_tex:
        tex_path = Path(rewrite_tex).expanduser()
        if not tex_path.is_file():
            # 修复前是 `if tex_path.exists():` —— 为假就整段跳过：不写、不报错，
            # 返回值里既没有 rewritten_tex 也没有任何提示，引擎判 ok。
            # 用户以为 \cite{} 已经被改写，实际什么都没发生，
            # 而且「改写了」和「路径写错了」在返回值里长得一模一样。
            # 用 is_file() 而不是 exists()：传进来一个目录时，exists() 为真，
            # read_text() 会抛 IsADirectoryError 逃出这个 skill。
            result["error"] = f"tex 文件不存在: {tex_path}"
            result["hint"] = (
                "rewrite_tex 指定的 .tex 没找到，\\cite{} 未被改写；"
                "请检查路径后重试（.bib 本身的处理结果仍有效，见 total / entries）"
            )
            return result
        try:
            new_tex = rewrite_citations(tex_path.read_text(encoding="utf-8"), key_map)
            new_path = tex_path.with_suffix(".rewritten.tex")
            new_path.write_text(new_tex, encoding="utf-8")
        except OSError as e:
            result["error"] = f"改写 .tex 失败: {tex_path} — {e}"
            return result
        result["rewritten_tex"] = str(new_path)

    return result


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--input", help="单文件路径（与 --inputs 二选一）")
    ap.add_argument("--inputs", nargs="+", dest="inputs", help="多文件路径（merge 模式）")
    ap.add_argument("--dedupe", action="store_true", help="开启去重")
    ap.add_argument("--similarity-threshold", dest="similarity_threshold", type=float, default=0.92)
    ap.add_argument("--merge", action="store_true", help="多文件合并模式")
    ap.add_argument("--key-style", dest="key_style", default="author_year",
                    choices=["preserve", "author_year"])
    ap.add_argument("--output", help="结果写回路径")
    ap.add_argument("--rewrite-tex", dest="rewrite_tex", help=".tex 文件路径，按 key_map 改写 \\cite{}")
    args = ap.parse_args()

    try:
        result = run(
            input=args.input,
            inputs=args.inputs,
            dedupe=args.dedupe,
            similarity_threshold=args.similarity_threshold,
            merge=args.merge,
            key_style=args.key_style,
            output=args.output,
            rewrite_tex=args.rewrite_tex,
        )
    except Exception as e:
        result = {"error": str(e)}

    print(json.dumps(result, ensure_ascii=False, indent=2))


# ────────────────────────── 注册函数 ──────────────────────────

# router_registry.dispatch 用 `run_fn(**input_data)` 展开调用，所以不能把 run()
# 直接扔给 registry（多传一个 key 就 TypeError）。适配器挑认识的参数转发，
# 缺参 / 异常翻成可读 error dict。
#
# 注意 run() 的入参名就叫 `input`（遮蔽内建名是历史契约），这里原样转发不改名。
_RUN_KEYS = (
    "input", "inputs", "dedupe", "similarity_threshold", "merge", "key_style",
    "output", "rewrite_tex",
)

METADATA = {
    "description": "BibTeX 管理：解析 .bib、按 DOI/标题相似度去重、合并多份文献库、重命名冲突 key、改写 \\cite{}",
    "version": SKILL_VERSION,
    "inputs": {
        "input": {"type": "str", "required": False, "description": "单个 .bib 文件路径（与 inputs 二选一）"},
        "inputs": {"type": "list[str]", "required": False,
                   "description": "多个 .bib 文件路径，merge=true 时必填"},
        "dedupe": {"type": "bool", "required": False, "default": False,
                   "description": "开启 DOI/标题相似度去重"},
        "similarity_threshold": {"type": "float", "required": False, "default": 0.92,
                                 "description": "标题相似度阈值（0.5-1.0）"},
        "merge": {"type": "bool", "required": False, "default": False, "description": "多文件合并模式"},
        "key_style": {"type": "str", "required": False, "default": "author_year",
                      "description": "preserve | author_year（冲突 key 重命名风格）"},
        "output": {"type": "str", "required": False, "description": "结果写回路径"},
        "rewrite_tex": {"type": "str", "required": False,
                        "description": "改写该 .tex 里的 \\cite{} 并另存为 .rewritten.tex"},
    },
    "outputs": {"type": "dict", "description": "{total, kept, removed, duplicates, entries, key_map...}；出错含 error"},
    "notes": "input 与 inputs 都没给时返回 error dict；output / rewrite_tex 会写盘。"
             "merge 模式下只读到部分输入时带 missing / unreadable 列表（不报错），"
             "一个输入都没读到时带 error（带真实原因）且不写盘",
}


def _dispatch(**kwargs: Any) -> Dict[str, Any]:
    """路由适配器：转发给 run()，缺参与异常都降级成 error dict。"""
    args: Dict[str, Any] = {k: kwargs[k] for k in _RUN_KEYS if k in kwargs}
    if "inputs" in kwargs and isinstance(kwargs["inputs"], str):
        # 单文件路径误传成字符串时规整成 list，否则 merge 模式会逐字符当文件名
        args["inputs"] = [s.strip() for s in kwargs["inputs"].split(",") if s.strip()]
    try:
        return run(**args)
    except Exception as e:  # noqa: BLE001 —— 解析/写盘异常一律降级，不让 dispatch 冒泡
        return {"error": f"bibtex_manager 执行失败：{type(e).__name__}: {e}"}


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, _dispatch, METADATA)


if __name__ == "__main__":
    main()
