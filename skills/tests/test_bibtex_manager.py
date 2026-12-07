"""Test bibtex_manager skill — parsing, dedup, merge, key renaming."""
import pytest
from skills.research.bibtex_manager import (
    parse_bib,
    render_entry,
    title_similarity,
    find_duplicates,
    make_key,
    merge_bib,
    rewrite_citations,
    run,
    _extract_doi,
)
from workflows.engine import _classify_result


class TestParseBib:
    def test_basic_entry(self):
        text = '@article{smith2023, author = {Smith, John}, title = {A Test}, year = {2023}}'
        entries = parse_bib(text)
        assert len(entries) == 1
        assert entries[0]["key"] == "smith2023"
        assert entries[0]["type"] == "article"
        assert entries[0]["fields"]["author"] == "Smith, John"
        assert entries[0]["fields"]["title"] == "A Test"

    def test_multiple_entries(self):
        text = """
        @article{smith2023, author = {Smith}, title = {One}, year = {2023}}
        @inproceedings{jones2022, author = {Jones}, title = {Two}, year = {2022}}
        """
        entries = parse_bib(text)
        assert len(entries) == 2
        assert entries[0]["key"] == "smith2023"
        assert entries[1]["key"] == "jones2022"

    def test_nested_braces(self):
        """字段值中的花括号不应干扰解析"""
        text = r'@article{test, title = {A paper about {Deep} Learning}, year = {2023}}'
        entries = parse_bib(text)
        assert entries[0]["fields"]["title"] == "A paper about Deep Learning"

    def test_tex_escapes_in_title(self):
        text = r'@article{test, title = {Attention Is All You Need}, year = {2023}}'
        entries = parse_bib(text)
        assert entries[0]["fields"]["title"] == "Attention Is All You Need"

    def test_missing_fields(self):
        text = '@misc{test}'
        entries = parse_bib(text)
        assert entries[0]["key"] == "test"
        assert entries[0]["type"] == "misc"


class TestTitleSimilarity:
    def test_identical(self):
        assert title_similarity("Attention Is All You Need", "Attention Is All You Need") == 1.0

    def test_case_differences(self):
        assert title_similarity("attention is all you need", "Attention Is All You Need") > 0.9

    def test_different(self):
        assert title_similarity("BERT", "RoBERTa") < 0.8


class TestFindDuplicates:
    def test_doi_match(self):
        entries = [
            {"key": "a", "fields": {"doi": "10.1234/test", "title": "Paper A"}},
            {"key": "b", "fields": {"doi": "10.1234/test", "title": "Paper A (slightly different)"}},
        ]
        dups = find_duplicates(entries)
        assert len(dups) == 1
        assert dups[0]["kept_key"] == "a"
        assert dups[0]["dup_key"] == "b"
        assert dups[0]["reason"] == "doi"

    def test_doi_case_insensitive(self):
        entries = [
            {"key": "a", "fields": {"doi": "10.1234/TEST", "title": "Paper"}},
            {"key": "b", "fields": {"doi": "10.1234/test", "title": "Paper"}},
        ]
        dups = find_duplicates(entries)
        assert len(dups) == 1
        assert dups[0]["reason"] == "doi"

    def test_doi_with_prefix(self):
        entries = [
            {"key": "a", "fields": {"doi": "https://doi.org/10.1234/test", "title": "Paper"}},
            {"key": "b", "fields": {"doi": "10.1234/test", "title": "Paper"}},
        ]
        dups = find_duplicates(entries)
        assert len(dups) == 1
        assert dups[0]["reason"] == "doi"

    def test_title_similarity(self):
        entries = [
            {"key": "a", "fields": {"doi": "", "title": "Attention Is All You Need"}},
            {"key": "b", "fields": {"doi": "", "title": "Attention is all you need"}},
        ]
        dups = find_duplicates(entries)
        assert len(dups) == 1
        assert dups[0]["reason"] == "title"
        assert dups[0]["similarity"] > 0.92

    def test_no_duplicate(self):
        entries = [
            {"key": "a", "fields": {"doi": "", "title": "BERT"}},
            {"key": "b", "fields": {"doi": "", "title": "RoBERTa"}},
        ]
        dups = find_duplicates(entries)
        assert len(dups) == 0


class TestMakeKey:
    def test_basic(self):
        entry = {"fields": {"author": "John Smith", "year": "2023"}}
        taken = set()
        key = make_key(entry, taken)
        assert key == "smith2023"

    def test_lastname_only(self):
        entry = {"fields": {"author": "Smith", "year": "2023"}}
        taken = set()
        assert make_key(entry, taken) == "smith2023"

    def test_conflict_suffix(self):
        entry1 = {"fields": {"author": "Smith, John", "year": "2023"}}
        entry2 = {"fields": {"author": "Smith, Jane", "year": "2023"}}
        taken = set()
        key1 = make_key(entry1, taken)
        taken.add(key1)
        key2 = make_key(entry2, taken)
        assert key1 == "smith2023"
        assert key2 == "smith2023a"

    def test_missing_author(self):
        entry = {"fields": {"year": "2023"}}
        assert make_key(entry, set()) == "anon2023"


class TestMergeBib:
    def test_basic_merge(self, tmp_path):
        a = tmp_path / "a.bib"
        b = tmp_path / "b.bib"
        a.write_text('@article{x, title = {A}, year = {2023}}')
        b.write_text('@article{y, title = {B}, year = {2022}}')
        result = merge_bib([str(a), str(b)])
        assert result["total"] == 2
        assert len(result["renamed"]) == 0

    def test_key_conflict(self, tmp_path):
        a = tmp_path / "a.bib"
        b = tmp_path / "b.bib"
        a.write_text('@article{x, title = {A}, year = {2023}}')
        b.write_text('@article{x, title = {B}, year = {2023}}')
        result = merge_bib([str(a), str(b)])
        assert result["total"] == 2
        assert len(result["renamed"]) == 1
        assert result["renamed"][0]["reason"] == "key_conflict"

    def test_doi_dedup(self, tmp_path):
        a = tmp_path / "a.bib"
        b = tmp_path / "b.bib"
        a.write_text('@article{x, title = {A}, year = {2023}, doi = {10.1234/test}}')
        b.write_text('@article{y, title = {A duplicate}, year = {2023}, doi = {10.1234/test}}')
        result = merge_bib([str(a), str(b)])
        assert result["total"] == 1
        assert result["renamed"][0]["reason"] == "duplicate_doi"


class TestRewriteCitations:
    def test_basic(self):
        tex = r"See \cite{smith2023} and \cite{jones2022}."
        key_map = {"smith2023": "smith2023a", "jones2022": "jones2022b"}
        out = rewrite_citations(tex, key_map)
        assert "smith2023a" in out
        assert "jones2022b" in out

    def test_multiple_cite(self):
        tex = r"\cite{smith2023,jones2022}"
        key_map = {"smith2023": "a", "jones2022": "b"}
        out = rewrite_citations(tex, key_map)
        assert out == r"\cite{a,b}"

    def test_unknown_key_preserved(self):
        tex = r"\cite{unknown2023}"
        key_map = {}
        out = rewrite_citations(tex, key_map)
        assert "unknown2023" in out


# ═══════════════════════════════════════════════════════════════════════════
# 失败可见性（2026-10-01 修复的假绿灯）
#
# 缺陷：merge_bib 里的 `if not p.exists(): continue` 记不下任何东西。
# 所有输入都缺失时返回 {"entries": [], "renamed": [], "key_map": {},
# "total": 0, "files": [...]} 且**没有 error 键** → workflows/engine.py 的
# _classify_result 判 ('ok', '') → 前端画 ✅，用户以为合并成功，
# 实际一个字节都没读到（真机实测：只给一个 1 字节的 out.bib 也照样 ok）。
# ═══════════════════════════════════════════════════════════════════════════


class TestMergeBibMissingInputs:
    """输入文件缺失/读不出来时，返回值必须说真话。"""

    def test_全部缺失时带error并判failed(self, tmp_path):
        a = tmp_path / "a.bib"      # 故意不创建
        b = tmp_path / "b.bib"
        r = merge_bib([str(a), str(b)])

        assert "error" in r, "全部输入缺失却返回无 error 的成功 dict"
        assert str(a) in r["error"] and str(b) in r["error"], \
            "报错要逐个点名路径，不能只写'合并失败'"
        assert "不存在" in r["error"]
        # files 语义 = 真正读到的文件。全读不到时必须为空：
        # 非空路径列表在 _has_substantive_output 里算实质产出，会把 failed 抬成 partial
        assert r["files"] == []
        assert r["total"] == 0 and r["entries"] == []
        assert _classify_result(r)[0] == "failed", \
            "一个字节都没读到却判 ok —— 又是一次假绿灯"

    def test_全部缺失时errors逐条说明(self, tmp_path):
        r = merge_bib([str(tmp_path / "x.bib"), str(tmp_path / "y.bib")])
        assert isinstance(r["errors"], list) and len(r["errors"]) == 2
        assert all("不存在" in e for e in r["errors"])

    def test_路径是目录时算读不出来而不是异常(self, tmp_path):
        """目录存在但读不出内容：归入"读不出来"，并且不能冒出未捕获异常。"""
        d = tmp_path / "notafile"
        d.mkdir()
        r = merge_bib([str(d)])
        assert "error" in r
        assert "读不出来" in r["error"]
        assert _classify_result(r)[0] == "failed"

    def test_部分缺失时给missing列表(self, tmp_path):
        a = tmp_path / "a.bib"
        c = tmp_path / "c.bib"
        a.write_text('@article{x, title = {A}, year = {2023}}')
        c.write_text('@article{z, title = {C}, year = {2021}}')
        missing_path = tmp_path / "gone.bib"

        r = merge_bib([str(a), str(missing_path), str(c)])

        assert r["missing"] == [str(missing_path)], r.get("missing")
        assert "error" not in r, "读到了一部分就不该报 error（error 语义是'这次没干成'）"
        assert _classify_result(r)[0] == "ok"
        # total 只算真正读到的
        assert r["total"] == 2
        assert {e["key"] for e in r["entries"]} == {"x", "z"}
        # files = 真正读到的 2 个，不是调用方给的 3 个
        assert r["files"] == [str(a), str(c)]

    def test_坏bib不把已读到的条目一起带走(self, tmp_path):
        """引号不配对会让 parse_bib 抛 ValueError（body.index 找不到收尾引号）。

        修复前这一抛会冒出 merge_bib → run → 由 _dispatch 兜成 error dict，
        已经读进去的那份 .bib 也白读了。
        """
        good = tmp_path / "good.bib"
        bad = tmp_path / "bad.bib"
        good.write_text('@article{ok, title = {A}, year = {2023}}')
        bad.write_text('@article{broken, title = "unterminated}\n')

        r = merge_bib([str(good), str(bad)])

        assert r["total"] == 1
        assert r["entries"][0]["key"] == "ok"
        assert [u["file"] for u in r["unreadable"]] == [str(bad)]
        assert "ValueError" in r["unreadable"][0]["error"]
        assert "error" not in r          # 部分成功 → 不报 error
        assert r["files"] == [str(good)]

    def test_可读但没有条目的bib不算失败(self, tmp_path):
        """1 字节空文件：文件确实读到了，0 条是合法结果，不是失败。

        files 里能看到"读了 1 个文件"，调用方能自己判断
        '读了 1 个文件却 0 条'。这一条刻意**不**升级成 error：
        空的 .bib 是合法输入（例如上游检索 0 命中时也会写出空文件）。
        """
        p = tmp_path / "empty.bib"
        p.write_bytes(b"\n")
        r = merge_bib([str(p)])
        assert "error" not in r
        assert r["total"] == 0
        assert r["files"] == [str(p)]


class TestRunMergeFailure:
    """run()（工作流真正调用的入口）在全缺失时不能写盘。"""

    def test_run_全缺失时报错(self, tmp_path):
        r = run(inputs=[str(tmp_path / "nope.bib")], merge=True, dedupe=True)
        assert "error" in r
        assert _classify_result(r)[0] == "failed"

    def test_run_全缺失时不写空bib(self, tmp_path):
        """output_file 是个非空字符串，在引擎眼里算'实质产出'：
        一旦写出去，failed 会被抬成 partial，等于又给了一份看着像交付物的 0 字节文件。"""
        out = tmp_path / "merged.bib"
        r = run(inputs=[str(tmp_path / "nope.bib")], merge=True, output=str(out))
        assert "error" in r
        assert not out.exists(), "一个输入都没读到却写出了空 .bib"
        assert "output_file" not in r
        assert _classify_result(r)[0] == "failed"

    def test_run_部分缺失时照常写盘并带missing(self, tmp_path):
        a = tmp_path / "a.bib"
        a.write_text('@article{x, title = {A}, year = {2023}}')
        out = tmp_path / "merged.bib"
        r = run(inputs=[str(a), str(tmp_path / "gone.bib")], merge=True, output=str(out))
        assert "error" not in r
        assert r["missing"] == [str(tmp_path / "gone.bib")]
        assert out.exists() and "x" in out.read_text(encoding="utf-8")
