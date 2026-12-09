"""Tests for code_metrics skill.

**为什么不再拿 `target="."`：**

2026-10-02 实测，这些用例原本单文件跑满 40 秒仍未结束。原因是 `target="."`
就是仓库根，而 `code_metrics.run` 会 `rglob` 整个仓库。实测本仓目标扩展名
文件共 69,064 个，其中 **54,166 个（78%）在 `.cache/` 下** —— 那是本仓自己的
暂存目录（gitignore，含 5 份变异树副本），而默认 exclude 列表里没有它。

除了慢，耗时还**随本机杂物变化**：别人的仓库没有 `.cache`，同一个用例就是 0.2 秒。

所以这里改成在 tmp_path 上造一棵**已知内容的小树**，把「算得对不对」钉死：
原来只断言 `"success" in result`（连有没有算到文件都没验），
现在断言具体的文件数、排除是否生效、递归是否生效。
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest

from skills.code import code_metrics


def _write(path: Path, text: str = "x = 1\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def 树(tmp_path):
    """一棵已知内容的小树：顶层 2 个 .py + 1 个 .js，sub/ 下再藏 1 个 .py。

    用它替掉 `target="."`，让耗时和断言都不再依赖仓库里有什么。
    """
    _write(tmp_path / "a.py")
    _write(tmp_path / "b.py")
    _write(tmp_path / "c.js", "function f() { return 1; }\n")
    _write(tmp_path / "sub" / "d.py")
    return tmp_path


class TestCodeMetrics:
    def test_code_metrics_nonexistent_target(self):
        """Test with non-existent target."""
        result = code_metrics.run(target="/tmp/does_not_exist_12345")
        assert result["success"] is False
        assert "error" in result

    def test_code_metrics_dir(self, 树):
        """目录目标：recursive 默认 True，所以顶层 3 个 + sub 下 1 个 = 4。"""
        result = code_metrics.run(target=str(树))
        assert result["success"] is True
        assert result["summary"]["file_count"] == 4
        assert result["summary"]["total_lines"] >= 4

    def test_code_metrics_with_extensions(self, 树):
        """只收 .py → 3 个（a/b/d），c.js 被过滤掉。"""
        result = code_metrics.run(target=str(树), extensions=[".py"])
        assert result["success"] is True
        assert result["summary"]["file_count"] == 3
        assert all(f["path"].endswith(".py") for f in result["files"])

    def test_code_metrics_exclude(self, 树):
        """exclude 掉 sub/ → 只剩顶层 3 个。"""
        result = code_metrics.run(target=str(树), exclude=["sub"])
        assert result["success"] is True
        assert result["summary"]["file_count"] == 3
        assert not any("/sub/" in f["path"] for f in result["files"])

    def test_code_metrics_non_recursive(self, 树):
        """recursive=False → 只有顶层 3 个，sub/d.py 收不到。"""
        result = code_metrics.run(target=str(树), recursive=False)
        assert result["success"] is True
        assert result["summary"]["file_count"] == 3
        assert not any(f["path"].endswith("d.py") for f in result["files"])


class TestDefaultExcludes:
    """默认 exclude 列表的守卫。

    **为什么不测「列表里有没有 .cache」而是测跑出来的文件数：**
    列表是 `run()` 内部的局部变量，测不到；而「哪些文件没被统计」是这个技能
    唯一对外可见的行为。行为测不出来时，改名单子的人不会知道自己拆了哪根柱。

    **这条必须双向能红：**
    - 过滤器整个失效（不过滤）→ file_count 变 7，红
    - 过滤器过头（误伤源码）→ file_count < 3，红
    只钉「== 3」的话，上面两种都能抓到；只钉「.cache 里的不在结果里」的话，
    过滤过头那种情况会漏。

    **为什么值得测：** 2026-10-02 给默认列表补 `.cache` 之后，本仓
    `run(target=".")` 从 40 秒起变成 0.2 秒，但**没有任何用例钉住这个列表**——
    把它删掉，全套测试照样绿，症状只是「又慢了 40 秒」这种没人会去查的回归。
    """

    @pytest.fixture
    def 带杂物(self, tmp_path):
        """3 个真源码 + 4 个缓存/构建目录里的同名扩展名文件。"""
        _write(tmp_path / "a.py")
        _write(tmp_path / "b.py")
        _write(tmp_path / "c.py")
        _write(tmp_path / ".cache" / "probe" / "x.py")
        _write(tmp_path / ".cache" / "probe" / "deep" / "y.py")
        _write(tmp_path / "node_modules" / "pkg" / "z.js")
        _write(tmp_path / "dist" / "w.py")
        return tmp_path

    def test_默认排除掉缓存和构建目录(self, 带杂物):
        result = code_metrics.run(target=str(带杂物))
        assert result["success"] is True
        assert result["summary"]["file_count"] == 3, (
            f"应只剩 3 个真源码，实际 {result['summary']['file_count']} 个；"
            f"文件列表 {[f['path'] for f in result['files']]}"
        )
        留存 = [Path(f["path"]).name for f in result["files"]]
        assert sorted(留存) == ["a.py", "b.py", "c.py"]

    def test_负控_显式传入的exclude会覆盖默认列表(self, 带杂物):
        """证明上一条确实是**默认列表**在滤，而不是别的机制顺手把文件吃了。

        显式给 `exclude=[]`（空列表，不是 None）→ 不走 `if exclude is None` 分支 →
        7 个文件全部收进来。

        关键是**同时**断言 `exclude=None` 和 `exclude=[]` 结果不同。这两条断言是一对：
        只钉 `exclude=[]` 的话，过滤器整个被关掉时它照样绿（两条路径都放行 7 个），
        「默认」分支死没死就没人知道了 —— 变异实测确认过这个洞。
        """
        覆盖后 = code_metrics.run(target=str(带杂物), exclude=[])
        assert 覆盖后["summary"]["file_count"] == 7, (
            "显式 exclude=[] 时不该有任何过滤；实际 "
            f"{覆盖后['summary']['file_count']} 个"
        )

        走默认 = code_metrics.run(target=str(带杂物))
        assert 走默认["summary"]["file_count"] == 3, (
            "走默认列表时应剩 3 个，实际 "
            f"{走默认['summary']['file_count']} 个 —— "
            "和上一条一样就说明 `if exclude is None` 分支没起作用，"
            "「默认排除」已经不是生产行为"
        )

    def test_analyze_python_file(self):
        """Test Python file analysis."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write("""# Comment
def hello():
    pass
""")
            temp_path = f.name

        try:
            result = code_metrics.run(target=temp_path)
            assert result["success"] is True
            assert len(result["files"]) > 0
        finally:
            Path(temp_path).unlink()

    def test_analyze_js_file(self):
        """Test JS file analysis."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".js", delete=False) as f:
            f.write("""// Comment
function hello() {
    return 1;
}
""")
            temp_path = f.name

        try:
            result = code_metrics.run(target=temp_path)
            assert result["success"] is True
        finally:
            Path(temp_path).unlink()

    def test_register(self):
        """Test register function."""
        registration = code_metrics.register()
        assert registration["name"] == "code_metrics"
        assert registration["version"] == "1.0.0"
