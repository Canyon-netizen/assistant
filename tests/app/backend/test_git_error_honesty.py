# -*- coding: utf-8 -*-
"""`git clone` 失败不得把原始 stderr 直接给用户。

## 缺陷（2026-10-03，子 agent 报）
`skills/research/code_reproduce.py::clone_repo` 原来：

    return {"error": proc.stderr.strip()[-500:], ...}

一路到界面：`workflows/engine.py:1733` `sr.error = str(e)` →
`workflow-client.js:208` 渲染成

    ⏭ [SKIPPED] prepare — Cloning into '/Users/<用户名>/repro/xxx'…

⇒ ① 英文原文 ② 泄漏本地绝对路径 ③ 不说下一步该做什么。

## 实测得到的 git 原文（**真跑 clone，不是凭印象**）

| 场景 | stderr（关键行） |
|---|---|
| 不存在的仓库 | `remote: Repository not found.` |
| **无权限的私有库** | `remote: Repository not found.`  ← **逐字相同** |
| 地址不是 URL | `fatal: repository 'not-a-url' does not exist` |
| 凭据被拒 | `remote: Invalid username or token…` / `fatal: Authentication failed` |
| DNS 不通 | `fatal: unable to access …: Could not resolve host` |

⇒ 两条设计原则写在实现的 docstring 里：
  **「Repository not found」不能翻译成「地址写错了」** ——
  私有库与不存在的仓库返回同一句话是 GitHub 的**安全设计**；
  说成「地址错了」会把用户引向一个不成立的结论。
  **`Cloning into '<本地目录>'` 那一行必须丢掉** ——
  它不含新信息（目标路径我们本来就知道），只泄漏文件系统布局。

## 已验清不是漏洞的一处
实测 `https://<token>:x@github.com/…` 时 **git 自己把凭据从输出里抹掉了**。
所以「凭据被回显」不成立，本文件不把它列为缺陷（也不假装它是）。
但判据仍要求**不把 `repo_url` 原样回显** —— 不该依赖下游库的这条性质。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 实测的 git 原文
REPO_NOT_FOUND = (
    "Cloning into '/Users/someone/repro/run1'...\n"
    "remote: Repository not found.\n"
    "fatal: repository 'https://github.com/owner/name.git/' not found"
)
AUTH_FAILED = (
    "Cloning into 'x'...\n"
    "remote: Invalid username or token. Password authentication is not "
    "supported for Git operations.\n"
    "fatal: Authentication failed for 'https://github.com/owner/name.git/'"
)
BAD_HOST = ("fatal: unable to access 'https://github.com/o/n.git/': "
            "Could not resolve host: github.com")
NO_URL = "fatal: repository 'not-a-url' does not exist"
UNKNOWN = ("Cloning into '/Users/someone/secret/place'...\n"
           "fatal: a failure nobody has seen before")


def _f():
    from skills.research.code_reproduce import _friendly_git_error
    return _friendly_git_error


# ── ① 不得把本地路径交给界面 ──────────────────────────────────

def test_任何情形都不得泄漏本地路径():
    f = _f()
    for raw in (REPO_NOT_FOUND, AUTH_FAILED, BAD_HOST, UNKNOWN):
        out = f(raw, "https://github.com/owner/name")
        assert "/Users/" not in out, \
            "把本地绝对路径交给了界面：" + out
        assert "Cloning into" not in out, \
            "保留了没有信息价值的那一行：" + out


# ── ② 「不存在 / 没权限」不许被说成其中一种 ────────────────────

def test_仓库找不到时必须保留不确定性():
    """GitHub 对两者返回**逐字相同**的话（实测）。

    说成「地址写错了」= 把用户引向一个不成立的结论；
    说成「没权限」= 同样武断。必须说「两者之一」并给分辨办法。
    """
    f = _f()
    out = f(REPO_NOT_FOUND, "https://github.com/owner/name")
    assert "Repository not found" not in out, "仍是英文原文：" + out
    # 必须**同时**留下两种可能
    assert ("写错" in out) and ("不存在" in out or "权限" in out), \
        "只说了其中一种可能：" + out
    # 且要给出**能自己分辨**的下一步
    assert "浏览器" in out, "没说怎么分辨：" + out


def test_凭据被拒是可以确定地说的那一种():
    """这一类是**明确**的（Invalid username or token），不该也模糊。"""
    f = _f()
    out = f(AUTH_FAILED, "https://github.com/owner/name")
    assert "token" in out.lower(), out
    assert "浏览器" not in out, \
        "凭据明确被拒却让人去浏览器确认 —— 那是错的建议：" + out


# ── ③ 不得点名错的对象 ────────────────────────────────────────

def test_地址根本不是URL时不能说成GitHub的问题():
    """`fatal: repository 'not-a-url' does not exist` 里的
    "does not exist" 与 GitHub 那条的关键词**重叠** ⇒ 排错顺序
    就会说出「GitHub 返回…」，而对方根本不是 GitHub。
    **报错指向的对象错了，比不说更糟。**
    """
    f = _f()
    out = f(NO_URL, "not-a-url")
    assert "GitHub" not in out, "点名了错的对象：" + out
    assert "网址" in out or "URL" in out, out


def test_合法URL时不得把地址原样回显_已知与未知两条分支都要():
    """用户可能把 token 拼在地址里。实测 git 自己会抹掉凭据，
    但**不该依赖下游库这条性质** —— 判据按「我们自己不回显」立。

    ⚠⚠ 第一版**只喂了已知分支**的样本（REPO_NOT_FOUND），
    而变异是改在**未知分支**上 ⇒ rc=0。
    **rc=0 的第一解释是变异无效** —— 这次确实是：判据漏了那条分支。
    ⇒ 「不回显」这条规则必须在**每一条分支**上成立。
    """
    f = _f()
    url = "https://ghp_SECRET123:x-oauth-basic@github.com/o/n.git"
    for name, raw in (("已知分支", REPO_NOT_FOUND),
                      ("未知分支", UNKNOWN),
                      ("凭据分支", AUTH_FAILED),
                      ("网络分支", BAD_HOST)):
        out = f(raw, url)
        assert "ghp_SECRET123" not in out, \
            "%s 回显了凭据：%s" % (name, out)
        assert "x-oauth-basic" not in out, \
            "%s 回显了凭据：%s" % (name, out)


# ── ④ 网络与未知 ─────────────────────────────────────────────

def test_网络不通要说清是网络():
    f = _f()
    out = f(BAD_HOST, "https://github.com/o/n.git")
    assert "连不上" in out or "网络" in out, out
    assert "/Users/" not in out, out


def test_认不出来的保留原文_但仍剥掉本地路径():
    f = _f()
    out = f(UNKNOWN, "https://github.com/o/n.git")
    assert "nobody has seen before" in out, \
        "未知情形应当保留原文（那对排查有用）：" + out
    assert "/Users/" not in out, "即便未知也不该泄漏本地路径：" + out


def test_空stderr要给出可读说法而不是空串():
    f = _f()
    out = f("", "https://github.com/o/n.git")
    assert out.strip(), "空 stderr 返回了空串"
    assert "git" in out.lower(), out


# ── ⑤ 必须真的接到 clone_repo 上 ─────────────────────────────

def test_clone_repo必须调用映射器而不是原样返回stderr():
    import inspect
    from skills.research.code_reproduce import clone_repo
    src = inspect.getsource(clone_repo)
    assert "_friendly_git_error" in src, \
        "clone_repo 仍在原样返回 git 的 stderr"
    # ⚠⚠ 扫**可执行语句**，不能扫 docstring ——
    #   `clone_repo` 的 docstring 里逐字引用了旧的 `proc.stderr.strip()[-500:]`
    #   来解释「原先是什么样」，于是第一版判据红在**我自己写的说明**上。
    #   与「文本匹配分不清代码与提及」同族（第三次）。
    #   顺序：先剥 docstring，再剥块注释，最后剥 `#` 行注释（Python 语法）。
    import re as _re
    code = _re.sub(r'"""\s*clone_repo\b.*?"""', "", src, flags=_re.S)
    code = _re.sub(r'"""[\s\S]*?"""', "", code)
    code = _re.sub(r"/\*.*?\*/", "", code, flags=_re.S)
    code = _re.sub(r"#[^\n]*", "", code)
    assert "proc.stderr.strip()[-500:]" not in code, \
        "clone_repo 的可执行语句里还留着原样返回的写法：" + code[-300:]
