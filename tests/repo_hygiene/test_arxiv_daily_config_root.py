"""arxiv_daily 订阅配置必须落在 data_root 下（2026-10-06）。

## 为什么要有这条判据

原实现硬编码 `Path.home()/".research-assistant"/"arxiv_daily.json"`，
是**全部运行时状态里唯一不受 data_root 管的**（papers.db / config.json /
daily_papers.json 都在 data_root）。后果不是"风格不一致"这么轻：

1. 打包版升级不丢数据这件事对它是假的 —— frozen 下 data_root 指向
   `~/Library/Application Support/`，而配置在 home 下的另一个地方；
2. 多实例 / 测试隔离（`ASSISTANT_DATA_DIR`）对它无效；
3. 在受限运行环境里写 home 会 PermissionError，而 `daily_papers.scan_once`
   把异常吞进 `daily_papers.json` **不抛** ⇒ 每天失败一次、界面上毫无提示。

第 3 条是本条判据真正要守的东西：**它必须能发现"写到别人管不了的地方"**。

## 判据设计（每条都自带"什么样的坏数据能让它变红"）

| 判据 | 坏数据形态 → 应变红 |
|---|---|
| T1 默认路径在 data_root 内 | 改回 `Path.home()/...` → 变红 |
| T2 在 ASSISTANT_DATA_DIR 下可解析且跟随该值 | 绑成 import 期常量 → 变红（env 在 import 后才设） |
| T3 新位置没有时旧位置有配置 ⇒ 读旧的 | 删掉 legacy 回退 → 变红（升级即"订阅清空"） |
| T4 落盘文件真的落在 data_root 里 | 只改解析不落盘 → 变红 |
| T5 数据面：能 add/list 且文件在 data_root | 路径对但写不进去 → 变红 |

T2 单独存在是因为「看起来跟着 data_root」和「真的跟着 data_root」不是一回事：
把路径在 import 期算成模块常量同样满足 T1，但会让 env 覆盖失效。
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture()
def ad(tmp_path, monkeypatch):
    """每次重新导入，确保模块级状态不跨用例泄漏。"""
    monkeypatch.delenv("ARXIV_DAILY_CONFIG", raising=False)
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    import skills.research.arxiv_daily as m
    return importlib.reload(m)


def _default_path(ad) -> Path:
    from core.paths import data_root
    return ad._config_path()


# ── T1：默认路径必须在 data_root 内 ────────────────────────────────
def test_T1_default_path_inside_data_root(ad):
    p = _default_path(ad)
    from core.paths import data_root
    assert p.parent == data_root(), f"订阅配置落在 {p}，不在 data_root 内"


def test_T1b_not_under_home_dot_research_assistant(ad, tmp_path, monkeypatch):
    """反向锁定：不允许写回旧的 home 硬编码位置。"""
    monkeypatch.setattr(ad, "LEGACY_CONFIG", tmp_path / "nonexistent.json")
    p = ad._config_path()
    assert ".research-assistant" not in str(p), f"又落回 home 硬编码：{p}"


# ── T2：路径必须真的跟随 ASSISTANT_DATA_DIR（不是 import 期常量）──
def test_T2_follows_env_set_after_import(ad, tmp_path):
    """import 之后才设 env —— 模块常量绑死会拿到旧路径而变红。"""
    other = tmp_path / "second-instance"
    os.environ["ASSISTANT_DATA_DIR"] = str(other)
    try:
        p = ad._config_path()
        assert p.parent == other, f"env 改了但路径没跟随：{p}（说明绑成了 import 期常量）"
    finally:
        os.environ["ASSISTANT_DATA_DIR"] = str(tmp_path / "data")


def test_T2b_two_instances_get_different_paths(ad, tmp_path):
    """多实例隔离：两个 ASSISTANT_DATA_DIR 不能共用同一个配置文件。"""
    p1 = ad._config_path()
    os.environ["ASSISTANT_DATA_DIR"] = str(tmp_path / "other")
    try:
        p2 = ad._config_path()
    finally:
        os.environ["ASSISTANT_DATA_DIR"] = str(tmp_path / "data")
    assert p1 != p2, "两个实例拿到同一个订阅配置路径 ⇒ 多实例会互相污染"


# ── T3：一次性迁移 —— 旧位置的配置要能进新位置 ─────────────────
def test_T3_migrates_legacy_config_into_data_root(ad, tmp_path, monkeypatch):
    """旧位置有配置、新位置没有 ⇒ 内容必须进到 data_root，且订阅不丢。"""
    from core.paths import data_root
    legacy = tmp_path / "home" / ".research-assistant" / "arxiv_daily.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({
        "version": 1,
        "subscriptions": {"real": {"name": "real", "keywords": "steering",
                                   "categories": [], "max_results": 20}},
        "seen": {"real": ["2026-10-01 arxiv:2501.00001"]},
    }), encoding="utf-8")
    monkeypatch.setattr(ad, "LEGACY_CONFIG", legacy)

    r = ad.run(action="list")
    assert "error" not in r, r
    assert r.get("count") == 1, f"升级把订阅弄丢了：{r}"

    migrated = data_root() / "arxiv_daily.json"
    assert migrated.is_file(), "旧配置没被迁进 data_root ⇒ 每次读都得回 home 找一遍"
    data = json.loads(migrated.read_text(encoding="utf-8"))
    assert "real" in data["subscriptions"], f"迁移内容不对：{data}"
    assert "arxiv:2501.00001" in str(data["seen"]), "seen 去重历史迁移时丢了 ⇒ 会重复推同一批论文"


def test_T3b_legacy_file_is_not_deleted(ad, tmp_path, monkeypatch):
    """迁移不得删用户 home 里的旧文件（静默改用户 home 目录是不该有的）。"""
    legacy = tmp_path / "home" / ".research-assistant" / "arxiv_daily.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({
        "version": 1,
        "subscriptions": {"real": {"name": "real", "keywords": "x", "categories": [],
                                   "max_results": 20}}, "seen": {}}), encoding="utf-8")
    monkeypatch.setattr(ad, "LEGACY_CONFIG", legacy)
    ad.run(action="list")
    assert legacy.is_file(), "迁移把用户 home 里的旧配置删了"


def test_T3c_no_fallback_when_new_exists(ad, tmp_path, monkeypatch):
    """新位置已有配置时不得被旧配置覆盖（否则新写的订阅会被旧文件盖掉）。"""
    from core.paths import data_root
    data_root().mkdir(parents=True, exist_ok=True)
    (data_root() / "arxiv_daily.json").write_text(json.dumps({
        "version": 1, "subscriptions": {}, "seen": {}}), encoding="utf-8")
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps({
        "version": 1,
        "subscriptions": {"old": {"name": "old", "keywords": "x", "categories": [],
                                  "max_results": 20}}, "seen": {}}), encoding="utf-8")
    monkeypatch.setattr(ad, "LEGACY_CONFIG", legacy)
    r = ad.run(action="list")
    assert r.get("count") == 0, f"新位置已有配置却被旧文件覆盖了：{r}"


def test_T3d_migration_survives_unwritable_data_root(ad, tmp_path, monkeypatch):
    """迁移写失败必须降级继续（不因搬不动就丢订阅）—— 原 PermissionError 的教训。"""
    legacy = tmp_path / "home" / ".research-assistant" / "arxiv_daily.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({
        "version": 1,
        "subscriptions": {"real": {"name": "real", "keywords": "steering",
                                   "categories": [], "max_results": 20}},
        "seen": {}}), encoding="utf-8")
    monkeypatch.setattr(ad, "LEGACY_CONFIG", legacy)
    monkeypatch.setattr(ad, "_save",
                        lambda p, d: (_ for _ in ()).throw(OSError("disk full")))
    r = ad.run(action="list")
    assert "error" not in r, r
    assert r.get("count") == 1, f"迁移写失败就把用户订阅丢了：{r}"


def test_T3e_migration_never_overwrites_existing_config(ad, tmp_path, monkeypatch):
    """⚠ 回归判据：目标已有配置时，迁移**绝不能**覆盖它。

    我自己写错过这一版（2026-10-06）：`_migrate_legacy_once` 漏了
    `path.exists()` 检查，于是每次 `run()` 都把旧内容覆盖一遍 data_root ——
    症状是「add 报成功、list 看不见那一条」，而两步都被判成 ok。
    与本文件 docstring 记的 2026-10-01 事故同族：拿旧数据覆盖权威。
    """
    from core.paths import data_root
    legacy = tmp_path / "home" / ".research-assistant" / "arxiv_daily.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({
        "version": 1,
        "subscriptions": {"stale": {"name": "stale", "keywords": "old",
                                    "categories": [], "max_results": 20}},
        "seen": {}}), encoding="utf-8")
    monkeypatch.setattr(ad, "LEGACY_CONFIG", legacy)

    # 首次调用会做一次性迁移：旧订阅**应该**被带过来（不丢用户数据）
    ad.run(action="add", name="fresh", keywords="new")
    r0 = ad.run(action="list")
    assert {"fresh", "stale"} <= {s.get("name") for s in r0.get("subscriptions") or []}, \
        f"首次迁移没把旧订阅带过来：{r0}"

    # 关键：删掉 stale 后再触发调用，它**不许复活**。
    # 漏掉 `path.exists()` 检查的那一版，就是每次 run() 拿旧内容覆盖一遍
    # ⇒ stale 复活、fresh 被抹掉，而 add/list 两步都被判成 ok。
    ad.run(action="remove", name="stale")
    r = ad.run(action="list")
    names = {s.get("name") for s in (r.get("subscriptions") or [])}
    assert "stale" not in names, f"已删除的订阅被旧配置复活了（发生了覆盖）：{r}"
    assert "fresh" in names, f"add 写的内容被旧配置覆盖没了：{r}"

    data = json.loads((data_root() / "arxiv_daily.json").read_text(encoding="utf-8"))
    assert set(data["subscriptions"]) == {"fresh"}, \
        f"落盘文件被旧配置接管：{data['subscriptions']}"


def test_T3f_load_is_pure(ad, tmp_path, monkeypatch):
    """`_load(path)` 只读那一个文件 —— 不在别处翻。

    迁移一旦放回 _load，所有传路径的调用方都会被「path 不存在时读到别的
    文件」打中（实测打中 2 处、共 7 条红）。这条钉住「纯粹性」。
    """
    legacy = tmp_path / "home" / ".research-assistant" / "arxiv_daily.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({
        "version": 1,
        "subscriptions": {"ghost": {"name": "ghost", "keywords": "x",
                                    "categories": [], "max_results": 20}},
        "seen": {}}), encoding="utf-8")
    monkeypatch.setattr(ad, "LEGACY_CONFIG", legacy)
    got = ad._load(tmp_path / "definitely_absent.json")
    assert got == {"version": 1, "subscriptions": {}, "seen": {}}, \
        f"_load 越过调用方给的路径去别处读了：{got}"


# ── T4/T5：真落盘 —— 路径对不等于写得进去 ────────────────────────
def test_T4_add_actually_writes_into_data_root(ad):
    from core.paths import data_root
    r = ad.run(action="add", name="probe", keywords="retrieval")
    assert "error" not in r, r
    written = data_root() / "arxiv_daily.json"
    assert written.is_file(), f"add 报告成功但 {written} 不存在"
    data = json.loads(written.read_text(encoding="utf-8"))
    assert "probe" in data["subscriptions"], f"文件写出来了但内容不对：{data}"


def test_T5_roundtrip_list_and_remove(ad):
    ad.run(action="add", name="rt", keywords="agent", max_results=7)
    r = ad.run(action="list")
    names = {s.get("name") for s in (r.get("subscriptions") or [])}
    assert "rt" in names, f"add 之后 list 看不到：{r}"

    r2 = ad.run(action="remove", name="rt")
    assert not r2.get("error"), r2
    r3 = ad.run(action="list")
    assert "rt" not in {s.get("name") for s in (r3.get("subscriptions") or [])}, r3


def test_T5b_bak_file_lands_beside_config(ad):
    """_save 的 .bak 备份必须与配置同目录（曾因跨目录而 PermissionError）。"""
    from core.paths import data_root
    ad.run(action="add", name="b1", keywords="a")
    ad.run(action="add", name="b2", keywords="b")
    assert (data_root() / "arxiv_daily.json.bak").is_file(), "第二次写入没留 .bak"


# ── T6/T7/T8：digest 输出路径（2026-10-07 补）────────────────────
#
# 上面 T1–T5 全部只管**订阅配置**。而「配置在 data_root」不等于
# 「产物在 data_root」—— 2026-10-07 实测：`run_digest` 的默认输出仍是
# 相对路径 `digests/{date}-{name}.md`，于是
#
#   ① **依赖 cwd**。手工跑时人在项目根，看着对；launchd 定时任务的 cwd
#      由 plist 决定，于是同一份配置在定时任务里写到别处 —— 而
#      run_digest 照样报 `digest 已生成` 且回写 seen，**两边都不报错**。
#      这与「arXiv 限流被当成今天没新论文」是同一族：失败渲染成成功。
#   ② 产物落在**源码目录**里。项目根的 `digests/` 既没被 .gitignore
#      也没被 git 跟踪，每天新增一个 .md，迟早被一次 `git add` 带进仓库。
#
# ⇒ T6 守「在 data_root 内」、T7 守「与 cwd 无关」（launchd 的直接判据）、
#   T8 守「真落盘」（路径改对了但没写，等于没修）。

def _fake_runner(papers):
    """注入的 `arxiv_search.run`。

    ⚠ 契约是 **裸 List[Dict]**（`skills/arxiv_search.run` 的返回类型），
    不是 `(papers, err)` 二元组 —— `_normalize_runner_result` 会把 tuple
    判成「无法识别的类型」并当抓取失败处理。我第一版写成 tuple，5 条
    判据一起红，差点读成「修复失效」，其实是我自己的 fake 写错了形状。
    """
    def _run(**kw):
        return list(papers)
    return _run


_ONE = [{"arxiv_id": "2501.00001", "title": "T", "abstract": "A",
         "authors": ["x"], "published": "2026-10-01", "url": "u",
         "categories": ["cs.LG"]}]


def _digest_once(ad, papers=None):
    """跑一次 digest，返回 run_digest 的结果 dict（失败时断言）。"""
    ad.run(action="add", name="d", keywords="x")
    r = ad.run_digest("d", today="2026-10-07",
                      arxiv_runner=_fake_runner(papers or _ONE))
    assert "error" not in r, r
    return r


def test_T6_digest_default_output_inside_data_root(ad):
    from core.paths import data_root
    r = _digest_once(ad)
    out = Path(r["out"])
    assert out.is_absolute(), f"digest 输出是相对路径，依赖 cwd：{out}"
    assert out.parent.parent == data_root(), \
        f"digest 落在 {out}，不在 data_root({data_root()}) 内"


def test_T7_digest_output_independent_of_cwd(ad, tmp_path, monkeypatch):
    """⚠ launchd 的直接判据：换个 cwd 必须得到**同一个**绝对路径。

    相对路径版本在这里变红——因为 `Path("digests/x.md")` 恒定不等于
    data_root 下的绝对路径，而这正是「手工跑得到、定时跑拿不到」的成因。
    """
    from core.paths import data_root
    first = Path(_digest_once(ad)["out"])

    elsewhere = tmp_path / "not-project-root"
    elsewhere.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(elsewhere)
    second = Path(_digest_once(ad)["out"])

    assert first == second, \
        f"换 cwd 后 digest 落到别处：{first} → {second}（定时任务会丢产物）"
    assert second.parent == data_root() / "digests"


def test_T8_digest_file_actually_written(ad):
    r = _digest_once(ad)
    out = Path(r["out"])
    assert out.is_file(), f"run 报告 {out} 已生成，但文件不存在"
    assert "2026-10-07" in out.name, f"日期占位符没展开：{out.name}"


def test_T9_digest_never_lands_in_source_dir(ad):
    """反向锁定：不许写回源码目录的 digests/（那是 git 污染源）。"""
    src_digests = Path(__file__).resolve().parents[2] / "digests"
    r = _digest_once(ad)
    assert src_digests not in Path(r["out"]).parents, \
        f"digest 又落进源码目录 {src_digests}"


def test_T9b_explicit_out_still_wins(ad, tmp_path):
    """显式 --out 仍优先（本条改动不得把这个能力打死）。"""
    ad.run(action="add", name="d", keywords="x")
    target = tmp_path / "custom" / "{date}-{name}.md"
    r = ad.run_digest("d", out=str(target), today="2026-10-07",
                      arxiv_runner=_fake_runner(_ONE))
    assert "error" not in r, r
    assert Path(r["out"]) == tmp_path / "custom" / "2026-10-07-d.md"
    assert Path(r["out"]).is_file()
