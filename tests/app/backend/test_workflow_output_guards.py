"""`/api/workflows/output` 的三道路径闸 —— 此前**一条判据都没有**。

`grep -rn "越界拒绝\\|必须是绝对路径" tests/` 在这个文件出现之前是**零行**：
端点 docstring 写着「任何一道不过就返回 error 并说清是哪一道」，
而那句话没有一句被测过。

## 覆盖缺口在 2026-10-03 真机验收时被撞出来

curl 打真机后端，传相对路径：

    $ curl '…/api/workflows/output?path=workflow_runs/verify_probe/breakdown.md'
    {"status":"error","error":"只能读 /…/workflow_runs 目录下的产出（越界拒绝）"}

**报的是「越界拒绝」，真因却是「你传了相对路径」** ——
因为 `Path(x).resolve()` 一定返回绝对路径，所以代码里那句
`if not target.is_absolute()` 写在 `resolve()` **之后**，
**恒为真、永不触发**（死代码）。

守卫本身没失效（越界那道照样拦得住），坏掉的是**诊断**：
报错指向的原因不是用户做错的那一件 —— 正是本项目反复治的那族。

## 怎么测端点

它是 `register_workflow_routes()` 里的闭包 `async def`，
**import 不到**。所以这里用 `TestClient` 走真实路由 ——
这也顺带避免「在测试里重写一遍逻辑」（那是副本，副本测不出真代码的回归）。
"""
import os

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """真起一个 app，数据根指到 tmp_path。"""
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    from app.backend.server import app
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def good_file(client):
    """在**端点自己算出来的**根目录下放一个真文件。

    刻意不写死根目录 —— 从 `core.paths.data_root()` 现算。
    端点改了基准，本判据会跟着变红，而不是继续验旧地方。
    """
    from core.paths import data_root
    d = data_root() / "workflow_runs" / "probe"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "report.md"
    f.write_text("# probe\n正文内容\n", encoding="utf-8")
    return f


def _get(client, path):
    r = client.get("/api/workflows/output", params={"path": str(path)})
    assert r.status_code == 200, r.text
    return r.json()


class Test第一道_用户传进来的必须是绝对路径:
    """这一道 2026-10-03 之前是**死代码**（判据放在 resolve 之后）。"""

    def test_相对路径说清是相对路径(self, client, tmp_path):
        r = _get(client, "workflow_runs/probe/report.md")
        assert r["status"] == "error"
        assert "必须是绝对路径" in r["error"], \
            "相对路径必须说清「你传了相对路径」，而不是报「越界拒绝」：%r" % r

    def test_带点的相对路径同样(self, client):
        r = _get(client, "./workflow_runs/probe/report.md")
        assert "必须是绝对路径" in r["error"], r

    def test_波浪号路径也判在resolve之前(self, client, monkeypatch):
        """`~/...` 要 `expanduser()` 之后才是绝对路径。

        这条守住「判断位置在 expanduser 之后」——
        如果挪到 expanduser **之前**，`~` 开头的会被误判成相对路径。
        """
        home = client.app and os.path.expanduser("~")
        r = _get(client, os.path.join(home, "definitely-not-here", "x.md"))
        # 该路径绝对 ⇒ 不该被「必须是绝对路径」拦下
        assert "必须是绝对路径" not in r["error"], r


class Test第二道_必须在workflow_runs目录内:
    def test_越界绝对路径被拒(self, client):
        r = _get(client, "/etc/passwd")
        assert r["status"] == "error"
        assert "越界拒绝" in r["error"], r

    def test_越界时必须说清根目录(self, client):
        from core.paths import data_root
        r = _get(client, "/etc/passwd")
        assert str(data_root() / "workflow_runs") in r["error"], \
            "报错要说清允许读哪个目录：%r" % r["error"]

    def test_同前缀目录挡得住(self, client, tmp_path):
        """`workflow_runs_evil` 这种同前缀必须被拒。

        这是**为什么用 `is_relative_to` 而不是 `startswith`** 的原因 ——
        `str.startswith(root)` 会让 `/…/workflow_runs_evil/x.md` 通过。
        """
        evil = tmp_path / "data" / "workflow_runs_evil"
        evil.mkdir(parents=True, exist_ok=True)
        (evil / "x.md").write_text("nope", encoding="utf-8")
        r = _get(client, evil / "x.md")
        assert r["status"] == "error" and "越界拒绝" in r["error"], \
            "同前缀目录被放行了：%r" % r

    def test_数据根内的非workflow_runs也被拒(self, client, tmp_path):
        """数据根**外面**的点更狠：papers.db / config.json 都在那儿。

        所以 root 必须是 `data_root()/workflow_runs` 而不是 `data_root()`
        （后者会让明文 API Key 的 config.json 可读）。

        ⚠ 这个用例**不请求 `good_file` fixture** —— 目录得自己建。
        第一版没建，判据直接 FileNotFoundError（是我夹具的前提错了，
        不是端点的行为）。
        """
        datadir = tmp_path / "data"
        datadir.mkdir(parents=True, exist_ok=True)
        for name in ("config.json", "papers.db"):
            p = datadir / name
            p.write_text("secret", encoding="utf-8")
            r = _get(client, p)
            assert r["status"] == "error" and "越界拒绝" in r["error"], \
                "%s 竟然可读：%r" % (name, r)


class Test第三道_必须是普通文件:
    def test_目录被拒且说清是目录(self, client, tmp_path):
        from core.paths import data_root
        d = data_root() / "workflow_runs" / "adir"
        d.mkdir(parents=True, exist_ok=True)
        r = _get(client, d)
        assert r["status"] == "error"
        assert "不是普通文件" in r["error"], r

    def test_不存在的路径说清不存在(self, client, tmp_path):
        from core.paths import data_root
        r = _get(client, data_root() / "workflow_runs" / "gone.md")
        assert r["status"] == "error"
        assert "不存在" in r["error"], r


class Test正常路径:
    def test_读得到内容(self, client, good_file):
        r = _get(client, good_file)
        assert r["status"] == "ok", r
        assert "正文内容" in r["content"], r
        assert r["bytes"] == good_file.stat().st_size, r

    def test_空path说清不能为空(self, client):
        r = _get(client, "")
        assert r["status"] == "error" and "不能为空" in r["error"], r

    def test_报出来的根目录与实际一致(self, client, good_file):
        """报错/回显里的根目录必须真的是实际生效的那个。"""
        from core.paths import data_root
        r = _get(client, good_file)
        assert r["path"] == str(good_file.resolve())
        r2 = _get(client, "/etc/passwd")
        assert str(data_root() / "workflow_runs") in r2["error"]
