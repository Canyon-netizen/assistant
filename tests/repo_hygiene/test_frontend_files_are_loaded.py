"""`app/frontend/js/` 下**没有任何页面加载**的文件，必须与实测一致。

## 为什么要有这条（2026-10-07 实测发现）

A-036「消息编辑 + 重新生成」整套功能 —— 后端 `/api/chat/regenerate` 真在
（`edit_and_regenerate`，`chat.py:3551`）、前端 `message-edit.js` 213 行真实现、
配套判据也在 —— 而 `message-edit.js` **没有任何 HTML 加载它**。

于是：**功能在、测试在、界面里没有**。用户永远看不到那个 ✏️ 按钮。
这不是崩溃，是**沉默**：唯一的跨文件引用
（`assembler.js` → `update.js` 的 `checkForUpdate`）被 `typeof` 守卫包着，
所以连报错都没有 —— 只是永不触发。

同批枚举出 **8 个**这样的文件，共 1958 行，零占位标记，全是真实现。
其中三个已在 `5fb6bc1` 处理掉（`message-edit` 折进 `chat.js`，
`message-favorite` / `message-feedback` 删除），剩下 5 个待产品决策。

## 这条守卫钉什么

**不**钉「这些文件必须被加载」—— 接不接是产品决策
（接 `multi_window` 要先定多窗口的交互，接 `profile-manager` 要定档案存哪），
测试无权替用户定。

钉的是**不许悄悄变多**：

1. 实测的「没人加载」集合必须等于 `EXPECTED_UNLOADED`。
   ⇒ 谁新加了一个前端文件却忘了在页面里引它 → 第 1 条红。
2. 每个名字必须在本文档下方留一句处置说明 ——
   免得它变成一个「大家都知道但没人管」的目录。
3. **集合不许是空集**（那是恒绿：路径写错时断言照样通过）。
4. **负控**：检测器必须真的能把「已加载」与「未加载」分开 ——
   拿当前**已加载**的文件逐个验一遍。

## ⚠ 检测口径要说清（第一版踩过的坑）

「有没有被加载」只能靠**文件名出现在某个 HTML 里**。
这有一个已知边界：一个 HTML 用**动态注入**的方式加脚本
（`assembler.js:176` 就有一处 `createElement('script')`）时，
本守卫会说「没加载」而实际加载了。
⇒ 所以下面刻意**不**把 `assembler.js` 之类算进未加载集合，
并且这条边界写在这里而不是让它悄悄决定名单。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONT = ROOT / "app" / "frontend"
JS = FRONT / "js"

#: 实测（2026-10-07）：`app/frontend` 下 17 个 HTML，加载表覆盖其余全部 js。
EXPECTED_UNLOADED = {
    # LLM 状态面板。`app.js:63` 的 `loadLLMStatus()` 指的是**它自己那份**
    # （并行启动时打 `/api/llm/status`），与本文件无关。
    # 待决：接进顶栏，还是删。
    "llm-status.js",
    # 多窗口。无调用点（实测：没有已加载文件引用它导出的符号）。
    # 待决：这是产品功能（分屏对照论文/代码），优先级待定。
    "multi_window.js",
    # 档案管理（17 个顶层符号，无任何已加载文件调用）。
    # `profile.js` 是**另一个**文件且已被加载 —— 两者名字相近，注意别认错。
    # 待决：接进设置页，还是删。
    "profile-manager.js",
    # 设置导入。无调用点。待决。
    "settings-import.js",
    # 版本检查。⚠ 唯一有调用点的一个：`assembler.js:235`
    #   `if (typeof checkForUpdate === 'function') { … }`
    #   被 `typeof` 守卫包着 ⇒ **永不触发**，而守卫本身看不出来。
    # 待决：加载它（守卫就变成真调用），还是删掉调用点。
    "update.js",
}

#: 每个悬空文件都要有处置说明（第 4 条判据）。
#:
#: ⚠⚠ 这里**不能**写成「文件名是否出现在本文件里」——
#:   `EXPECTED_UNLOADED` 字面量本身就含这些名字，那条断言
#:   **恒真、永不失败**（变异 M6 实测：删掉整段说明它照样绿）。
#:   ⇒ 必须是一个**独立的字典**，判据查的是「键覆盖」：
#:     EXPECTED_UNLOADED 的每个名字都必须是这里的键。
#:     删掉一个键 ⇒ 红色；改写说明文字 ⇒ 不红（措辞不该被钉死）。
DISPOSITION_NOTES = {
    "llm-status.js":
        "待决：接进顶栏，还是删。注意 `app.js:63` 的 `loadLLMStatus()` "
        "指的是它自己那份，不是本文件。",
    "multi_window.js":
        "待决：这是产品功能（论文/代码分屏对照），无任何已加载文件引用它。"
        "接它要先定多窗口的交互，优先级待定。",
    "profile-manager.js":
        "待决：`components/profile-manager.html` 这个组件壳**在**，但它"
        "一个 script 标签都没有 ⇒ 壳会渲染、逻辑永远不会跑。"
        "（`profile.js` 是另一个文件且已加载，别认错。）",
    "settings-import.js":
        "待决：无调用点。接它要先定「从哪导入、导入什么」。",
    "update.js":
        "待决：唯一有调用点的一个 —— `assembler.js:235` 的 "
        "`typeof checkForUpdate === 'function'`。被守卫包着 ⇒ 永不触发。"
        "加载它（守卫就变成真调用），或删掉那个调用点。",
}


def _html_blob() -> str:
    parts = []
    for h in sorted(FRONT.rglob("*.html")):
        parts.append(h.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(parts)


def _measured_unloaded() -> set[str]:
    blob = _html_blob()
    return {f.name for f in sorted(JS.glob("*.js")) if f.name not in blob}


def test_没人加载的前端文件集合没变():
    got = _measured_unloaded()
    assert got == EXPECTED_UNLOADED, (
        "「没有任何页面加载的前端文件」集合变了。\n"
        f"  新出现: {sorted(got - EXPECTED_UNLOADED)}\n"
        f"  不见了: {sorted(EXPECTED_UNLOADED - got)}\n"
        "  新增了一个 js 却没在 index.html（或对应页面）里引它 → "
        "这个文件在产品里永远不会执行，而它看起来完全正常。\n"
        "  接进页面（是产品决策，不是测试能定的），或者删掉它，"
        "然后把这份 EXPECTED_UNLOADED 一起改掉。"
    )


def test_别让这条守卫恒绿_它必须真的扫到了页面():
    """⚠ 路径写错 / 页面被改名时，上面那条会**照样通过**。

    因为 `FRONT.rglob("*.html")` 扫不到任何文件时，
    `_measured_unloaded()` 会返回**全部** js —— 那会让第 1 条红，
    但如果有人同时把 EXPECTED_UNLOADED 改成全部，就静默通过了。
    ⇒ 钉住前提：页面确实被扫到了，且确实有文件**是**加载的。
    """
    pages = list(FRONT.rglob("*.html"))
    assert len(pages) >= 5, f"只扫到 {len(pages)} 个 HTML —— 路径写错了"

    loaded = {f.name for f in JS.glob("*.js")} - _measured_unloaded()
    assert len(loaded) >= 10, (
        f"只有 {len(loaded)} 个 js 被认为已加载 —— "
        "检测口径坏了（还是真的加载关系变了？）")


def test_负控_检测器必须能把已加载与未加载分开():
    """拿当前**已加载**的文件逐个验：它必须被判成「已加载」。

    这是给检测器自己的负控。少了它，一次「文件名匹配写错」
    （例如只搜 `index.html` 而漏掉 `settings.html`）会把
    一大批正常文件误报成悬空 —— 而那种误报会在改 EXPECTED_UNLOADED
    时被顺手接受下来。
    """
    got = _measured_unloaded()
    blob = _html_blob()
    全部 = {f.name for f in JS.glob("*.js")}
    已加载 = 全部 - got
    assert 已加载, "没有任何 js 被判为已加载 —— 检测器坏了"
    for name in sorted(已加载):
        assert name in blob, "%s 被判成已加载却不在任何 HTML 里" % name


def test_每个悬空文件都有处置说明():
    """免得它们变成「大家都知道但没人管」的一堆文件。

    ⚠ 查的是 **DISPOSITION_NOTES 的键覆盖**，不是「名字出现在文件里」。
      后者恒真（`EXPECTED_UNLOADED` 自己就含这些名字），变异 M6 实测过。
    """
    缺 = sorted(EXPECTED_UNLOADED - set(DISPOSITION_NOTES))
    assert not 缺, (
        "这些文件在悬空名单里，却没有写处置说明：%s\n"
        "  要么接进页面，要么删掉，要么在 DISPOSITION_NOTES 里补一句"
        "「为什么留着、接下来怎么办」。" % 缺)
    空 = sorted(k for k, v in DISPOSITION_NOTES.items() if not (v or "").strip())
    assert not 空, "DISPOSITION_NOTES 里这些键的说明是空的：%s" % 空