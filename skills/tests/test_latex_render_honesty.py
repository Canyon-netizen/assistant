#!/usr/bin/env python3
# skills/tests/test_latex_render_honesty.py
#
# 被测对象：latex_render 不能把「引擎编译通过」当成「图里有东西」
#
# 为什么钉：2026-10-01 真机冒烟（网络+LLM 全断）时发现，
# 喂 `§§§` 这种引擎认不出的输入，latex 引擎**编译成功**，
# dvipng -T tight 裁出一张 4×4、**0% 非白像素的全白图**，
# 而 run() 照样返回 path / width_px / height_px / bytes，
# 没有任何 error —— 调用方拿到的 path 指向一张空白 PNG。
#
# 同一次冒烟还抓到第二件事：输入中文时 latex 引擎编译失败，
# 代码静默降级到 mathtext，而 matplotlib 只在 **stderr** 打印
# "Font 'rm' does not have a glyph for '中', substituting with a dummy symbol"，
# 调用方什么都不知道，拿到的是一张**用方块代替汉字**的图，
# 看上去和正常渲染没有区别。
#
# 「编译没报错」和「渲染出了正确内容」是两件事，这里钉的是后者。
"""latex_render：空白图不许报成功，降级必须留痕。"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research import latex_render as LR  # noqa: E402

needs_pil = pytest.mark.skipif(not LR._PIL_AVAILABLE, reason="PIL 不可用，无法测着墨率")
needs_mpl = pytest.mark.skipif(not LR._MATPLOTLIB_AVAILABLE, reason="matplotlib 不可用")


# ────────── _ink_ratio：手工构造图，不依赖任何渲染引擎 ──────────

def _write_png(path, size, pixels):
    from PIL import Image
    im = Image.new("RGBA", size)
    im.putdata(pixels)
    im.save(str(path))
    return path


@needs_pil
def test_全白图着墨率为零(tmp_path):
    p = _write_png(tmp_path / "blank.png", (8, 8), [(255, 255, 255, 255)] * 64)
    assert LR._ink_ratio(p) == 0.0


@needs_pil
def test_透明底的全空图着墨率为零(tmp_path):
    """latex 引擎走 dvipng -bg Transparent，底是完全透明的。"""
    p = _write_png(tmp_path / "t.png", (8, 8), [(0, 0, 0, 0)] * 64)
    assert LR._ink_ratio(p) == 0.0


@needs_pil
def test_有笔画的白底图着墨率不为零(tmp_path):
    px = [(255, 255, 255, 255)] * 63 + [(0, 0, 0, 255)]
    p = _write_png(tmp_path / "ink.png", (8, 8), px)
    r = LR._ink_ratio(p)
    assert r > 0, "有笔画却测成 0：%r" % r


@needs_pil
def test_透明底上有笔画也算墨(tmp_path):
    px = [(0, 0, 0, 0)] * 63 + [(0, 0, 0, 255)]
    p = _write_png(tmp_path / "tink.png", (8, 8), px)
    assert LR._ink_ratio(p) > 0


# ────────── _describe：空白图必须报失败 ──────────

@needs_pil
def test_describe对空白图不许返回成功(tmp_path):
    blank = _write_png(tmp_path / "b.png", (4, 4), [(255, 255, 255, 255)] * 16)
    out = LR._describe(blank, "latex")
    assert out.get("path") is None, "空白图被当成了渲染成功：%r" % out
    assert out.get("error"), "没有说明为什么失败：%r" % out
    assert out.get("blank") is True


@needs_pil
def test_describe对有内容的图照常返回成功(tmp_path):
    px = [(255, 255, 255, 255)] * 48 + [(0, 0, 0, 255)] * 16
    good = _write_png(tmp_path / "g.png", (8, 8), px)
    out = LR._describe(good, "latex")
    assert out.get("path"), "正常图被判成空白：%r" % out
    assert "error" not in out
    assert out.get("blank_checked") is True
    assert out.get("ink_ratio", 0) > LR._BLANK_INK_RATIO


@needs_pil
def test_测不了的时候必须说测不了(tmp_path):
    """图读不开 → 返回 None，调用方要能从 blank_checked 看出没验过。"""
    junk = tmp_path / "not_an_image.png"
    junk.write_bytes(b"not a png at all")
    assert LR._ink_ratio(junk) is None


# ────────── run()：真机（需要渲染引擎） ──────────

@needs_mpl
def test_空白输入不许返回可用path(tmp_path):
    """真机复现：旧实现对 `§§§` 返回 4×4 全白图 + path。"""
    r = LR.run(latex="§§§", display=False, out_dir=str(tmp_path))
    if r.get("error") and "latex 渲染失败" in str(r.get("error")):
        pytest.skip("本机 latex 引擎直接报错（非静默空白），属另一种失败路径")
    if r.get("path"):
        # 没报错就必须真有内容
        assert r.get("ink_ratio", 0) > LR._BLANK_INK_RATIO, (
            "返回了可用 path，但着墨率 %r —— 又是一张空白图：%r"
            % (r.get("ink_ratio"), r))


@pytest.fixture
def blank_formula(monkeypatch):
    formula = "blank-fixture"
    actual_render = LR._render_mathtext
    rendered_paths = []

    def render(formula_text, fontsize, color, dpi, display, out):
        if formula_text != formula:
            return actual_render(formula_text, fontsize, color, dpi, display, out)
        rendered_paths.append(out)
        _write_png(out, (4, 4), [(255, 255, 255, 255)] * 16)

    monkeypatch.setattr(LR, "_render_mathtext", render)
    return formula, rendered_paths


@needs_mpl
@needs_pil
def test_缓存命中时也必须重新校验(tmp_path, blank_formula):
    formula, rendered_paths = blank_formula
    for _ in range(3):
        result = LR.run(latex=formula, engine="mathtext", out_dir=str(tmp_path))
        assert result["path"] is None
        assert result["blank"] is True
        assert result["error"]
    assert len(rendered_paths) == 1
    assert rendered_paths[0].is_file()


@needs_mpl
def test_合法公式缓存命中仍正常(tmp_path):
    """反向自证：缓存路径统一走 _describe 之后，正常公式不能被误伤。"""
    a = LR.run(latex=r"\frac{a}{b}", display=False, out_dir=str(tmp_path))
    b = LR.run(latex=r"\frac{a}{b}", display=False, out_dir=str(tmp_path))
    assert b.get("cached") is True, "第二次没命中缓存，本用例没测到缓存分支：%r" % b
    assert not b.get("error"), "缓存命中的正常公式被误判：%r" % b
    assert b.get("path") and Path(b["path"]).exists()
    assert b.get("ink_ratio", 0) > LR._BLANK_INK_RATIO


@needs_mpl
def test_合法公式照常渲染(tmp_path):
    """反向自证：修复不能把「不撒谎」做成「什么都不出」。"""
    r = LR.run(latex=r"\frac{a}{b}", display=False, out_dir=str(tmp_path))
    assert not r.get("error"), "合法公式渲染失败：%r" % r
    assert r.get("path") and Path(r["path"]).exists()
    assert r.get("ink_ratio", 0) > LR._BLANK_INK_RATIO


@needs_mpl
@needs_pil
@pytest.mark.parametrize("tex_available", [False, True])
def test_降级必须留痕(tmp_path, monkeypatch, tex_available):
    monkeypatch.setattr(LR, "_has_latex", lambda: tex_available)

    def failed_tex(*_):
        raise subprocess.CalledProcessError(1, ["latex"])

    monkeypatch.setattr(LR, "_render_via_latex", failed_tex)
    options = {"latex": r"\frac{a}{b}", "out_dir": str(tmp_path), "display": False}
    first = LR.run(**options)
    reopened = LR.run(**options)
    reason = "系统 LaTeX 渲染失败" if tex_available else "未找到系统命令"

    assert first["cached"] is False
    assert reopened["cached"] is True
    assert reopened["path"] == first["path"]
    for result in (first, reopened):
        assert result["path"]
        assert result["engine"] == "mathtext"
        assert result["downgraded_from"] == "latex"
        assert reason in result["warning"]

    explicit = LR.run(engine="mathtext", **options)
    assert explicit["path"] == reopened["path"]
    assert "warning" not in explicit
    assert "downgraded_from" not in explicit


@needs_mpl
@needs_pil
def test_batch把空白算进failed(tmp_path, blank_formula):
    formula, _ = blank_formula
    result = LR.render_batch([r"\frac{a}{b}", formula], engine="mathtext", out_dir=str(tmp_path))
    assert result["rendered"] == 1
    assert result["failed"] == 1
    assert result["items"][0]["path"]
    assert result["items"][0]["error"] is None
    assert result["items"][1]["path"] is None
    assert result["items"][1]["blank"] is True
    assert result["items"][1]["error"]


# ────────── 变异自测：把空白检查拿掉，缺陷必须复活 ──────────

_SRC = ROOT / "skills" / "research" / "latex_render.py"


def _load_mutant(path, tag):
    import importlib.util
    spec = importlib.util.spec_from_file_location("mutant_latex_" + tag, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mutate(tmp_path, old, new, tag, check):
    src = _SRC.read_text(encoding="utf-8")
    assert old in src, "变异锚点失效：latex_render.py 里找不到 %r" % old[:60]
    mutated = src.replace(old, new, 1)
    assert mutated != src, "变异没有生效：%r" % old[:60]
    copy = tmp_path / ("latex_render_" + tag + ".py")
    copy.write_text(mutated, encoding="utf-8")
    check(_load_mutant(copy, tag))


@needs_pil
def test_变异_拿掉空白检查_blank图又会报成功(tmp_path):
    """2026-10-01 的原始缺陷：_describe 只读尺寸就返回 path。"""
    def check(m):
        blank = _write_png(tmp_path / "b.png", (4, 4), [(255, 255, 255, 255)] * 16)
        out = m._describe(blank, "latex")
        assert out.get("path"), "变异未生效：空白图没被当成成功"
    _mutate(
        tmp_path,
        '    ink = _ink_ratio(out)\n',
        '    ink = None\n',
        "blank", check)


@needs_mpl
@needs_pil
def test_变异_缓存分支又绕过校验(tmp_path):
    """缓存分支若跳过校验，第二次会返回第一次拒绝的空白文件。"""
    def check(m):
        def render_blank(latex, fontsize, dpi, out):
            _write_png(out, (4, 4), [(255, 255, 255, 255)] * 16)

        m._render_via_latex = render_blank
        options = {"latex": "x", "engine": "latex", "out_dir": str(tmp_path)}
        first = m.run(**options)
        cached = m.run(**options)
        assert first["path"] is None and first["blank"]
        assert cached["cached"] is True and cached["path"]

    _mutate(
        tmp_path,
        "            return _describe(out, chosen, cached=True)\n",
        '            return {"path": str(out), "engine": chosen, "cached": True}\n',
        "cache",
        check,
    )


@needs_pil
def test_变异_阈值被归零_空白检查形同虚设(tmp_path):
    """阈值归零时 `0.0 < 0.0` 为假，所有图（含空白）都算「有内容」，检查等于不存在。

    ⚠ 第一版把阈值抬到 1.0，守卫立刻报「变异未生效」——
    因为空白图 ink=0.0，`0.0 < 1.0` 仍然成立，拦截照旧。
    「把阈值调大」不会关掉下限检查，**只有调到 0 才会**。
    """
    def check(m):
        from PIL import Image
        blank = tmp_path / "b.png"
        Image.new("RGBA", (4, 4), (255, 255, 255, 255)).save(str(blank))
        out = m._describe(blank, "latex")
        assert out.get("path"), "变异未生效：阈值归零后空白图仍被拦住"
    _mutate(tmp_path, "_BLANK_INK_RATIO = 0.002", "_BLANK_INK_RATIO = 0.0", "thr", check)
