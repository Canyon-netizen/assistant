"""latex_render skill — LaTeX 公式 → 透明 PNG。"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    _MATPLOTLIB_AVAILABLE = True
except ImportError:
    _MATPLOTLIB_AVAILABLE = False

try:
    from PIL import Image, ImageChops
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False

SKILL_NAME = "latex_render"
SKILL_VERSION = "1.0.0"
_CACHE_DIR = Path("data/latex_cache")

_LATEX_TEMPLATE = r"""\documentclass[12pt,varwidth]{standalone}
\usepackage{amsmath,amssymb}
\usepackage[active,tightpage,textmath]{preview}
\begin{document}
$\displaystyle %s$
\end{document}
"""


def _has_latex() -> bool:
    """系统需要同时具备 latex 与 dvipng 才能走 LaTeX 引擎。"""
    return bool(shutil.which("latex") and shutil.which("dvipng"))


def _render_mathtext(latex: str, fontsize: int, color: str, dpi: int, display: bool, out: Path) -> None:
    """matplotlib 引擎：无需系统 LaTeX，字体为 Computer Modern。"""
    if not _MATPLOTLIB_AVAILABLE:
        raise RuntimeError("matplotlib not available")
    matplotlib.rcParams["mathtext.fontset"] = "cm"
    # matplotlib 的 mathtext 不认 \displaystyle，会抛
    # "ParseFatalException: Unknown symbol: \displaystyle"。
    # display 只影响字号缩放，不能靠该宏实现。
    scale = 1.15 if display else 1.0
    body = f"${latex}$"

    fig = plt.figure(figsize=(0.05, 0.05))
    text = fig.text(0, 0, body, fontsize=fontsize * scale, color=color)
    fig.canvas.draw()
    bbox = text.get_window_extent(fig.canvas.get_renderer())
    fig.set_size_inches((bbox.width + 10) / fig.dpi, (bbox.height + 10) / fig.dpi)
    fig.savefig(out, dpi=dpi, transparent=True, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)


def _engine_error(exc: Exception) -> str:
    """把 CalledProcessError 压成一行人话（丢掉整段 stderr 噪声）。"""
    if isinstance(exc, subprocess.CalledProcessError):
        detail = (exc.stderr or b"").decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        tail = [ln for ln in detail.splitlines() if ln.strip()]
        return f"exit {exc.returncode}: {tail[-1] if tail else 'no output'}"
    return f"{type(exc).__name__}: {exc}"


def _exc_one_line(exc: Exception) -> str:
    """把 matplotlib 的多行报错压成一行。

    ParseFatalException 的 str() 会带上原文片段和 `^` 指示列，粘到聊天气泡里
    是好几行乱码；这里只留第一行有信息的（"Unknown symbol: X" 那行）。
    """
    text = str(exc)
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("^") and line != text.strip():
            return line
    return text.strip().splitlines()[0] if text.strip() else type(exc).__name__


# 出图「成功」的判据：图里真的有墨。
# 2026-10-01 实测：latex 引擎对 `§§§` 这类认不出的输入**编译成功**，
# dvipng -T tight 裁出一张 4×4、0% 非白像素的**全白图**，
# 旧实现只读尺寸就返回 path/width_px/height_px/bytes，宣称渲染成功。
# 调用方拿到的 path 指向一张空白 PNG，界面上还画了个像公式的框。
#
# 阈值取 0.2%：任何真实公式的着墨率都在百分之几以上，
# 而全白图是 0.0%，两者差着好几个数量级，不存在边界争议。
_BLANK_INK_RATIO = 0.002


def _ink_ratio(out: Path) -> Optional[float]:
    """图里真正有墨的像素比例。None = 测不了（PIL 缺失或图读不开）。

    两种底色都要认：
      · latex 引擎 dvipng -bg Transparent → 透明底，有 alpha 就是墨
      · mathtext 白底 → 和出现最多的那个颜色不同就是墨
    """
    if not _PIL_AVAILABLE:
        return None
    try:
        with Image.open(out) as im:
            rgba = im.convert("RGBA")
            w, h = rgba.size
            total = w * h
            if total == 0:
                return 0.0
            alpha = rgba.getchannel("A")
            a_lo = alpha.getextrema()[0]
            if a_lo < 250:
                # 透明底：alpha 明显大于 0 的地方才算墨
                hist = alpha.histogram()
                ink = total - sum(hist[:17])
            else:
                # 不透明底：和众数颜色不同的像素才算墨
                rgb = rgba.convert("RGB")
                colors = rgb.getcolors(maxcolors=1 << 20)
                if not colors:            # 颜色多到数不完 = 不可能是单色底
                    return None
                bg = max(colors)[1]
                diff = ImageChops.difference(rgb, Image.new("RGB", rgb.size, bg))
                hist = diff.convert("L").histogram()
                ink = total - hist[0]
    except Exception:
        return None
    return ink / float(total)


def _describe(out: Path, engine_name: str, cached: bool = False) -> Dict[str, Any]:
    """出图成功后的统一返回形状。

    ⚠ 「编译没报错」不等于「图里有东西」。这里多验一道着墨率：
    认不出的输入会让引擎顺利产出一张全白图，旧实现照样返回 path。
    空白图必须报失败，否则 render_batch 会把它计进 rendered。
    """
    ink = _ink_ratio(out)
    if ink is not None and ink < _BLANK_INK_RATIO:
        return {
            "error": "渲染出了空白图：引擎编译通过，但图里没有任何可见内容",
            "path": None, "engine": engine_name, "blank": True,
            "ink_ratio": round(ink, 6),
            "hint": ("输入可能被引擎丢掉了。检查：① 是否含引擎不支持的宏或字符"
                     "（如 CJK 汉字在 mathtext 下会变成方块）"
                     "② 是否只是空白/标点，没有可排版的内容"),
        }
    if _PIL_AVAILABLE:
        with Image.open(out) as img:
            width, height = img.size
        out_d = {"path": str(out), "engine": engine_name, "width_px": width,
                 "height_px": height, "bytes": out.stat().st_size, "cached": cached}
    else:
        out_d = {"path": str(out), "engine": engine_name, "cached": cached}
    if ink is not None:
        out_d["ink_ratio"] = round(ink, 6)
        out_d["blank_checked"] = True
    else:
        # 测不了就说测不了，不能让调用方以为「验过了所以有内容」
        out_d["blank_checked"] = False
    return out_d


def _render_via_latex(latex: str, fontsize: int, dpi: int, out: Path) -> None:
    """系统 LaTeX 引擎：编译临时 .tex，再用 dvipng 转透明 PNG。"""
    with tempfile.TemporaryDirectory(prefix="latex_render_") as tmp:
        work = Path(tmp)
        tex = work / "formula.tex"
        tex.write_text(_LATEX_TEMPLATE % latex, encoding="utf-8")
        subprocess.run(
            ["latex", "-interaction=nonstopmode", "-halt-on-error", tex.name],
            cwd=work, capture_output=True, timeout=60, check=True,
        )
        # out 必须是绝对路径：dvipng 以 cwd=work（临时目录）解析 -o，
        # 传相对路径会写进临时目录后被删掉，报 "cannot open output file"。
        subprocess.run(
            [
                "dvipng", "-T", "tight", "-D", str(dpi),
                "-bg", "Transparent", "-fg", "Black",
                "-o", str(Path(out).resolve()), "formula.dvi",
            ],
            cwd=work, capture_output=True, timeout=60, check=True,
        )


def run(
    latex: str | None = None,
    fontsize: int = 20,
    color: str = "#1a1a1a",
    dpi: int = 200,
    engine: str = "auto",
    out_dir: str = str(_CACHE_DIR),
    display: bool = True,
    formulas: Sequence[str] | None = None,
    manifest_path: str | None = None,
) -> Dict[str, Any]:
    """渲染公式，返回 PNG 路径与尺寸。"""
    if not _MATPLOTLIB_AVAILABLE:
        return {"error": "matplotlib not available", "path": None}

    # Batch mode
    if formulas is not None:
        return render_batch(formulas, fontsize, dpi, engine, out_dir, manifest_path)

    if latex is None:
        raise ValueError("latex is required")

    body = latex.strip().strip("$").strip()
    if not body:
        raise ValueError("latex must not be empty")
    chosen = engine
    if engine == "auto":
        chosen = "latex" if _has_latex() else "mathtext"
    # 引擎降级留痕；None = 本次没有发生降级
    _downgraded_from = None

    key = hashlib.sha256(
        f"{body}|{fontsize}|{color}|{dpi}|{chosen}|{display}".encode("utf-8")
    ).hexdigest()[:16]
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    out = target_dir / f"{key}.png"

    def _cache_path(engine_name: str) -> Path:
        digest = hashlib.sha256(
            f"{body}|{fontsize}|{color}|{dpi}|{engine_name}|{display}".encode("utf-8")
        ).hexdigest()[:16]
        return target_dir / f"{digest}.png"

    if out.exists():
        # 缓存命中**也必须过 _describe**。
        # 2026-10-01 修空白校验时漏了这一条：第一次调用正确报出「空白图」，
        # 但那张空白 PNG 已经落盘，于是第二次调用命中缓存，
        # 走的是这段没校验的旧分支，又把 path 交了出去 ——
        # 实测第 1 次 error、第 2/3 次 cached=True + path 非空。
        # 「第一次诚实、第二次开始说谎」比一直说谎更难查。
        return _describe(out, chosen, cached=True)

    if chosen == "latex":
        try:
            _render_via_latex(body, fontsize, dpi, out)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            # auto 模式下 latex 失败不该整条链路断掉：退回 mathtext 还能出图。
            # 显式指定 engine=latex 则如实报错，由调用方决定要不要换引擎。
            if engine != "auto":
                return {"error": f"latex 引擎渲染失败: {_engine_error(exc)}", "path": None,
                        "engine": chosen, "hint": "可改用 engine='mathtext'（只需 matplotlib）"}
            chosen = "mathtext"
            out = _cache_path(chosen)
            # 降级本身要留痕：latex 认不出的宏（\displaystyle、\tfrac、
            # CJK 汉字等）走 mathtext 往往能出图，但**图和 LaTeX 排版不一样**，
            # 汉字还会被替换成方块。不说一声，调用方无从知道拿到的是降级品。
            _downgraded_from = "latex"
        else:
            # latex 已经出图成功，**到此为止**。
            # 早先这里是无条件再跑一遍 _render_mathtext，导致两个后果：
            #   1. mathtext 认不出的宏（如 \displaystyle）会让整条链路报错，
            #      把明明已经生成的 PNG 报成 path=None；
            #   2. 能认的公式则被 mathtext 悄悄覆盖 —— 返回 engine="latex"，
            #      图却根本不是 latex 画的，来源标注是假的。
            return _describe(out, chosen)

    try:
        _render_mathtext(body, fontsize, color, dpi, display, out)
    except (ValueError, RuntimeError, OSError) as exc:
        if chosen == "mathtext":
            return {"error": f"mathtext 渲染失败: {_exc_one_line(exc)}", "path": None,
                    "engine": chosen,
                    "hint": "mathtext 只支持常见 LaTeX 子集；可改用 engine='latex'"}
        return {"error": f"渲染失败: {_exc_one_line(exc)}", "path": None, "engine": chosen}

    described = _describe(out, chosen)
    if _downgraded_from and "error" not in described:
        described["warning"] = (
            "%s 引擎渲染失败，已降级到 %s。LaTeX 宏包/排版规则不再生效，"
            "CJK 汉字会被替换成方块。" % (_downgraded_from, chosen))
        described["downgraded_from"] = _downgraded_from
    return described


def render_batch(
    formulas: Sequence[str],
    fontsize: int = 20,
    dpi: int = 200,
    engine: str = "auto",
    out_dir: str = str(_CACHE_DIR),
    manifest_path: str | None = None,
) -> Dict[str, Any]:
    """批量渲染，逐条降级：单条失败不影响其余公式。"""
    if not _MATPLOTLIB_AVAILABLE:
        return {"items": [], "rendered": 0, "failed": len(formulas), "error": "matplotlib not available"}

    items: list[Dict[str, Any]] = []
    for latex in formulas:
        try:
            result = run(latex=latex, fontsize=fontsize, dpi=dpi, engine=engine, out_dir=out_dir)
            items.append({"latex": latex, "error": None, **result})
        except (subprocess.CalledProcessError, ValueError, RuntimeError) as exc:
            try:
                fallback = run(latex=latex, fontsize=fontsize, dpi=dpi,
                               engine="mathtext", out_dir=out_dir)
                items.append({"latex": latex, "error": None, "fallback": True, **fallback})
            except Exception as inner:
                items.append({"latex": latex, "path": None, "error": f"{exc} | fallback: {inner}"})

    payload = {
        "items": items,
        "rendered": sum(1 for i in items if i.get("path")),
        "failed": sum(1 for i in items if not i.get("path")),
    }
    if manifest_path:
        Path(manifest_path).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return payload


def to_dict() -> Dict[str, Any]:
    return {"name": SKILL_NAME, "version": SKILL_VERSION}


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """反序列化**技能身份**。

    ⚠⚠ 2026-10-22 修：这里原来写的是 `return latex_render()`
    ⇒ 而**本模块没有 `latex_render` 这个东西**（它是**函数式**技能，不是类）
    ⇒ ⇒ **一调就 NameError** ⇒ 11 个技能模块都是这个模板 ⇒ 全部坏了。
    ⇒ ⚖ 这些技能是**无状态**的（没有实例可还原）⇒ 只回**身份**。
    """
    return {"name": str(data.get("name") or SKILL_NAME),
            "version": str(data.get("version") or SKILL_VERSION)}
