"""守卫：**已知红登记表**不许烂掉。

## 这张表是什么

第二十六轮把 CI 真正接通之后，第一件撞上的事就是「CI 一跑就红」——
既有 **31 条红**（其中 8 条是**判据自己写错**，第二十七轮已修），
再接回 `tests/` 根目录那 13 个文件后暴露的 **10 条** ⇒ **33 条**。

它们不是新缺陷，是**旧账**。⇒ 所以有了一张表：`tests/known_red.json`。
钩子在根 `conftest.py::pytest_collection_modifyitems`。

## 这条测试钉的是什么

⚠⚠ **不是**「表里的红都还是红的」—— 那个由 `xfail(strict=True)` 在**运行时**管：
   表里那条**变绿** ⇒ XPASS(strict) ⇒ **判红** ⇒ 「债还了，把行删掉」。

这里钉的是**表本身**的完整性：

| 判据 | 钉的是 |
|---|---|
| D1 | 登记表存在、合法 JSON、schema 对 |
| D2 | 每条都有**说得清的理由** + 债号 + 类别 + 前提 |
| D3 | 表**不许被删空**（防「清空表 ⇒ 全绿」） |
| D4 | 每条 nodeid 的**文件**真实存在 |
| D5 | 每条 nodeid **真的能被 pytest 收集到**（防改名后登记悄悄失效） |
| D6 | 同一个 nodeid 不许在文件里出现**两次**（JSON 重复键会被后者静默覆盖） |
| D7 | **牙齿自证**：登记一条「其实已经绿了」的用例 ⇒ 必须 XPASS(strict) ⇒ **退出码非 0** |
| D8 | **反向自证**：一条**不在表里**的红 ⇒ 必须照红 ⇒ **退出码非 0** |

⚖⚠ **D7/D8 为什么必须自证**：「xfail(strict=True) 会把绿判红」这件事，
   是**这张表唯一的牙齿**。没验过它 ⇒ 表就只是「把红藏起来」的清单。
   ⚖ 判别式：**每条判据都要有一条对应的变异**，漏证的那条可能只是个摆设。

## 跑法

    .venv/bin/python -m pytest tests/repo_hygiene/test_known_red_registry.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "tests" / "known_red.json"

VALID_KINDS = {"product-defect", "needs-decision", "env-dependent"}
VALID_REQUIRES = {None, "real_library", "dist_artifact"}

#: 理由至少这么长 —— 「坏了」「有问题」这种不算理由
MIN_REASON_LEN = 15


# ── 装置 ────────────────────────────────────────────────────────────

def _load() -> dict:
    assert REGISTRY.exists(), (
        "已知红登记表不存在：%s\n"
        "⇒ 全仓的既有红就**没有名字**了 ⇒ CI 一跑就红 ⇒ 这一层没法用。" % REGISTRY
    )
    raw = REGISTRY.read_text(encoding="utf8")
    try:
        data = json.loads(raw)
    except ValueError as e:
        pytest.fail("已知红登记表不是合法 JSON：%s\n%s" % (REGISTRY, e))
    assert isinstance(data, dict), "登记表顶层必须是对象"
    return data


def _entries(data: dict) -> dict:
    entries = data.get("entries")
    assert isinstance(entries, dict), "登记表缺 entries（必须是对象）"
    return entries


def _nodeid_file(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


# ── D1 ──────────────────────────────────────────────────────────────

def test_登记表存在且是合法_JSON():
    data = _load()
    assert data.get("schema") == 1, (
        "schema 版本不对：%r（现在只认 1）" % (data.get("schema"),))


# ── D2 ──────────────────────────────────────────────────────────────

def test_每条都写清了理由_债号_类别_前提():
    data = _load()
    entries = _entries(data)
    bad = []
    for nodeid, ent in entries.items():
        if not isinstance(ent, dict):
            bad.append("%s：条目不是对象" % nodeid)
            continue
        reason = ent.get("reason") or ""
        if len(reason) < MIN_REASON_LEN:
            bad.append("%s：理由太短（%d 字）⇒ %r" % (nodeid, len(reason), reason))
        if not ent.get("debt"):
            bad.append("%s：没写债号（账本哪一条）" % nodeid)
        if ent.get("kind") not in VALID_KINDS:
            bad.append("%s：kind 不认识：%r（合法值：%s）"
                       % (nodeid, ent.get("kind"), sorted(k for k in VALID_KINDS)))
        if "requires" not in ent:
            bad.append("%s：没写 requires（哪怕是 null 也要写出来）" % nodeid)
        elif ent.get("requires") not in VALID_REQUIRES:
            bad.append("%s：requires 不认识：%r（合法值：%s）"
                       % (nodeid, ent.get("requires"),
                          sorted(str(x) for x in VALID_REQUIRES)))
    assert not bad, "这些条目没写清楚：\n" + "\n".join("  · " + b for b in bad)


# ── D3 ──────────────────────────────────────────────────────────────

def test_表不许被删空():
    entries = _entries(_load())
    assert len(entries) >= 1, (
        "已知红登记表被删空了 ⇒ 「既有红」又变成**没有名字的红** ⇒ "
        "CI 第一次真跑就会红，而没人知道哪些红是旧账、哪些红是新坏的。")


# ── D4 ──────────────────────────────────────────────────────────────

def test_每条登记的文件都真实存在():
    entries = _entries(_load())
    missing = sorted({_nodeid_file(n) for n in entries
                      if not (ROOT / _nodeid_file(n)).exists()})
    assert not missing, "登记表里这些文件已经不存在了：" + "、".join(missing)


# ── D5 ──────────────────────────────────────────────────────────────

def test_每条登记的用例都真的能被收集到():
    """防「判据改名了，登记还留着旧名字」⇒ 那条登记会**悄悄失效**。

    ⚠ 为什么这条不能靠眼睛：登记失效的后果是**那条红回到「没人认领」的状态** ——
    它会照常红（不致命），但表里明明写着「这条是旧账」⇒ 而实际上没人再豁免它
    ⇒ ⇒ CI 又被旧账挡死 ⇒ 而没人知道该改哪。
    """
    entries = _entries(_load())
    by_file: dict[str, set[str]] = {}
    for nodeid in entries:
        by_file.setdefault(_nodeid_file(nodeid), set()).add(nodeid)

    missing = []
    for rel, wanted in sorted(by_file.items()):
        r = subprocess.run(
            [sys.executable, "-B", "-m", "pytest", rel, "--collect-only", "-q",
             "-p", "no:cacheprovider"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=300,
        )
        got = {ln.strip() for ln in r.stdout.splitlines() if "::" in ln}
        for nodeid in sorted(wanted):
            if nodeid not in got:
                missing.append(nodeid)
    assert not missing, (
        "这些登记的用例**已经收集不到**了（判据改名 / 参数 id 变了 / 用例删了）"
        "⇒ 那条登记会悄悄失效 ⇒ 请更新或删掉登记表里对应的行：\n"
        + "\n".join("  · " + m for m in missing))


# ── D6 ──────────────────────────────────────────────────────────────

def test_同一个_nodeid_不许在文件里出现两次():
    """JSON 里重复键**后者静默覆盖前者** ⇒ 前一条登记就没了，而没人发现。"""
    raw = REGISTRY.read_text(encoding="utf8")
    data = json.loads(raw)
    # json.loads 已经把重复键合并了 ⇒ 从原文里数一遍
    import re
    keys = re.findall(r'^\s{4}"((?:[^"\\]|\\.)*)"\s*:\s*\{', raw, flags=re.M)
    dup = sorted({k for k in keys if keys.count(k) > 1})
    assert not dup, "登记表里这些 nodeid 写了不止一次：%s" % "、".join(dup)
    assert len(keys) == len(data.get("entries", {})), (
        "登记表里的条目数（%d）与原文里数到的 key 数（%d）对不上 ⇒ 有重复键被覆盖"
        % (len(data.get("entries", {})), len(keys)))


# ── D7 / D8：牙齿自证 ───────────────────────────────────────────────

def _run_probe(name: str, body: str, registry: dict | None):
    """在 `.runtime/` 下造一个临时用例文件（+ 可选临时登记表），跑一次 pytest。

    ⚠ 探针文件必须放在**仓库里面**（`.runtime/`）——
      因为要验的是**根 conftest.py 里的那个钩子**，
      而 conftest 只对它自己所在目录及子目录生效。
      ⚖ `.runtime/` 是本仓既定的临时产物目录（已 gitignore），不会污染回归
      （pytest 默认的 `norecursedirs` 含 `.*` ⇒ 目录递归不会碰它）。

    ⇒ 返回 `(CompletedProcess, nodeid)`：
      **nodeid 按 pytest 的算法算**（相对 rootdir）——
      ⚠ 手写一个 nodeid 是**靠不住的**：差一个路径前缀，钩子就匹配不上，
        而「匹配不上」的表现是「测试照绿」⇒ ⇒ 看起来像「牙齿没接上」，
        其实只是 nodeid 写错了 ⇒ ⇒ 必须让代码自己算。
    """
    probe_dir = ROOT / ".runtime" / "knownred_probe"
    probe_dir.mkdir(parents=True, exist_ok=True)
    test_file = probe_dir / (name + ".py")
    test_file.write_text(body, encoding="utf8")
    nodeid = test_file.relative_to(ROOT).as_posix() + "::test_" + name

    env = dict(os.environ)
    if registry is not None:
        reg_path = probe_dir / (name + "_registry.json")
        reg_path.write_text(json.dumps(registry, ensure_ascii=False), encoding="utf8")
        env["ASSISTANT_KNOWN_RED_FILE"] = str(reg_path)
    else:
        env.pop("ASSISTANT_KNOWN_RED_FILE", None)

    r = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", str(test_file), "-q",
         "-p", "no:cacheprovider", "--tb=no"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=300, env=env,
    )
    return r, nodeid


def test_牙齿自证_登记的债还了必须判红():
    """登记一条**其实已经绿了**的用例 ⇒ 必须 XPASS(strict) ⇒ **退出码非 0**。

    ⚠⚠ 这是整张表**唯一的牙齿**：没验过它，这张表就只是「把红藏起来」的清单。
    ⚖ 探针是**临时生成**的，不碰仓里任何判据文件。
    """
    name = "它其实是绿的"
    probe = "def test_%s():\n    assert True\n" % name
    # 先跑一遍拿 nodeid（按 pytest 的算法算 ⇒ 不会写错前缀）
    _, nodeid = _run_probe(name, probe, None)
    registry = {
        "schema": 1,
        "entries": {
            nodeid: {
                "reason": "自证用：这条其实已经绿了",
                "debt": "自证",
                "kind": "product-defect",
                "requires": None,
                "since": "2026-10-23",
            }
        },
    }
    r, nodeid2 = _run_probe(name, probe, registry)
    assert nodeid2 == nodeid, "nodeid 不稳定 ⇒ 自证不可靠"
    assert r.returncode != 0, (
        "⚠⚠ **登记的债还了，却没有判红** —— 这张表的牙齿是空的！\n"
        "（期望：XPASS(strict) ⇒ 退出码非 0）\n"
        "实际退出码：%d\n%s" % (r.returncode, r.stdout[-2000:]))
    assert "XPASS" in r.stdout, (
        "退出码虽然非 0，但输出里没有 XPASS ⇒ 判红的原因不是「strict xfail 的 XPASS」"
        "⇒ 牙齿可能没接上：\n%s" % r.stdout[-2000:])


def test_反向自证_不在表里的红照红():
    """一条**不在表里**的红 ⇒ 必须照红 ⇒ **退出码非 0**。

    ⚖ 这条防的是「表把红全吞了」：如果钩子写得太宽（比如按文件前缀匹配），
    表外的红也会被放过 ⇒ ⇒ CI 变绿，但绿得**没有意义**。
    """
    name = "它是红的"
    probe = "def test_%s():\n    assert False, '自证：这条不在表里，必须照红'\n" % name
    r, _nodeid = _run_probe(name, probe, None)
    assert r.returncode != 0, (
        "⚠⚠ 表外的红居然放过了 ⇒ 钩子匹配得太宽 ⇒ CI 会绿得没有意义。\n"
        "实际退出码：%d\n%s" % (r.returncode, r.stdout[-2000:]))
    assert "failed" in r.stdout.lower(), (
        "退出码非 0 但输出里没有 failed ⇒ 判红的原因不对：\n%s" % r.stdout[-2000:])
