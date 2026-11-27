"""Skills smoke tests (L0 冒烟测试)。

跑法：python3 -m skills.tests.test_smoke

每个 test 都 try-except 隔离，单个失败不阻塞其他 test。

⚠ 2026-10-04：这个文件原来把「跑不了」和「跑过了」在报告里混成同一种，
本轮逐条拆开（判据 `skills/tests/test_smoke_honesty.py`）：

  ① `test_arxiv_search` 真调 arXiv API，而根 conftest 装了 socket 层断网闸门
     ⇒ 它在 pytest 下**任何机器上都不可能通过**。原先报成 failed，
     还被基线记成「沙箱禁外网 DNS」—— 真因是本仓自己的闸门。
     现在按闸门显式 skip，理由里点名闸门 + 给出真跑的命令。
  ② `test_pdf_parser_local` 找的是**仓外**硬编码绝对路径下的 PDF；
     找不到时 `return`，pytest 记 **PASSED** ⇒ 它验的东西一样都没验。
     实测本机那个目录存在、里面没有 PDF，所以它长期在什么都没验的情况下报绿。
     现在拆成「必定真解析的自造 PDF」+「有真实论文缓存才跑的补充用例」。
  ③ 两条 `except Exception: print("跳过")` 把**真失败**渲染成「跳过」并计为通过。
     现在环境缺依赖才 skip，其余一律让红。
  ④ `main()` 的 `skipped` 是死变量，汇总只数 passed ⇒ 脚本报告里
     「跳过」与「失败」不可分。现在三项分开数、分开打印。
  ⑤ `test_latex_compile_hello` 会在**仓库根**留下 hello.pdf（见那条的说明）。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skills.registry import SkillRegistry


SKILLS_DIR = Path(__file__).resolve().parents[1]

# 根 conftest 的两个环境变量名。刻意**不** import conftest 来问它：
# 本文件也能用 `python3 -m skills.tests.test_smoke` 跑，那条路不加载 conftest、
# 是它能真联网的原因；import conftest 反而会把闸门装上，把那条路堵死 ——
# 一个「问闸门」的动作把闸门关上了。
# 两个名字与 conftest.py 的一致性由 test_smoke_honesty.py 钉住。
ALLOW_NETWORK_ENV = "ASSISTANT_TEST_NETWORK"
GATE_MARKER_ENV = "ASSISTANT_TEST_NETWORK_BLOCKED"

GATE_SKIP_REASON = (
    "这条要真联网，而根 conftest 的 socket 断网闸门正开着（%s=1）—— "
    "它在 pytest 下永远跑不了，报成 failed 就是被算成回归，归因还会被带偏。"
    "要真跑：%s=1 .venv/bin/python -m pytest skills/tests/test_smoke.py，"
    "或 python3 -m skills.tests.test_smoke（那条路不加载 conftest）。"
    % (GATE_MARKER_ENV, ALLOW_NETWORK_ENV)
)


def _network_gate_blocks_external() -> bool:
    """闸门现在拦不拦外网？只认 conftest 显式留的标记，不靠猜。"""
    if os.environ.get(ALLOW_NETWORK_ENV) == "1":
        return False
    return os.environ.get(GATE_MARKER_ENV) == "1"


def _make_pdf(path: Path) -> Path:
    """造一个带文本层的最小 PDF。

    用 PyMuPDF（pdf_parser 自己的依赖）现造，而不是往仓库里塞一个二进制夹具：
    夹具会被 git 跟踪、进产物指纹，每次改版都多一份要维护的二进制，
    而这里几行就能生成一个真能被解析的 PDF。
    """
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Retrieval Baselines that Actually Matter")
    page.insert_text((72, 130), "Dense retrieval is widely adopted today.")
    page.insert_text((72, 160), "BM25 with a fixed number of candidates.")
    doc.save(str(path))
    doc.close()
    return path


def test_registry_loads():
    """所有 skill 都能从 YAML 加载。"""
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    skills = reg.list()
    assert len(skills) >= 4, f"应至少 4 个 skill，实际 {len(skills)}"
    names = {s.name for s in skills}
    expected = {"arxiv_search", "pdf_parser", "python_sandbox", "latex_compile"}
    assert names >= expected, f"缺少 skill: {expected - names}"
    print(f"  ✓ 加载 {len(skills)} 个 skill: {sorted(names)}")


@pytest.mark.skipif(_network_gate_blocks_external(), reason=GATE_SKIP_REASON)
def test_arxiv_search():
    """arxiv_search 真实调 API，能拿到 paper。**要外网**，见模块 docstring ①。"""
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    result = reg.call("arxiv_search", query="transformer attention", max_results=2)
    assert isinstance(result, list), f"应返回 list，实际 {type(result)}"
    assert len(result) >= 1, "应至少返回 1 篇"
    assert "arxiv_id" in result[0], f"缺 arxiv_id: {result[0].keys()}"
    print(f"  ✓ arxiv_search 拿到 {len(result)} 篇，第一篇: {result[0]['title'][:60]}...")


def test_python_sandbox():
    """python_sandbox 能跑 'print(1+1)'。"""
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    result = reg.call("python_sandbox", code="print('hello'); print(2+2)", timeout=10)
    assert result["success"], f"应成功: {result}"
    assert "hello" in result["stdout"], f"stdout 应含 hello: {result}"
    assert "4" in result["stdout"], f"stdout 应含 4: {result}"
    print(f"  ✓ python_sandbox 跑通: stdout={result['stdout'].strip()!r}")


def test_python_sandbox_error():
    """python_sandbox 能捕获错误（不会崩进程）。"""
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    result = reg.call("python_sandbox", code="raise ValueError('test')", timeout=10)
    assert not result["success"], f"应失败: {result}"
    assert "ValueError" in result["stderr"], f"stderr 应含 ValueError: {result}"
    print(f"  ✓ python_sandbox 错误捕获: stderr 含 'ValueError'")


def test_pdf_parser_parses_a_real_pdf(tmp_path):
    """pdf_parser 能真的解析一个 PDF —— **必定真跑**，见模块 docstring ②。

    原来这条叫 `test_pdf_parser_local`：在**仓外**硬编码绝对路径下找 PDF，
    找不到就 `return`，而 pytest 把「正常返回」记成 PASSED。
    现在自己造一个带文本层的 PDF，验的是能力本身。
    """
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    pdf = _make_pdf(tmp_path / "smoke.pdf")
    result = reg.call(
        "pdf_parser",
        source="file_path",
        source_value=str(pdf),
        pages="1",
        extract=["text"],
    )
    assert "error" not in result, f"不该报错: {result.get('error')}"
    assert result["char_count"] > 40, f"抽出的正文太短，等于没抽: {result['char_count']}"
    assert "BM25" in result["text"], "抽出来的不是造进去的那段正文"
    print(f"  ✓ pdf_parser 解析成功: {result['pages_total']} 页, {result['char_count']} 字符")


def test_pdf_parser_parses_a_real_paper_if_cached():
    """真实论文 PDF（来自本机论文缓存）能不能解析 —— **有才跑**。

    找不到就诚实 skip 并说清去哪儿找了。原实现这里是 `return`
    （静默记成通过），见模块 docstring ②。
    """
    cache = Path(os.environ.get(
        "SMOKE_PAPER_CACHE", "/Users/zhourui/code/daily-paper-reader/docs/papers"))
    pdf = next(iter(sorted(cache.rglob("*.pdf"))), None) if cache.is_dir() else None
    if pdf is None:
        pytest.skip(
            "本机没有论文 PDF 缓存（找的是 %s，可用 SMOKE_PAPER_CACHE 指向别的目录）。"
            "解析能力本身由 test_pdf_parser_parses_a_real_pdf 覆盖，"
            "这条只是多一个真实样本。" % cache
        )
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    result = reg.call(
        "pdf_parser", source="file_path", source_value=str(pdf),
        pages="1-2", extract=["text"],
    )
    assert "error" not in result, f"不该报错: {result.get('error')}"
    assert result["char_count"] > 0, f"抽出 0 字符: {result}"
    print(f"  ✓ pdf_parser 解析真实论文: {pdf.name} → {result['char_count']} 字符")


def test_latex_compile_hello(tmp_path, monkeypatch):
    """latex_compile 能编译 hello.tex。缺引擎才 skip，编译失败必须红。

    ⚠ 原来把异常 `print("跳过")` 掉了 —— 编译失败也报「跳过」并计为通过，
    见模块 docstring ③。

    ⚠ 原来还会在**仓库根**留下一个 hello.pdf：`latex_compile` 按 **cwd**
    写产物，不按源文件所在目录（实测：源在 TemporaryDirectory 里，
    产物落在仓库根）。那是产品行为，本笔只把测试的 cwd 挪进 tmp_path，
    不改产品 —— 要改得先定「产物该放哪儿」。
    """
    if not any(shutil.which(e) for e in ("tectonic", "pdflatex", "xelatex", "latexmk")):
        pytest.skip("本机没装任何 LaTeX 引擎（tectonic/pdflatex/xelatex/latexmk）")

    monkeypatch.chdir(tmp_path)
    tex = tmp_path / "hello.tex"
    tex.write_text(
        r"""\documentclass{article}
\begin{document}
Hello, \LaTeX{}!
\end{document}
""",
        encoding="utf-8",
    )
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    result = reg.call("latex_compile", source=str(tex), engine="auto", timeout=60)
    assert result.get("success"), (
        "编译失败必须红，不能渲染成「跳过」: %s" % (result.get("stderr_tail") or result)
    )
    assert Path(result["pdf_path"]).exists(), f"说成功了但没有 PDF: {result['pdf_path']}"
    print(f"  ✓ latex_compile 成功: PDF 在 {result['pdf_path']}")


def test_describe_for_llm():
    """describe_for_llm 能生成非空描述。"""
    reg = SkillRegistry.from_dir(SKILLS_DIR)
    desc = reg.describe_for_llm()
    assert "arxiv_search" in desc and "python_sandbox" in desc
    assert "## " in desc  # 每个 skill 一个 ##
    print(f"  ✓ describe_for_llm 生成 {len(desc)} 字符")


# ── 脚本模式（python3 -m skills.tests.test_smoke）─────────────────────
#
# 脚本那条路没有 pytest 夹具，也没有 conftest（所以能真联网）。
# 下面两个替身让同一批 test 在两种跑法下都成立 —— 刻意**不**维护两份实现。


class _Chdir:
    """monkeypatch.chdir 的最小替身。"""

    def __init__(self, restore_to: str):
        self._restore_to = restore_to

    def chdir(self, path):
        os.chdir(str(path))

    def restore(self):
        os.chdir(self._restore_to)


def _call_in_script_mode(fn, tmpdir: Path, chdir: _Chdir):
    """按 test 的名字给替身。返回 None 表示这个 test 不需要夹具。"""
    if fn.__name__ == "test_pdf_parser_parses_a_real_pdf":
        return fn(tmp_path=tmpdir)
    if fn.__name__ == "test_latex_compile_hello":
        return fn(tmp_path=tmpdir, monkeypatch=chdir)
    return fn()


def main():
    print("=" * 60)
    print("Skills L0 smoke tests")
    print("=" * 60)
    tests = [
        test_registry_loads,
        test_arxiv_search,
        test_python_sandbox,
        test_python_sandbox_error,
        test_pdf_parser_parses_a_real_pdf,
        test_pdf_parser_parses_a_real_paper_if_cached,
        test_latex_compile_hello,
        test_describe_for_llm,
    ]
    passed = skipped = failed = 0
    with tempfile.TemporaryDirectory() as td:
        chdir = _Chdir(os.getcwd())
        for t in tests:
            name = t.__name__.replace("test_", "")
            print(f"\n[{name}]")
            # ⚠ 三类必须分开数。原来的 `skipped = 0` 是死变量、汇总只数 passed，
            # 于是脚本报告里「跳过」与「失败」不可分 —— 见模块 docstring ④。
            # Skipped 继承自 BaseException 而**不是** Exception，
            # 所以 `except Exception` 抓不到它，必须单独接。
            try:
                _call_in_script_mode(t, Path(td), chdir)
                passed += 1
            except pytest.skip.Exception as e:
                skipped += 1
                print(f"  ⊘ SKIP: {e}")
            except Exception as e:
                failed += 1
                print(f"  ✗ FAIL: {e}")
                import traceback
                traceback.print_exc()
            finally:
                chdir.restore()
    print("\n" + "=" * 60)
    print(f"{passed} passed / {skipped} skipped / {failed} failed（共 {len(tests)} 条）")
    if skipped:
        print(f"注意：{skipped} 条**没跑**。skipped 不是 passed，别当成验过了。")
    print("=" * 60)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
