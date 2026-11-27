"""tests/repo_hygiene/test_every_test_dir_is_sandboxed.py

守卫：**每个**含测试的目录都必须落在数据沙箱里。

背景（2026-10-02 实测事故）
--------------------------
数据隔离原先只写在 `tests/conftest.py` 里。而 pytest 的 conftest.py
**只对它自己所在目录及子目录生效**，于是另外 7 个测试目录全在沙箱外跑：

    skills/tests  memory/tests  agents/tests  agents/designer/tests
    agents/bridge/tests  workflows/tests  app/tests

代价是实的，不是理论上的：跑 `app/tests` 时 `app.backend.logging` 在
**模块导入期**就往 `data_root()/logs/` 追加一行 —— 测试日志直接写进用户的
`memory_store/logs/`。同一次里，一次变异自测把日志常量改回 `startup.json`，
触发新加的截断逻辑，**把用户那个 2.5MB / 15,976 行的 startup.json
砍到 2,000 行**。

所以隔离必须写在**仓库根**的 conftest.py，靠目录层级对所有子目录生效。

本守卫怎么验
------------
不是读 conftest.py 的文本（那只能证明「写过了」，证不了「pytest 真的加载了」）。
这里对每个目录**起一个真 subprocess 跑 pytest --collect-only**，
让它在收集期把 `ASSISTANT_DATA_DIR` 打出来 —— 那是 pytest 实际生效的值。

为什么只收集一个代表性文件而不是整个目录：整个目录要 8.3 秒，
一个文件 ~0.3 秒，8 个目录加起来 2 秒多。

⚠ 负控：断言的是「值指向沙箱」，不是「变量非空」。
  `os.environ.get(...)` 返回 None 也会让 `in` 判断为 False，
  但反过来「变量存在且指向真库」才是真正要抓的那种漏 ——
  所以下面显式断言它**不等于**真数据根，而不只是「等于沙箱」。
"""
import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# 每个目录挑一个代表性文件（挑的是各目录里较小的那些，只为收集快）
REPRESENTATIVE = {
    "tests": "tests/test_prompt_registry.py",
    "skills/tests": "skills/tests/test_latex_templates.py",
    "memory/tests": "memory/tests/test_memory.py",
    "agents/tests": "agents/tests/test_orchestrator_bridge.py",
    "agents/designer/tests": "agents/designer/tests/test_cot_prompt.py",
    "agents/bridge/tests": "agents/bridge/tests/test_c6_credentials.py",
    "workflows/tests": "workflows/tests/test_retry.py",
    "app/tests": "app/tests/test_startup_time.py",
}

PLUGIN = '''
import ast
import os


def pytest_collection_finish(session):
    print("SANDBOX_PROBE=" + os.environ.get("ASSISTANT_DATA_DIR", "<UNSET>"))
'''


@pytest.fixture(scope="module")
def probe_plugin(tmp_path_factory):
    """把打印环境变量的 pytest 插件写到临时目录。"""
    d = tmp_path_factory.mktemp("sandbox_probe")
    p = d / "sandbox_probe.py"
    p.write_text(PLUGIN, encoding="utf-8")
    return d


@pytest.mark.parametrize("dirname,relfile", sorted(REPRESENTATIVE.items()))
def test_该目录的pytest会拿到沙箱数据根(dirname, relfile, probe_plugin):
    target = ROOT / relfile
    assert target.exists(), f"代表性文件不存在：{relfile}"

    env = dict(os.environ)
    # 清掉可能从外层继承的设置，让这次 subprocess 从零开始
    env.pop("ASSISTANT_DATA_DIR", None)
    env.pop("PAPERS_DB", None)
    env["PYTHONPATH"] = str(probe_plugin)
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    r = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", str(relfile),
         "--collect-only", "-q", "-p", "no:cacheprovider",
         "-p", "sandbox_probe"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=180,
    )
    out = r.stdout + r.stderr
    assert "SANDBOX_PROBE=" in out, (
        f"{dirname} 的收集期探针没输出。\n"
        f"这通常意味着 pytest 根本没加载仓库根的 conftest.py。\n"
        f"stdout 末尾：\n{out[-800:]}"
    )
    got = out.split("SANDBOX_PROBE=")[1].splitlines()[0].strip()

    assert got != "<UNSET>", (
        f"{dirname} 跑 pytest 时 ASSISTANT_DATA_DIR 压根没被设置 —— "
        f"它会回落到 data_root()，也就是用户的真实 memory_store/"
    )
    assert Path(got).name == "pytest-sandbox", (
        f"{dirname} 的数据根是 {got}，不是沙箱 —— 测试会写真实数据"
    )


def test_仓库根必须有conftest():
    """隔离写在根上才对其余 7 个目录生效；这个文件没了整套守卫就失去意义。"""
    assert (ROOT / "conftest.py").exists(), "仓库根的 conftest.py 不见了"


def _setdefault_calls(path: Path):
    """用 ast 数 `os.environ.setdefault(...)` 的**真实调用**，不做全文搜索。

    ⚠ 为什么不用 `src.count("os.environ.setdefault")`：根 conftest 的 docstring
    里**故意**写了这两个变量名（解释 setdefault 的取舍），
    全文计数会把说明文字算进去。本文件第一版就因此红了一次。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "setdefault":
            continue
        target = func.value
        # 形如 os.environ.setdefault  →  target 是 os.environ
        if (isinstance(target, ast.Attribute)
                and target.attr == "environ"
                and isinstance(target.value, ast.Name)
                and target.value.id == "os"):
            found.append(ast.literal_eval(node.args[0]))
    return found


def test_tests目录的conftest不再自带隔离():
    """钉住「隔离已上移」这个动作本身。

    为什么要有这条：`tests/conftest.py` 里再写一遍 setdefault 不会立刻出事
    （setdefault 幂等），但会造成「看起来两处都在管，改一处忘了另一处」。
    单一来源比重复更安全。
    """
    assert _setdefault_calls(ROOT / "tests" / "conftest.py") == [], (
        "tests/conftest.py 又写了一遍环境变量隔离 —— "
        "隔离的唯一来源应该是仓库根的 conftest.py"
    )


def test_根conftest恰好设置这两个变量():
    root_calls = _setdefault_calls(ROOT / "conftest.py")
    assert sorted(root_calls) == ["ASSISTANT_DATA_DIR", "PAPERS_DB"], (
        f"根 conftest.py 的 setdefault 目标变了：{root_calls}"
    )
