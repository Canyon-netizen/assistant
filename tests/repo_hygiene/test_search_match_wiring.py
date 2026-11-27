"""结构守卫：`match` 字段从后端一路到界面，中间不许断一环。

## 为什么功能测试在浏览器里够不着

`renderCountHtml` 是纯函数，**理论上**可以在 node 里跑。但本机没有
node / Chrome / playwright（`node --check` 只做语法检查，不执行），
而这条链路的价值恰恰在**渲染出来用户看不看得见**。
所以退一步：把「后端发了 → 前端读了 → 界面画了」这三环各自的
**源码事实**钉住。功能上再由 `tests/app/test_panel_search_relaxed.py`
从 API 侧钉住后端语义。

## 每一环各自能坏成什么样

| 环 | 断了的症状 |
|---|---|
| 后端 `list_papers` 不发 `match` | 前端永远看不到放宽，界面不提示 |
| `applyListData` 不读 `d.match` | 同上，且状态里永远是初始值 |
| `renderCountHtml` 不画 | 后端如实报了、界面不显示 —— 谎报 |
| CSS 没有 `.papers-match-relaxed` | 画出来了但是个没样式的裸文本 |

⚠ 特别防第三行：**「后端报了、界面不说」比「后端没报」更坏** ——
用户会以为那是精确匹配结果。
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LIB_JS = ROOT / "app/frontend/js/papers.js"
LIB_PY = ROOT / "app/backend/library.py"
LIB_CSS = ROOT / "app/frontend/css/papers.css"


def _src(p):
    return p.read_text(encoding="utf-8")


def _strip_js_comments(text):
    """去掉 // 与 /* */ 注释，免得断言被注释里的字样满足。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    out = []
    for line in text.splitlines():
        # 不误伤 URL 里的 '//'：只在引号外的位置截断
        if "//" in line:
            in_s = in_d = False
            cut = None
            for i, ch in enumerate(line):
                if ch == "'" and not in_d:
                    in_s = not in_s
                elif ch == '"' and not in_s:
                    in_d = not in_d
                elif ch == "/" and not in_s and not in_d:
                    if line[i:i + 2] == "//":
                        cut = i
                        break
            if cut is not None:
                line = line[:cut]
        out.append(line)
    return "\n".join(out)


class TestBackendEmitsMatch:
    def test_列表响应带match字段(self):
        py = _src(LIB_PY)
        assert '"match": match_mode' in py, \
            "list_papers 的响应里没有 match —— 前端拿不到就没法提示"

    def test_降级信封也带match(self):
        """降级路径少一个键，前端就会在故障时读到 undefined。

        前端已经把 `undefined` 兜成 null（不会误判成 exact），但**显式给**
        更好：字段集在成功/降级两条路上保持一致，少一个键就是一处
        「只有降级时才有」的分支，日后有人读 `d.match` 时不必再想这件事。
        """
        py = _src(LIB_PY)
        assert py.count("match=None") >= 2, \
            "降级信封里的 match=None 少于 2 处（应有 _Degraded 与兜底两条）"

    def test_匹配档位被真实计算而不是写死(self):
        """防「恒返回 exact」—— 那样字段在但永远不说真话。"""
        py = _src(LIB_PY)
        assert 'mode = "exact"' in py
        assert '"relaxed"' in py
        assert "rows, total, mode = r_rows, r_total" in py, \
            "放宽分支没有真的改写 mode —— 报的还是 exact"


class TestFrontendReadsMatch:
    def test_applyListData读取后端字段(self):
        js = _strip_js_comments(_src(LIB_JS))
        assert re.search(r"_lib\.match\s*=\s*d\.match", js), \
            "applyListData 没有读 d.match"

    def test_缺字段时不当成exact(self):
        """⚠ 这一条最关键：默认成 'exact' 会让真的放宽时也不提示。"""
        js = _strip_js_comments(_src(LIB_JS))
        m = re.search(r"_lib\.match\s*=\s*([^;]+);", js)
        assert m, "找不到 _lib.match 赋值"
        expr = m.group(1)
        assert "== null" in expr or "=== null" in expr, \
            "缺字段时必须落成 null，不能默认 exact：%r" % expr

    def test_状态里初始化了match(self):
        js = _src(LIB_JS)
        assert js.count("match: null") >= 1, "状态里没有初始化 match"


class TestFrontendRendersMatch:
    def test_计数行画出放宽提示(self):
        js = _strip_js_comments(_src(LIB_JS))
        assert "papers-match-relaxed" in js, \
            "renderCountHtml 没有画放宽提示 —— 后端报了、界面不说"
        assert re.search(r"lib\.match\s*===\s*'relaxed'", js), \
            "提示没有以 match==='relaxed' 为条件"
        assert "已放宽" in js, "提示文案缺「已放宽」"

    def test_提示带title说明为什么(self):
        """光一个「≈」用户看不懂为什么。"""
        js = _strip_js_comments(_src(LIB_JS))
        assert "title=" in js
        assert "没有写全你的整句" in js, "title 没有说清「这批是放宽后的」"

    def test_有样式而不是裸文本(self):
        """⚠ 必须按**选择器**匹配，不能用 `in` 子串。

        第一版写的是 `assert ".papers-match-relaxed" in css`，于是把类名
        改成 `.papers-match-relaxed-DISABLED` 照样通过 —— 子串还在。
        变异 M7 实测就是这么逃掉的。
        """
        css = _src(LIB_CSS)
        m = re.search(r"^\.papers-match-relaxed\s*\{", css, flags=re.M)
        assert m, "CSS 里没有 `.papers-match-relaxed {` 选择器 —— 提示画出来没样式"
        block = css[m.end():]
        block = block.split("}", 1)[0]
        assert "cursor: help" in block, "没有 help 光标，title 提示就无从发现"


class TestMatchSurvivesEndToEnd:
    def test_真实调用链读得到档位(self, tmp_path, monkeypatch):
        """从 API 函数一路到「界面会画什么」：中间任何一个变量名对不上都会红。"""
        db = tmp_path / "papers.db"
        monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
        from db.indexer.paper_schema import init_db
        conn = sqlite3.connect(str(db))
        init_db(conn)
        from indexer.search import cjk_segment
        conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) "
                     "VALUES ('p1','论文','{}')")
        cur = conn.execute("INSERT INTO chunks (paper_id,seq,section,text,tokens)"
                           "VALUES ('p1',0,'','本文研究扩散模型的生成质量与可控性',18)")
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                     (cjk_segment("本文研究扩散模型的生成质量与可控性"),
                      cur.lastrowid, "p1"))
        conn.commit()
        from app.backend import library as L
        monkeypatch.setattr(L, "db_path", lambda: db, raising=False)

        got = L.list_papers(q="扩散模型的可控生成有哪些方法")
        d = json.loads(bytes(got.body).decode()) if hasattr(got, "body") else got
        assert d["match"] == "relaxed", d
        assert d["count"] >= 1, d

        # 前端确实会读这个键
        js = _strip_js_comments(_src(LIB_JS))
        assert re.search(r"_lib\.match\s*=\s*d\.match", js)
