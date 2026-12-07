r"""「声明的产物 == 实际写出的产物」：三处谎报/静默跳过的回归测试。

三处都属同一类缺陷：**返回值说的是一回事，磁盘上/实际发生的是另一回事，
而引擎 _classify_result 只看返回值 → 判 ok → 前端画绿灯**。

1. skills/research/hf_dataset_loader.py `export_rows`
   旧写法 `if fmt == "jsonl": ... else: json.dumps(rows, ...)` 的 else 吞掉了
   **所有**非 jsonl 的值，返回值却原样回显 fmt。实测 export_format="csv" →
   {"format": "csv", ...} + 引擎 ok，文件里却是 JSON 数组，
   csv.DictReader 读出一堆垃圾行且零报错（2026-10-01 实测）。
2. skills/research/bibtex_manager.py `rewrite_tex`
   旧写法 `if tex_path.exists():` 为假就整段跳过：不写、不报错、无提示。
   「\cite{} 已改写」和「路径写错了」返回的 dict 长得一模一样。
3. skills/research/report_generator.py `run(action="outline")`
   root 指向空目录 / 一个普通文件时，照样交一份结构完整的大纲 + markdown，
   assets_total=0、3 个章节 missing，引擎照样判 ok。

用例原则（沿用 test_bibtex_single_file_failure.py）：
- 打在 **run()/export_rows() 的返回值 + 引擎判定 + 磁盘真实内容** 上，
  不打私有 helper 本身，私有函数被改名或被绕过时用例仍然有效；
- 「接线层」（run() 是否把 export_rows 的失败抬到顶层）单独成类标注，
  它们的抓退能力和直接测 export_rows 的用例不是一个档次；
- 反方向也钉住：合法输入不能因为修了就报错（test_*_仍照常 / 不报错）。
"""
import csv
import json
import sys
import types

import pytest

from skills.research import bibtex_manager as bm
from skills.research import hf_dataset_loader as hf
from skills.research import report_generator as rg
from workflows.engine import _classify_result

# 逗号 / 引号 / 换行 / 中文 —— CSV 转义的四个经典坑
TRICKY_ROWS = [
    {"id": 1, "text": "你好,世界", "note": '他说"引号"'},
    {"id": 2, "text": "line1\nline2", "note": "a,b"},
]


# ────────────────────────── A10-1 export_rows ──────────────────────────


class TestExportFormatIsNotLying:
    """export_format 写什么，磁盘上就得是什么。"""

    def test_csv导出的文件是真csv(self, tmp_path):
        p = tmp_path / "out.csv"

        r = hf.export_rows(TRICKY_ROWS, str(p), "csv")

        assert "error" not in r, r
        with p.open(encoding="utf-8", newline="") as f:
            got = list(csv.DictReader(f))
        assert got == [
            {"id": "1", "text": "你好,世界", "note": '他说"引号"'},
            {"id": "2", "text": "line1\nline2", "note": "a,b"},
        ], "csv.DictReader 读不出原值 → 转义错了"
        assert not p.read_text(encoding="utf-8").lstrip().startswith("["), \
            "文件里装的是 JSON 数组，扩展名却是 .csv"

    def test_csv逗号引号换行都转义了(self, tmp_path):
        p = tmp_path / "out.csv"
        hf.export_rows(TRICKY_ROWS, str(p), "csv")
        raw = p.read_text(encoding="utf-8")

        assert raw.splitlines()[0] == "id,text,note"
        assert '"你好,世界"' in raw, "含逗号的字段没加引号"
        assert '"他说""引号"""' in raw, "含引号的字段没按 RFC 4180 双写转义"
        assert '"line1\nline2"' in raw, "含换行的字段没加引号（会把一行劈成两行）"

    def test_csv不带BOM(self, tmp_path):
        """BOM 会让 csv.DictReader(encoding="utf-8") 的首个列名变成 \\ufeffid。"""
        p = tmp_path / "out.csv"
        hf.export_rows(TRICKY_ROWS, str(p), "csv")

        assert p.read_bytes()[:3] != b"\xef\xbb\xbf"

    @pytest.mark.parametrize("requested,expect", [
        ("jsonl", "jsonl"), ("json", "json"), ("csv", "csv"),
        ("CSV", "csv"), ("  JsonL  ", "jsonl"),   # 大小写 / 空白归一化
    ])
    def test_回显的format就是实际写出的格式(self, tmp_path, requested, expect):
        """返回值里的 format 必须是**实际写出的**格式，不能是调用方原样传进来的串。"""
        p = tmp_path / f"out.{expect}"
        r = hf.export_rows(TRICKY_ROWS, str(p), requested)

        assert r["format"] == expect, \
            "回显的 format 与实际写出的格式不一致：%r" % (r,)
        body = p.read_text(encoding="utf-8").lstrip()
        if expect == "csv":
            assert body.splitlines()[0] == "id,text,note"
        elif expect == "jsonl":
            assert json.loads(body.splitlines()[0])["id"] == 1
        else:
            assert isinstance(json.loads(body), list)

    @pytest.mark.parametrize("bad", ["xlsx", "parquet", "csvv", "", "  ", "yaml"])
    def test_不支持的格式报错且不落盘(self, tmp_path, bad):
        """核心回归：旧写法里 else 分支把这些全吞成 JSON，照样写出文件。"""
        p = tmp_path / f"out.{bad or 'blank'}"

        r = hf.export_rows(TRICKY_ROWS, str(p), bad)

        assert "error" in r, "未知格式被静默当成某种格式写盘了：%r" % (r,)
        assert "csv" in r["error"] and "jsonl" in r["error"], \
            "报错要说清支持哪些：%r" % (r["error"],)
        assert not p.exists(), "格式不被支持却还是写出了文件"
        assert _classify_result(r)[0] == "failed", \
            "一个文件都没写出来却判成了 ok/partial"

    def test_异构行取key并集(self, tmp_path):
        """HF 数据集各 split 的列常常不齐；缺列补空串，不能 KeyError 也不能串行。"""
        p = tmp_path / "out.csv"

        r = hf.export_rows([{"a": 1}, {"b": 2, "a": 3}], str(p), "csv")

        assert "error" not in r, r
        with p.open(encoding="utf-8", newline="") as f:
            got = list(csv.DictReader(f))
        assert list(got[0].keys()) == ["a", "b"]
        assert got[1]["b"] == "2" and got[0]["b"] == ""

    def test_嵌套值序列化成json文本(self, tmp_path):
        """CSV 没有嵌套结构，不转就是信息丢失。"""
        p = tmp_path / "out.csv"

        hf.export_rows([{"tags": ["a", "b"], "meta": {"k": 1}}], str(p), "csv")

        with p.open(encoding="utf-8", newline="") as f:
            row = list(csv.DictReader(f))[0]
        assert json.loads(row["tags"]) == ["a", "b"]
        assert json.loads(row["meta"]) == {"k": 1}

    def test_零行导出不报错也不造假(self, tmp_path):
        p = tmp_path / "out.csv"

        r = hf.export_rows([], str(p), "csv")

        assert "error" not in r and r["rows"] == 0
        assert p.exists() and p.read_text(encoding="utf-8").strip() == ""

    def test_jsonl仍然是每行一条(self, tmp_path):
        """修 csv 不能把 jsonl 弄坏。"""
        p = tmp_path / "out.jsonl"

        r = hf.export_rows(TRICKY_ROWS, str(p), "jsonl")

        lines = p.read_text(encoding="utf-8").strip().splitlines()
        assert r["format"] == "jsonl" and len(lines) == 2
        assert [json.loads(x)["id"] for x in lines] == [1, 2]


class TestExportFailureReachesRun:  # 接线层
    """只测 export_rows 抓不到「run() 把失败藏起来」这一层；这里单独打。"""

    @staticmethod
    def _install_fake_datasets(rows):
        """装一个假的 datasets 模块。load_dataset_rows 用到
        len(ds) / ds[i] / ds.features 三样。返回还原用的 saved 哨兵。"""
        mod = types.ModuleType("datasets")

        class _DS(list):
            features = {"id": "int64", "text": "string"}

        def load_dataset(name, config_name=None, split="train",
                         streaming=False, cache_dir=None):
            return _DS(rows)

        mod.load_dataset = load_dataset
        saved = sys.modules.get("datasets")
        sys.modules["datasets"] = mod
        return saved

    @staticmethod
    def _restore(saved):
        if saved is not None:
            sys.modules["datasets"] = saved
        else:
            sys.modules.pop("datasets", None)

    def test_run成功导出csv时文件是真的(self, tmp_path):
        saved = self._install_fake_datasets(TRICKY_ROWS)
        try:
            p = tmp_path / "out.csv"
            r = hf.run(dataset="fake/ds", export_path=str(p), export_format="csv")
        finally:
            self._restore(saved)

        assert "error" not in r, r
        assert r["exported"]["format"] == "csv"
        with p.open(encoding="utf-8", newline="") as f:
            assert len(list(csv.DictReader(f))) == 2
        assert _classify_result(r)[0] == "ok"

    def test_run把导出失败抬到顶层error(self, tmp_path):
        saved = self._install_fake_datasets(TRICKY_ROWS)
        try:
            p = tmp_path / "out.xlsx"
            r = hf.run(dataset="fake/ds", export_path=str(p), export_format="xlsx")
        finally:
            self._restore(saved)

        assert "error" in r, \
            "导出失败只落在 exported/warnings 里，顶层无信号 → 引擎判 ok"
        assert _classify_result(r)[0] != "ok", \
            "导出没成功却判成了 ok：%r" % (_classify_result(r),)
        assert not p.exists()

    def test_run加载失败仍早退(self, tmp_path):
        """别把加载失败的 error 覆盖掉（本轮的 error 是新增的顶层键）。"""
        saved = sys.modules.pop("datasets", None)
        try:
            r = hf.run(dataset="fake/ds", export_path=str(tmp_path / "o.jsonl"))
        finally:
            if saved is not None:
                sys.modules["datasets"] = saved

        assert "error" in r
        assert "datasets" in r["error"]


# ────────────────────────── A10-2 rewrite_tex ──────────────────────────

VALID_BIB = "@article{smith2020,\n  title = {A Title},\n  year = {2020}\n}\n"


class TestRewriteTexMissingPathIsAFailure:
    def test_tex路径不存在返回error(self, tmp_path):
        bib = tmp_path / "a.bib"
        bib.write_text(VALID_BIB, encoding="utf-8")
        missing = tmp_path / "no_such.tex"

        r = bm.run(input=str(bib), rewrite_tex=str(missing))

        assert "error" in r, \
            "tex 不存在却不报错 —— 返回值和「压根没传 rewrite_tex」一模一样"
        assert str(missing) in r["error"], "报错要点名是哪个文件：%r" % (r.get("error"),)
        assert _classify_result(r)[0] != "ok", "什么都没改写却判成了 ok"
        assert "rewritten_tex" not in r

    def test_与不传rewrite_tex在顶层可区分(self, tmp_path):
        """缺陷本体：这两种情况修复前返回的 dict 形状完全相同。"""
        bib = tmp_path / "a.bib"
        bib.write_text(VALID_BIB, encoding="utf-8")

        skipped = bm.run(input=str(bib), rewrite_tex=str(tmp_path / "ghost.tex"))
        not_asked = bm.run(input=str(bib))

        assert "error" in skipped
        assert "error" not in not_asked, \
            "只是没要求改写，不该报错（别把正常路径也判成失败）"

    def test_传进来一个目录也不静默(self, tmp_path):
        """exists() 对目录为真，旧代码会走到 read_text() 抛 IsADirectoryError
        逃出这个 skill（skills 的约定是永不抛异常）。"""
        bib = tmp_path / "a.bib"
        bib.write_text(VALID_BIB, encoding="utf-8")

        r = bm.run(input=str(bib), rewrite_tex=str(tmp_path))

        assert "error" in r
        assert not (tmp_path / ".rewritten.tex").exists()

    def test_bib本身的结果仍然有效(self, tmp_path):
        """tex 改写失败不该把 .bib 的处理结果一起抹掉。"""
        bib = tmp_path / "a.bib"
        bib.write_text(VALID_BIB, encoding="utf-8")

        r = bm.run(input=str(bib), rewrite_tex=str(tmp_path / "ghost.tex"))

        assert r["total"] == 1 and r["entries"][0]["key"] == "smith2020"
        assert _classify_result(r)[0] == "partial", \
            ".bib 确实处理了、.tex 确实没改写 → partial 才是诚实的判定"

    def test_tex存在时照常改写(self, tmp_path):
        bib = tmp_path / "a.bib"
        bib.write_text(VALID_BIB, encoding="utf-8")
        tex = tmp_path / "main.tex"
        tex.write_text(r"见 \cite{smith2020}", encoding="utf-8")

        r = bm.run(input=str(bib), rewrite_tex=str(tex))

        assert "error" not in r, r
        assert r["rewritten_tex"] == str(tmp_path / "main.rewritten.tex")
        assert (tmp_path / "main.rewritten.tex").exists()
        assert _classify_result(r)[0] == "ok", "合法路径被判成了失败"

    def test_不传rewrite_tex不报错(self, tmp_path):
        bib = tmp_path / "a.bib"
        bib.write_text(VALID_BIB, encoding="utf-8")

        r = bm.run(input=str(bib), dedupe=True)

        assert "error" not in r
        assert _classify_result(r)[0] == "ok"


# ────────────────────────── A10-3 report_generator outline ──────────────────────────


class TestOutlineRootMustBeReal:
    def test_空目录返回error(self, tmp_path):
        empty = tmp_path / "runs_empty"
        empty.mkdir()

        r = rg.run(action="outline", root=str(empty), title="T")

        assert "error" in r, \
            "空目录照样交了一份结构完整的大纲 → 引擎判 ok（2026-10-01 实测）"
        assert "markdown" not in r and "outline_yaml" not in r, \
            "报错时不该还递一份看着能用的 markdown 出去"
        assert _classify_result(r)[0] != "ok"

    def test_传普通文件返回error(self, tmp_path):
        f = tmp_path / "notes.txt"
        f.write_text("我是个文件", encoding="utf-8")

        r = rg.run(action="outline", root=str(f), title="T")

        assert "error" in r
        assert "不是目录" in r["error"], r["error"]
        assert "markdown" not in r
        assert _classify_result(r)[0] == "failed"

    def test_三种错路径在报错里可区分(self, tmp_path):
        """「路径写错了」和「确实没有产物」在返回值里长得一样 —— 分开。"""
        empty = tmp_path / "empty"
        empty.mkdir()
        plain = tmp_path / "a.txt"
        plain.write_text("x", encoding="utf-8")

        missing = rg.run(action="outline", root=str(tmp_path / "ghost"))["error"]
        not_dir = rg.run(action="outline", root=str(plain))["error"]
        empty_dir = rg.run(action="outline", root=str(empty))["error"]

        assert len({missing, not_dir, empty_dir}) == 3, \
            "三种情况返回了同一句报错：%r" % ({missing, not_dir, empty_dir},)
        assert "不存在" in missing
        assert "不是目录" in not_dir
        assert "空" in empty_dir

    def test_有产物时保持现状(self, tmp_path):
        """有文件就是真实状态：缺章节照旧标 missing，不该变成 error。"""
        runs = tmp_path / "runs"
        (runs / "sub").mkdir(parents=True)
        (runs / "config.yaml").write_text("a: 1\n", encoding="utf-8")
        (runs / "sub" / "res.csv").write_text("m,v\n1,2\n", encoding="utf-8")

        r = rg.run(action="outline", root=str(runs), title="T")

        assert "error" not in r, r
        assert r["assets_total"] == 2
        assert r["missing"] == ["figures"], "缺图表是真实状态，如实标注即可"
        assert r["markdown"].startswith("# T")
        assert _classify_result(r)[0] == "ok"

    def test_目录里有文件但都不认识也不算空(self, tmp_path):
        """只有 .txt 也能扫到 notes；不能因为「5 个章节都没数据源」就当错路径。"""
        runs = tmp_path / "runs"
        runs.mkdir()
        (runs / "log.txt").write_text("training log\n", encoding="utf-8")

        r = rg.run(action="outline", root=str(runs))

        assert "error" not in r, r
        assert r["assets_total"] == 1
        assert _classify_result(r)[0] == "ok"

    def test_scan_results对空目录仍返回空分桶(self, tmp_path):
        """底层库函数保持契约（既有用例 skills/tests/test_report_outline.py
        依赖它对空目录返回空分桶）；路径校验只加在 run() 这个入口上。"""
        empty = tmp_path / "empty"
        empty.mkdir()

        inv = rg.scan_results(str(empty))

        assert set(inv) == {"metrics", "tables", "figures", "configs", "notes"}
        assert not any(inv.values())

    def test_路径写错时render分支的老报错不变(self, tmp_path):
        ghost = tmp_path / "ghost.yaml"

        r = rg.run(action="render", outline=str(ghost))

        assert "error" in r and "不存在" in r["error"]
