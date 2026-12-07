"""`scripts/papers/install_arxiv_pull.py` 的 docstring 里列的命令，用户会**照抄**。

2026-10-10 实测：上一版写的是 `install_arxiv_pull.py --print`，而 `print`
是**位置参数**。照抄 ⇒ argparse 把 `--print` 当未知选项，然后报

    error: the following arguments are required: action

⚠ 那条消息里**没有**「unrecognized」⇒ 照着读只会以为自己漏了位置参数，
于是去猜别的写法 —— 而正确写法就在同一份文档里错着。

## 为什么判据只验「action ∈ choices」，不真跑那些命令

`install` / `uninstall` 有**真实副作用**（写/删 `~/Library/LaunchAgents`），
判据绝不能执行。能安全验的是「这条命令**能不能被解析**」——
而它坏掉的方式恰恰就是 action 名不合法。

⚠ 所以这里刻意**不**去执行子命令：那会把一条纯文档判据变成一个
  会往用户机器上装东西的测试。
"""
import ast
import shlex
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "papers" / "install_arxiv_pull.py"


def _module_docstring() -> str:
    return ast.get_docstring(ast.parse(SCRIPT.read_text(encoding="utf-8"))) or ""


def _legal_actions() -> set:
    """从 AST 拿 add_argument("action", choices=[...]) —— 读声明，不执行。"""
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if not (isinstance(fn, ast.Attribute) and fn.attr == "add_argument"):
            continue
        args = [a.value for a in node.args if isinstance(a, ast.Constant)]
        if "action" in args:
            for kw in node.keywords:
                if kw.arg == "choices":
                    found = [e.value for e in kw.value.elts]
    assert found, "没从 AST 里找到 action 的 choices —— 判据锚点失效"
    return set(found)


def _example_commands() -> list:
    """抽 docstring 里真正是「命令行」的示例行。

    刻意要求**行首就是 `python3 `**：文件标题行（`scripts/…py —— 安装…`）
    和正文里用中文引号包住的片段（如 `「install --extra …」`）都不是命令，
    混进来会让「非法 action」这条断言拿到假输入。
    """
    out = []
    for raw in _module_docstring().splitlines():
        line = raw.strip()
        if not line.startswith("python3 "):
            continue
        # 去掉行尾注释：`#` 后面的都不算命令内容
        cmd = line.split("#", 1)[0].strip()
        if cmd:
            out.append(cmd)
    return out


def test_docstring_里的示例命令都存在():
    """空转保护：示例被清空时这条会先红，避免后面整组判据变恒真。"""
    cmds = _example_commands()
    assert len(cmds) >= 3, "只抽到 %d 条示例，判据快空转了：%r" % (len(cmds), cmds)


@pytest.mark.parametrize("cmd", _example_commands())
def test_docstring_示例的_action是合法子命令(cmd):
    legal = _legal_actions()
    argv = shlex.split(cmd)
    # ⚠⚠ 路径是 `scripts/papers/install_arxiv_pull.py`，**带前缀**。
    #   第一版写的是 `assert "install_arxiv_pull.py" in argv` ——
    #   那是**精确成员判断**，对带前缀的 token 恒假 ⇒ 四条示例全红，
    #   而红的原因与 docstring 毫无关系（判据自己的 bug，2026-10-10 实测）。
    hits = [i for i, tok in enumerate(argv) if tok.endswith("install_arxiv_pull.py")]
    assert hits, "示例里找不到脚本路径：%r -> %r" % (cmd, argv)
    idx = hits[0]
    rest = argv[idx + 1:]
    assert rest, "示例里没有动作：%r" % cmd

    action = rest[0]
    # ⚠ 带横线的一定错：`action` 是位置参数，`--print` 不是合法子命令，
    #   也不是 argparse 能识别的选项 ⇒ argparse 会报「缺 action」。
    assert not action.startswith("-"), (
        "示例 %r 的动作写成了选项 %r —— action 是位置参数，"
        "照抄会报 'the following arguments are required: action'。"
        "正确写法是去掉横线。" % (cmd, action))
    assert action in legal, (
        "示例 %r 用了不存在的子命令 %r，合法的是 %s" % (cmd, action, sorted(legal)))
