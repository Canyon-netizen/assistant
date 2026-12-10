"""latex_compile skill — 调用 latexmk / xelatex 编译 LaTeX 项目。

依赖系统命令：latexmk 或 xelatex + pdflatex。Mac 通常有 BasicTeX / MacTeX。

v1.1.0 起含**纯静态**的多文件依赖解析（\\input / \\include 与主文件识别）：
只读文件、不调 latexmk，因此在没装 TeX 的机器上也能跑。
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Union

SKILL_NAME = "latex_compile"
SKILL_VERSION = "1.3.0"

_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{([^}]+)\}")

# LaTeX 的错误行以 "! " 开头。诊断写在 **stdout** 里（stderr 恒为空），
# 与 python_sandbox 相反，所以取错误要从 stdout 抓。
_LATEX_ERROR_RE = re.compile(r"^! .*", re.M)
_ERROR_TEXT_LIMIT = 400


def _compile_error(stdout: str, stderr: str, returncode: int) -> str:
    """编译失败时补的顶层 error 文本。

    与 python_sandbox._failure_error 同一个根因：工作流引擎的三态判定只看
    返回 dict 顶层的 _ERROR_KEYS，`success` 被 _META_KEYS 排除、不算错误信号。
    超时分支写了 `error`（"Timeout after Ns"），正常编译失败分支却漏了，
    于是 `returncode=1` + `success=False` 被判成 ok。

    优先取 stdout 里前 3 条 "! " 错误行（LaTeX 的真实诊断），
    没有则退回 stderr 尾部，都没有就退回 returncode。
    """
    hits = _LATEX_ERROR_RE.findall(stdout or "")
    if hits:
        return " | ".join(h.strip() for h in hits[:3])[:_ERROR_TEXT_LIMIT]
    tail = (stderr or "").strip()
    if tail:
        return tail[-_ERROR_TEXT_LIMIT:]
    return f"returncode={returncode}"


def _which_latex() -> str:
    """优先 latexmk，回退 xelatex / pdflatex。"""
    for cmd in ("latexmk", "xelatex", "pdflatex"):
        if shutil.which(cmd):
            return cmd
    raise FileNotFoundError(
        "未找到 LaTeX 编译器（latexmk、xelatex 或 pdflatex）。请安装 TeX 发行版并将编译器加入 PATH。"
    )


def _compile_launch_error(engine: str, error: FileNotFoundError | subprocess.TimeoutExpired) -> str:
    if isinstance(error, subprocess.TimeoutExpired):
        return f"Timeout after {error.timeout}s"
    if engine == "auto":
        return str(error)
    return f"无法启动 LaTeX 编译器 {engine}。请检查编译器是否已安装、PATH 和工作目录。"


def _strip_comments(text: str) -> str:
    """去掉 % 行注释：被注释掉的 \\input 是最常见的误判来源。

    已知局限：`\\%` 转义与 verbatim 环境内的 % 会被误切，论文里极少见，
    真踩到时应改为按 token 扫描而不是按行切。
    """
    return "\n".join(line.split("%", 1)[0] for line in text.splitlines())


def _scan_tex_deps(tex_path: Union[str, Path], seen: Optional[Set[Path]] = None) -> List[str]:
    """递归解析 \\input{} / \\include{}，返回闭包内所有 .tex 的绝对路径（首元素是自己）。

    指向不存在文件的引用也会记入结果（由调用方报"缺文件"），互相 include 的
    循环用 seen 去重，避免无限递归。
    """
    seen = seen if seen is not None else set()
    tex_path = Path(tex_path).resolve()
    if tex_path in seen:
        return []
    seen.add(tex_path)
    if not tex_path.exists():
        return [str(tex_path)]

    text = _strip_comments(tex_path.read_text(encoding="utf-8", errors="ignore"))
    deps = [str(tex_path)]
    for match in _INPUT_RE.finditer(text):
        target = match.group(1).strip()
        if not target:
            continue
        child = tex_path.parent / target
        if child.suffix == "":
            # LaTeX 里通常写 \input{chapters/intro}，省略 .tex 后缀
            child = child.with_name(child.name + ".tex")
        elif child.suffix.lower() != ".tex":
            # \input 指向非 .tex（如图）不在本步依赖范围内，不补后缀也不记入，
            # 否则会得到 plot.pdf.tex 这种不存在的路径
            continue
        deps.extend(_scan_tex_deps(child, seen))
    return deps


def find_main_file(root_dir: Union[str, Path]) -> Dict[str, Any]:
    """找主文件：含 \\documentclass 且没有被任何其他 .tex 引用。

    多个候选（例如同时存在投稿版和补充材料）时优先路径最浅的，
    并把全部候选回传，让调用方有机会显式指定。
    """
    root = Path(root_dir).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"{root} is not a directory")
    tex_files = sorted(root.rglob("*.tex"))
    if not tex_files:
        raise FileNotFoundError(f"no .tex files under {root}")

    included: Set[Path] = set()
    for f in tex_files:
        for dep in _scan_tex_deps(f)[1:]:
            # 统一 resolve，避开 /tmp -> /private/tmp 这类软链差异
            included.add(Path(dep).resolve())

    candidates: List[Path] = []
    for f in tex_files:
        if f.resolve() in included:
            continue
        body = _strip_comments(f.read_text(encoding="utf-8", errors="ignore"))
        if "\\documentclass" in body:
            candidates.append(f)
    if not candidates:
        raise RuntimeError(
            f"no main file under {root}: every \\documentclass file is \\input-ed by another file"
        )

    candidates.sort(key=lambda p: (len(p.relative_to(root).parts), str(p)))
    main = candidates[0]
    return {
        "main_file": str(main),
        "candidates": [str(c) for c in candidates],
        "tex_file_count": len(tex_files),
        "deps": _scan_tex_deps(main),
    }


# ── 项目模式：整项目编译 + 章节 scaffold ─────────────────────────────────────

_CHAPTER_TEMPLATE = r"""\section{%(title)s}
\label{sec:%(name)s}

%% TODO: draft the %(title)s section.

"""


def compile_project(
    project_dir: Union[str, Path],
    engine: str = "auto",
    timeout: int = 300,
    clean: bool = False,
) -> Dict[str, Any]:
    """编译多文件项目：自动定位主文件，PDF 统一输出到 <project_dir>/build。

    必须用 `latexmk -cd`（先切到主文件所在目录再跑），否则 `\\input{chapters/intro}`
    这类相对路径会在调用方的 cwd 下解析失败，报 "File not found" 却看不出原因。
    """
    root = Path(project_dir).resolve()
    info = find_main_file(root)
    main = Path(info["main_file"])
    out = root / "build"
    out.mkdir(exist_ok=True)
    cwd = main.parent

    try:
        if engine == "auto":
            engine = _which_latex()
        if engine == "latexmk":
            cmd = ["latexmk", "-pdf", "-cd", "-interaction=nonstopmode", f"-outdir={out}", str(main)]
        elif engine in ("xelatex", "pdflatex"):
            # 纯 TeX 引擎在主文件目录下解析相对路径。
            cmd = [engine, "-interaction=nonstopmode", "-output-directory", str(out), str(main)]
        else:
            raise ValueError(f"unknown engine: {engine}")

        if clean and engine == "latexmk":
            subprocess.run(["latexmk", "-c", str(main)], cwd=cwd, capture_output=True, timeout=timeout)
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        return {"success": False, "engine": engine, "project_dir": str(root),
                "main_file": str(main), "pdf_exists": False, "pdf_path": None,
                "error": _compile_launch_error(engine, error)}

    pdf_path = out / (main.stem + ".pdf")
    pdf_exists = pdf_path.exists()
    stdout_tail = proc.stdout[-2000:] if proc.stdout else ""
    stderr_tail = proc.stderr[-2000:] if proc.stderr else ""
    result = {
        "engine": engine,
        "project_dir": str(root),
        "main_file": str(main),
        "deps": info["deps"],
        "pdf_path": str(pdf_path) if pdf_exists else None,
        "pdf_exists": pdf_exists,
        "returncode": proc.returncode,
        "success": proc.returncode == 0 and pdf_exists,
        "stdout_tail": stdout_tail,
        "stderr_tail": stderr_tail,
    }
    if not result["success"]:
        result["error"] = _compile_error(proc.stdout or "", stderr_tail, proc.returncode)
    return result


def scaffold_chapter(
    project_dir: Union[str, Path],
    name: str,
    title: Optional[str] = None,
) -> Dict[str, Any]:
    """新增章节文件并把 \\input{chapters/<name>} 插到主文件的 \\end{document} 之前。

    已存在的章节直接报错而不是覆盖：章节文件里可能有用户刚写的正文。
    插到 \\end{document} 之前是唯一正确的位置——放到它之后整章会被静默忽略。
    """
    root = Path(project_dir).resolve()
    main = Path(find_main_file(root)["main_file"])
    chapters = root / "chapters"
    chapters.mkdir(exist_ok=True)
    chapter = chapters / (name if name.endswith(".tex") else f"{name}.tex")
    if chapter.exists():
        raise FileExistsError(f"{chapter} already exists; pick another name or delete it first")

    chapter.write_text(
        _CHAPTER_TEMPLATE % {"title": title or name, "name": chapter.stem}, encoding="utf-8"
    )
    main_text = main.read_text(encoding="utf-8")
    include_line = f"\\input{{chapters/{chapter.stem}}}"
    attached = False
    if include_line not in main_text and "\\end{document}" in main_text:
        main_text = main_text.replace("\\end{document}", f"{include_line}\n\\end{{document}}", 1)
        main.write_text(main_text, encoding="utf-8")
        attached = True
    return {
        "chapter_file": str(chapter),
        "main_file": str(main),
        "include_line": include_line,
        "attached": attached,
    }


# ── 参考文献审计（纯本地，不调编译器）────────────────────────────────────────

AUX_CITATION_RE = re.compile(r"\\citation\{([^}]*)\}")
AUX_BIBDATA_RE = re.compile(r"\\bibdata\{([^}]*)\}")
BIB_ENTRY_RE = re.compile(r"@([A-Za-z]+)\s*\{\s*([^,\s}]+)\s*,?", re.MULTILINE)
BIB_COMMENT_RE = re.compile(r"(?m)^\s*%.*$")
# @string / @preamble / @comment 不是文献条目，混进来会被误报成"未使用"
_BIB_NON_ENTRY_TYPES = frozenset({"string", "preamble", "comment"})


def _parse_aux(aux_path: Union[str, Path]) -> Dict[str, Any]:
    """解析 .aux：收集 \\citation 的 key 与 \\bibdata 的 bib 名。"""
    text = Path(aux_path).read_text(encoding="utf-8", errors="replace")
    cited: List[str] = []
    for m in AUX_CITATION_RE.finditer(text):
        for k in m.group(1).split(","):
            k = k.strip()
            if k and k != "*":  # \nocite{*} 不是真实 key
                cited.append(k)
    bibdata: List[str] = []
    for m in AUX_BIBDATA_RE.finditer(text):
        bibdata.extend(b.strip() for b in m.group(1).split(",") if b.strip())
    return {"cited_keys": sorted(set(cited)), "bibdata": bibdata}


def _read_bib_keys(bib_path: Union[str, Path]) -> Dict[str, str]:
    """读 .bib 返回 {key: entry_type}；先整行剥掉 % 注释。"""
    text = BIB_COMMENT_RE.sub("", Path(bib_path).read_text(encoding="utf-8", errors="replace"))
    return {
        m.group(2): m.group(1).lower()
        for m in BIB_ENTRY_RE.finditer(text)
        if m.group(1).lower() not in _BIB_NON_ENTRY_TYPES
    }


def _resolve_bib_paths(aux_path: Path, bibdata: List[str]) -> List[Path]:
    """按 \\bibdata 里的名字找 .bib 文件。

    不能只看 .aux 同目录：项目模式下 `latexmk -outdir=build` 把 .aux 放进 build/，
    而 .bib 照惯例放在项目根，于是 `\\bibdata{refs}` 会解析成 build/refs.bib 而落空
    ——表现为"所有引用都缺失"，看起来像 .bib 写错了，实际是路径找错地方。
    因此按 [.aux 目录, 上一层] 顺序探测；都没找到时返回 .aux 同目录的路径（不存在
    即不计入 bib_files，其条目自然算缺失，由调用方决定怎么提示）。
    """
    search_dirs = [aux_path.parent]
    parent = aux_path.parent.parent
    if parent != aux_path.parent:
        search_dirs.append(parent)
    resolved: List[Path] = []
    for name in bibdata:
        for d in search_dirs:
            cand = d / f"{name}.bib"
            if cand.exists():
                resolved.append(cand)
                break
        else:
            resolved.append(aux_path.parent / f"{name}.bib")
    return resolved


def audit_bib(
    aux_file: Union[str, Path],
    bib_files: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """missing = 引用了但 .bib 里没有；unused = .bib 里有但没被引用。

    .aux 只有编译过一次才存在；缺失时返回 error 字段而不是抛异常，避免打断会话。
    """
    aux_path = Path(aux_file)
    if not aux_path.exists():
        return {"error": f"找不到 {aux_path}，请先用 action=compile 编译一次"}
    aux = _parse_aux(aux_path)
    paths = [Path(p) for p in bib_files] if bib_files else _resolve_bib_paths(
        aux_path, aux["bibdata"]
    )
    available: Dict[str, str] = {}
    for p in paths:
        if p.exists():
            available.update(_read_bib_keys(p))
    cited = set(aux["cited_keys"])
    return {
        "aux": str(aux_path),
        "bib_files": [str(p) for p in paths if p.exists()],
        "cited_keys": aux["cited_keys"],
        "missing_keys": [k for k in aux["cited_keys"] if k not in available],
        "unused_keys": sorted(k for k in available if k not in cited),
        "entry_count": len(available),
    }


def run(
    source: Optional[str] = None,
    engine: str = "auto",
    output_dir: str = ".",
    timeout: int = 120,
    clean: bool = False,
    project_dir: Optional[str] = None,
    scaffold: Optional[str] = None,
    scaffold_title: Optional[str] = None,
    action: str = "compile",
    aux_file: Optional[str] = None,
    bib_files: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """编译 .tex 文件或整个项目，或只做参考文献审计。

    Args:
        source: .tex 文件路径（单文件模式）
        engine: auto | latexmk | xelatex | pdflatex
        output_dir: 输出目录（单文件模式；项目模式固定为 <project_dir>/build）
        timeout: 超时秒数（默认 120s）
        clean: 编译前先清理 aux/bbl/... 临时文件
        project_dir: 项目根目录（多文件模式，自动识别主文件）
        scaffold: 编译前新建章节，如 "method"（写入 chapters/ 并挂到主文件）
        scaffold_title: scaffold 章节的 \\section 标题，默认用章节名
        action: compile（默认）| audit（只解析 .aux/.bib，不调编译器）
        aux_file: audit 用；默认取 source 同名的 .aux
        bib_files: audit 用；默认按 .aux 里的 \\bibdata 推导
    """
    if action == "audit":
        if not aux_file and not source:
            raise ValueError("action=audit needs either aux_file or source")
        return audit_bib(aux_file or Path(source).with_suffix(".aux"), bib_files)

    # 项目模式优先：给了 project_dir 就按多文件项目处理
    if project_dir:
        result = compile_project(project_dir, engine=engine, timeout=timeout, clean=clean)
        if scaffold:
            result["scaffold"] = scaffold_chapter(project_dir, scaffold, scaffold_title)
        return result

    if not source:
        raise ValueError("need either source (single file) or project_dir (multi-file project)")
    source_path = Path(source).resolve()
    if not source_path.exists():
        raise FileNotFoundError(f"找不到 {source}")
    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)

    try:
        if engine == "auto":
            engine = _which_latex()
        if engine == "latexmk":
            cmd = ["latexmk", "-pdf", "-interaction=nonstopmode", str(source_path)]
        elif engine in ("xelatex", "pdflatex"):
            cmd = [engine, "-interaction=nonstopmode", "-output-directory", str(out), str(source_path)]
        else:
            raise ValueError(f"unknown engine: {engine}")

        if clean and engine == "latexmk":
            subprocess.run(
                ["latexmk", "-c", str(source_path)],
                cwd=out,
                capture_output=True,
                timeout=timeout,
            )
        proc = subprocess.run(
            cmd, cwd=out, capture_output=True, text=True, timeout=timeout
        )
        pdf_name = source_path.stem + ".pdf"
        pdf_path = out / pdf_name
        pdf_exists = pdf_path.exists()
        stdout_tail = proc.stdout[-2000:] if proc.stdout else ""
        stderr_tail = proc.stderr[-2000:] if proc.stderr else ""
        result = {
            "engine": engine,
            "source": str(source_path),
            "output_dir": str(out),
            "pdf_path": str(pdf_path) if pdf_exists else None,
            "pdf_exists": pdf_exists,
            "returncode": proc.returncode,
            "success": proc.returncode == 0 and pdf_exists,
            "stdout_tail": stdout_tail,
            "stderr_tail": stderr_tail,
        }
        if not result["success"]:
            # 错误文本从**完整** stdout 抓（不是截过的 stdout_tail）：
            # 长文档的 "!" 行会掉出最后 2000 字符，那是唯一有价值的诊断。
            result["error"] = _compile_error(proc.stdout or "", stderr_tail, proc.returncode)
        return result
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        return {
            "engine": engine,
            "source": str(source_path),
            "output_dir": str(out),
            "pdf_exists": False,
            "pdf_path": None,
            "success": False,
            "error": _compile_launch_error(engine, error),
        }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--source", default=None, help=".tex 文件路径（单文件模式）")
    ap.add_argument("--project-dir", dest="project_dir", default=None,
                    help="项目根目录（多文件模式，自动识别主文件）")
    ap.add_argument("--scaffold", default=None,
                    help="新增章节名，如 method（写入 chapters/ 并挂到主文件）")
    ap.add_argument("--scaffold-title", dest="scaffold_title", default=None,
                    help="scaffold 章节的 \\section 标题，默认用章节名")
    ap.add_argument("--engine", default="auto",
                    choices=["auto", "latexmk", "xelatex", "pdflatex"])
    ap.add_argument("--action", default="compile", choices=["compile", "audit"],
                    help="audit = 只解析 .aux/.bib，不调用编译器")
    ap.add_argument("--aux-file", dest="aux_file", default=None,
                    help="audit 用；默认取 source 同名的 .aux")
    ap.add_argument("--bib-files", dest="bib_files", nargs="+", default=None,
                    help="audit 用；默认按 .aux 里的 \\bibdata 推导")
    ap.add_argument("--output-dir", dest="output_dir", default=".")
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--clean", action="store_true")
    args = ap.parse_args()
    try:
        result = run(
            source=args.source,
            engine=args.engine,
            output_dir=args.output_dir,
            timeout=args.timeout,
            clean=args.clean,
            project_dir=args.project_dir,
            scaffold=args.scaffold,
            scaffold_title=args.scaffold_title,
            action=args.action,
            aux_file=args.aux_file,
            bib_files=args.bib_files,
        )
    except Exception as e:
        result = {"success": False, "error": str(e)}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()