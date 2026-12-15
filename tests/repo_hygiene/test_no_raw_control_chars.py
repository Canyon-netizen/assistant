"""源码里不许出现**裸控制字符**。

## 为什么

2026-10-07 实测踩到：`app/frontend/js/chat.js` 里有 **6 个裸 NUL 字节**
（`\0ESC` / `\0CODE` 哨兵分隔符写成了真字节而不是 `\\u0000` 转义）。

后果不是「代码跑不对」—— JS 里裸 NUL 和 `\\u0000` 完全等价，测试照过。
后果是**这个文件对所有文本工具隐身**：

    $ file app/frontend/js/chat.js
    app/frontend/js/chat.js: data          ← 不是 UTF-8 text，是 data
    $ rg renderMessages app/frontend/js/chat.js
    （零命中 —— 6 次搜索，全部静默返回空）

ripgrep / `file` / 多数编辑器 / 若干 diff 工具都靠「含 NUL 即二进制」判定。
⇒ 项目里**最重要的那个前端文件**（4400 行）一直在躲内容搜索：
本文件被发现之前，我用它验证「某函数是否被调用」连查了好几次，
每次都是零命中，我一度以为 `chat.js` 是个空壳。

**这不是编译错误，是测量仪器坏了。** 而仪器坏了不会报错，
它只会安静地给你一个「没有」的答案 —— 然后你照着那个答案改错方向。

同批还查到两个前端测试文件也中招
（`md_katex_math.test.mjs` 3 个、`md_escaped_star_truth.test.mjs` 1 个），
也就是说连守护 markdown 数学渲染的那两条判据自己都搜不到。

## 判据为什么这么写

- **不只查 NUL**：一并查其余 C0 控制字符（`\\t \\n \\r` 除外）。
  它们同样会让工具判二进制，只是慢一点坏。
- **排除可执行/二进制目录**（`.venv` / `dist` / `build` / `.cache` / `.runtime` …）
  —— 那些本来就该是二进制，扫它们只会天天假红。
- **报的是文件 + 行号 + 建议写法**，不是「不许有」。禁令型判据必须写清
  「正确做法是什么」，否则它就从提醒变成了路障。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

#: 不扫的目录：要么天然是二进制（venv/dist/build），
#: 要么是本地产物、不该进版本库（.cache/.runtime）。
SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    "dist", "build", ".cache", ".runtime", "memory_store", ".mypy_cache",
    # ⚠ `plans/` 必须在列表里，理由与其它目录不同：
    #   它是 `.gitignore:2` 明确排除的**本地专有规划笔记**（CLAUDE.md 第 3 条
    #   「plans/ 不纳入 git」）。实测 `plans/commits/B-Skills生态/B4-编程/
    #   B-067-1-test-generate.md:284` 里有 1 个裸 NUL ——
    #   把本地笔记算进来会让这条守卫**永久判红**，而它与产品无关。
    #   ⇒ 守卫的对象是**要入库、要被搜索、要被人读**的代码与文档。
    "plans",
}

#: 仅排除仓库顶层的独立子树，不按任意路径段误伤 `core/harness/`、`benchmarks/harness/` 等 Python 子包。
SKIP_ROOT_DIRS = {"harness"}

#: 只查源码/文档类扩展名。跑二进制测试数据不在本守卫职责内。
SCAN_SUFFIX = {
    ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".py", ".html", ".css", ".scss",
    ".json", ".yaml", ".yml", ".toml", ".ini",
    ".md", ".txt", ".sh",
}

#: 允许出现的 C0 控制字符：制表/换行/回车。少了任何一个，文本文件都不合法。
ALLOWED_CTRL = {0x09, 0x0A, 0x0D}


def _iter_source_files():
    """产出 (绝对路径, 相对 ROOT 的相对路径)，按相对路径全局排序。

    ⚠⚠ 2026-10-15：**先剪枝再走，不要物化完再过滤**。
    原来写的是 `for p in sorted(ROOT.rglob("*"))` —— 它先把**整个仓库**的
    路径全物化并排序，`SKIP_DIRS` 的过滤排在**之后**，被排除的目录
    照样要走一遍。

    实测（2026-10-15，本机）：

        sorted(ROOT.rglob("*")) = 442,347 条，**6.5 s**
        剪掉 SKIP_DIRS 之后     =  79,171 条，**0.3 s**

    `.runtime` 一家就占 **82.1%**（305,334 个文件 / 224 GB 暂存）。
    ⇒ 这不是常数开销，是**随暂存目录线性增长**的隐患：清一次暂存就快一次，
    下次跑长任务又慢回去。

    ⚠ 产出集合必须与旧写法**完全一致** ——
    `test_剪枝只省白走_不改变产出集合` 用一棵合成树钉住这一点
    （含嵌套 SKIP_DIRS 与目录符号链接）。
    """
    out = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        # 剪枝：任何一层命中 SKIP_DIRS 就不再下潜；
        # 顶层目录（base == ROOT）额外排除 SKIP_ROOT_DIRS（如独立子树 `harness/`），
        # 避免误伤 `core/harness/`、`benchmarks/harness/` 等 Python 子包。
        base = Path(dirpath)
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS
            and not (base == ROOT and d in SKIP_ROOT_DIRS)
        ]
        for fn in filenames:
            p = base / fn
            if p.suffix.lower() not in SCAN_SUFFIX:
                continue
            out.append((p, p.relative_to(ROOT)))
    out.sort(key=lambda pair: pair[1])
    yield from out


def _bad_ctrl(path: Path) -> list[tuple[int, int]]:
    """返回 [(行号, 码点)]，只列非法控制字符。"""
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        # 不是合法 UTF-8 —— 那本身就是工具会判二进制的信号。
        return [(0, 0)]
    bad = []
    for lineno, line in enumerate(text.split("\n"), 1):
        for ch in line:
            if ord(ch) < 0x20 and ord(ch) not in ALLOWED_CTRL:
                bad.append((lineno, ord(ch)))
                break
    return bad


def test_源码文件不含裸控制字符():
    offenders = []
    for p, rel in _iter_source_files():
        bad = _bad_ctrl(p)
        if bad:
            offenders.append((str(rel), p.stat().st_size, bad[:4], len(bad)))
    assert not offenders, (
        "这些源码文件含裸控制字符 ⇒ 工具会把它们判成二进制，"
        "**内容搜索会静默返回零命中**（ripgrep / file / 多数编辑器）。\n"
        "正确做法：把裸字节写成转义序列，例如 "
        "字符串里用 '\\u0000'、正则里也用 '\\u0000'（正则里的 '\\0' "
        "是反向引用，不能用）。\n"
        "受影响文件：\n  %s"
        % "\n  ".join(
            "  %s（%d 字节，%d 处；前几处行号/码点：%s）"
            % (rel, sz, tot, bad)
            for rel, sz, bad, tot in offenders))


def test_至少真的扫到了东西_别让这条守卫因为路径写错而恒绿():
    """守卫自己恒绿 = 什么都没量到。

    `ROOT` 写错、或 `SCAN_SUFFIX` 收窄到空，断言都会通过而毫无意义。
    ⇒ 钉住「扫到了足够多的文件」这个前提。
    """
    n = sum(1 for _ in _iter_source_files())
    assert n > 100, "只扫到 %d 个文件 —— 路径或后缀过滤写错了，这条守卫恒绿" % n
    assert (ROOT / "app" / "backend" / "chat.py").is_file(), (
        "连 app/backend/chat.py 都扫不到 —— ROOT 算错了")


def test_本守卫能抓到裸NUL_不是恒绿():
    """负控：把一个**必然**含裸 NUL 的字节喂进扫描器，断言它被抓到。

    ⚠ 这条很容易写错而变成恒绿：用 `tmp_path` 造的文件路径不在
    `_iter_source_files()` 的扫描范围内，所以不能真的落一个文件再调用它 ——
    那样断言的是「文件不在扫描范围」，与「扫描器能识别」无关。
    ⇒ 直接测识别函数 `_bad_ctrl`，把「识别能力」与「扫描范围」两件事分开。
    """
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".js", delete=False) as f:
        f.write(b"var a = '\\u0000ESC';\nvar b = '\x00ESC';\n")
        tmp = Path(f.name)
    try:
        bad = _bad_ctrl(tmp)
        assert bad, "扫描器没认出裸 NUL —— 这条守卫是恒绿的"
        assert any(cp == 0 for _ln, cp in bad), bad
    finally:
        tmp.unlink(missing_ok=True)


def test_合法的制表换行回车不算问题():
    """别把正常文本判成坏 —— 否则守卫会因为太严而被绕过。"""
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".js", delete=False) as f:
        f.write(b"function a() {\n\treturn 1;\r\n}\n")
        tmp = Path(f.name)
    try:
        assert not _bad_ctrl(tmp), "把正常的缩进/换行判成了非法控制字符"
    finally:
        tmp.unlink(missing_ok=True)


# ── 剪枝等价性：省掉「白走」，不能少扫一个文件 ──────────────────────────

def _scan_unpruned(root: Path):
    """**旧写法**的参照实现：物化全仓库再过滤。故意保留，供对照。"""
    out = set()
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if rel.parts and rel.parts[0] in SKIP_ROOT_DIRS:
            continue
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if p.suffix.lower() not in SCAN_SUFFIX:
            continue
        out.add(rel)
    return out


def test_剪枝只省白走_不改变产出集合(tmp_path, monkeypatch):
    """剪枝版与旧写法的**产出集合必须逐个相同**。

    为什么要有这条：`_iter_source_files` 改成「遍历时剪枝」是为了不再
    把 `.runtime` 那 30 万个文件物化+排序。但如果剪枝剪多了，
    守卫就会**悄悄少扫文件**而照样绿灯 —— 那是本条最坏的失败模式
    （与本文件开头那个案例同族：静默返回零命中）。

    ⚠ 用**合成树**而不是真仓库做对照：真仓库那份旧写法要 6.5 s，
    放进常规回归等于把省下来的时间又花回去。
    """
    root = tmp_path / "repo"
    # 正常文件（应被扫到）
    (root / "app").mkdir(parents=True)
    (root / "app" / "a.js").write_bytes(b"var a=1;\n")
    (root / "top.py").write_bytes(b"x = 1\n")
    # 顶层 `harness/` 应被剪掉，但嵌套的 `core/harness/` 必须保留扫描
    (root / "harness").mkdir()
    (root / "harness" / "ignored.ts").write_bytes(b"\x00\n")
    (root / "core" / "harness").mkdir(parents=True)
    (root / "core" / "harness" / "kept.py").write_bytes(b"y = 2\n")
    # 顶层 SKIP_DIRS（应被剪掉，且**不该**被扫）
    (root / ".runtime").mkdir()
    (root / ".runtime" / "junk.js").write_bytes(b"\x00\n")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "m.js").write_bytes(b"\x00\n")
    # **嵌套** SKIP_DIRS（最容易剪漏的一种）
    (root / "app" / "__pycache__").mkdir()
    (root / "app" / "__pycache__" / "c.py").write_bytes(b"\x00\n")
    deep = root / "sub" / "dist" / "deeper"
    deep.mkdir(parents=True)
    (deep / "d.css").write_bytes(b"\x00\n")
    # 后缀不在 SCAN_SUFFIX（两种写法都不该扫）
    (root / "pic.png").write_bytes(b"\x00\n")

    monkeypatch.setattr(sys.modules[__name__], "ROOT", root)

    got = [rel for _p, rel in _iter_source_files()]
    assert got == sorted(got), "产出必须按相对路径排序（旧写法是全局 sorted）"
    assert set(got) == _scan_unpruned(root), (
        "剪枝版与旧写法产出不一致：\n  只在剪枝版: %s\n  只在旧写法: %s"
        % (sorted(set(got) - _scan_unpruned(root)),
           sorted(_scan_unpruned(root) - set(got))))
    # 负控：合成树里必须真的扫到了东西，否则上面那条比较是空集相等
    assert set(got) == {
        Path("app/a.js"),
        Path("core/harness/kept.py"),
        Path("top.py"),
    }, sorted(got)


def test_剪枝版的产出不为空_否则上面那条比较是空集相等(tmp_path, monkeypatch):
    """配套的负控：在**真仓库**上，剪枝版必须扫到足够多的文件。

    ⚠ 上一条用合成树做对照（否则每次回归都要多花 6.5 s）。
    ⇒ 合成树证明「剪枝不改变集合」，本条证明「真仓库上集合不是空的」，
    两条合起来才排掉「两版都扫不到东西 ⇒ 假相等」。
    """
    n = sum(1 for _ in _iter_source_files())
    assert n > 100, "真仓库上只扫到 %d 个文件" % n


def test_说明文档里还留着这条的真实案例():
    """守卫要能指回它为什么存在。

    若将来有人「清理」掉 chat.js 注释里的这段案例，
    下一个碰到同一现象的人会重新踩一遍。
    不钉具体措辞（改写就失效），只断言它还提到「搜索」与「静默」。
    """
    t = (ROOT / "tests" / "repo_hygiene" / "test_no_raw_control_chars.py").read_text(
        encoding="utf-8")
    assert "静默" in t and "搜索" in t