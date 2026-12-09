"""Test bibtex_manager 单文件分支的失败可见性（2026-10-01 修复的假绿灯）。

缺陷：merge 分支早就有 `if result.get("error"): return result`（注释明写
"别再写一个空 .bib 出去"），**单文件分支没有对应检查** ——
parse_bib 用正则扫，扫不到就静默返回 []，一路走到写 output_file。
实测：29 字节的 `this is not bibtex at all {{{` 当输入，
返回 {"total": 0, "kept": 0, "entries": [], "output_file": .../o5.bib}，
1 字节的 .bib 被当成交付物写出去，_classify_result 判 ('ok', '')。

真空文件（0 字节）和垃圾文件返回的 dict **只差 input 路径**，
total/kept/entries 全是 0 —— 两种完全不同的输入在引擎眼里毫无区别。

注意：这条不套用 merge 的"读到了文件就不算失败"口径。单文件分支
拿到的是**一个明确的输入文件**，"有内容却一条都解析不出来"是解析失败，
不是"这个 .bib 本来就是空的"。0 字节 / 纯空白 / 纯注释仍然不算失败。

下面每条用例都打在 run() 的返回值和引擎判定上，不打 _has_real_content
本身 —— 私有函数改名或被绕过，用例仍然抓得住回退。
"""
from skills.research.bibtex_manager import run
from workflows.engine import _classify_result

JUNK = "this is not bibtex at all {{{"
VALID_BIB = "@article{smith2020,\n  title = {A Title},\n  year = {2020}\n}\n"


class TestJunkInputIsAFailure:
    def test_非BibTeX内容返回error并判failed(self, tmp_path):
        p = tmp_path / "junky.bib"
        p.write_text(JUNK, encoding="utf-8")

        r = run(input=str(p))

        assert "error" in r, \
            "非 BibTeX 内容解析出 0 条却不报错 —— 引擎会判 ok"
        assert str(p) in r["error"], "报错要点名是哪个文件：%r" % (r.get("error"),)
        assert _classify_result(r)[0] == "failed", \
            "什么也没产出却判成了 ok —— 假绿灯"

    def test_非BibTeX内容不写空bib(self, tmp_path):
        """output_file 是非空字符串，在引擎眼里算'实质产出'：
        写出去 failed 就会被抬成 partial，等于又交了一份看着像交付物的空文件。"""
        p = tmp_path / "junky.bib"
        p.write_text(JUNK, encoding="utf-8")
        out = tmp_path / "out.bib"

        r = run(input=str(p), output=str(out))

        assert not out.exists(), "一条都没解析出来却写出了空 .bib"
        assert "output_file" not in r

    def test_失败时连tex也不改写(self, tmp_path):
        p = tmp_path / "junky.bib"
        p.write_text(JUNK, encoding="utf-8")
        tex = tmp_path / "main.tex"
        tex.write_text(r"引用 \cite{x}", encoding="utf-8")

        run(input=str(p), rewrite_tex=str(tex))

        assert not tex.with_suffix(".rewritten.tex").exists(), \
            "解析失败却照样改写出了 .rewritten.tex"

    def test_dedupe分支同样早退(self, tmp_path):
        p = tmp_path / "junky.bib"
        p.write_text(JUNK, encoding="utf-8")
        out = tmp_path / "out.bib"

        r = run(input=str(p), dedupe=True, output=str(out))

        assert "error" in r
        assert not out.exists()
        assert _classify_result(r)[0] == "failed"

    def test_报错里能看到文件开头内容(self, tmp_path):
        """排查要靠真实内容，不能只写一句'解析失败'。"""
        p = tmp_path / "junky.bib"
        p.write_text(JUNK, encoding="utf-8")

        r = run(input=str(p))

        assert "not bibtex" in r["error"], r["error"]

    def test_真空与垃圾在顶层可区分(self, tmp_path):
        junk = tmp_path / "junky.bib"
        junk.write_text(JUNK, encoding="utf-8")
        empty = tmp_path / "empty.bib"
        empty.write_bytes(b"")

        r_junk = run(input=str(junk))
        r_empty = run(input=str(empty))

        assert "error" in r_junk
        assert "error" not in r_empty, \
            "0 字节的 .bib 是合法输入（上游 0 命中也会写空文件），不该报错"
        assert _classify_result(r_junk)[0] == "failed"
        assert _classify_result(r_empty)[0] == "ok"


class TestEmptyInputIsNotAFailure:
    """反方向也要钉住：合法的空 .bib 不能因为修了就报错。"""

    def test_零字节不报错(self, tmp_path):
        p = tmp_path / "empty.bib"
        p.write_bytes(b"")
        out = tmp_path / "out.bib"

        r = run(input=str(p), output=str(out))

        assert "error" not in r
        assert r["total"] == 0 and r["entries"] == []
        assert _classify_result(r)[0] == "ok"

    def test_纯空白不报错(self, tmp_path):
        p = tmp_path / "blank.bib"
        p.write_text("   \n\n\t\n", encoding="utf-8")

        r = run(input=str(p))

        assert "error" not in r
        assert _classify_result(r)[0] == "ok"

    def test_纯注释不报错(self, tmp_path):
        """工具生成的 .bib 常带注释头，0 条是合法的空文献库。"""
        p = tmp_path / "commented.bib"
        p.write_text("% created by bibtex-manager\n% nothing here\n", encoding="utf-8")

        r = run(input=str(p))

        assert "error" not in r
        assert _classify_result(r)[0] == "ok"


class TestValidInputUnaffected:
    def test_合法bib照常解析并写盘(self, tmp_path):
        p = tmp_path / "ok.bib"
        p.write_text(VALID_BIB, encoding="utf-8")
        out = tmp_path / "out.bib"

        r = run(input=str(p), output=str(out))

        assert "error" not in r
        assert r["total"] == 1
        assert r["entries"][0]["key"] == "smith2020"
        assert out.exists() and "smith2020" in out.read_text(encoding="utf-8")
        assert _classify_result(r)[0] == "ok"

    def test_文件不存在仍是老报错(self, tmp_path):
        r = run(input=str(tmp_path / "nope.bib"))

        assert "error" in r and "不存在" in r["error"]
        assert _classify_result(r)[0] == "failed"
