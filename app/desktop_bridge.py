"""桌面端暴露给页面的极小桥接：外部链接交给系统浏览器，文本落盘。

## 为什么需要它

`pywebview 6.2.1` **没有**任何「打开外部链接」的 API ——
实测 `dir(webview)` 里没有 `open_in_browser`，`webview.util` 里也没有，
`Window` 上只有 `load_url`（那会把**当前窗口**换成那个网页，
等于把应用本身变成浏览器，退出都退不出去）。

而前端的外链一律是 `<a href="…" target="_blank">`（`papers.js` 的
「打开原文 ↗」）。在 macOS 的 WKWebView 里，`target="_blank"`
默认**不新建窗口、也不导航** —— 也就是点了没反应。

后果不是「多一个不方便的按钮」，而是**一条死路**：
`library.py` 的 `MAX_FULLTEXT_CHARS = 200_000` 截断超长全文，
截断提示（`papers.js` 的 `⚠ 已截断`）写的是
「要读完整全文请打开上面的原文链接」——
真库实测有 **15 篇**超限，最大一篇 590268 字符（66% 被丢），
而那 15 篇**唯一**的读全出口就是这个链接。

## 两个能力，各自的边界

| 方法 | 干什么 | 边界 |
|---|---|---|
| `open_external` | 把 http/https 链接交给系统浏览器 | 别的 scheme 一律拒 |
| `save_text_file` | 写文本到数据目录，回绝对路径 | **不用**系统另存为对话框（见方法 docstring） |

## 浏览器 / 开发模式不受影响

前端只在 `window.pywebview && window.pywebview.api &&
window.pywebview.api.open_external` 存在时才走桥接，
否则保持 `<a>` 的默认行为。所以用普通浏览器打开后端时
（开发模式）行为与改动前**逐字节相同**。
"""
from __future__ import annotations

import sys
import webbrowser
from os.path import splitext
from typing import Any, Dict
from urllib.parse import urlparse

# 只放行这两个 scheme。其余（含 file:// / javascript: / 自定义 scheme）拒绝。
_ALLOWED_SCHEMES = ("http", "https")
_MAX_FILENAME_CHARS = 120
_MAX_FILENAME_BYTES = 255


class DesktopBridge:
    """注入页面的对象。方法会经 pywebview 的 js_api 暴露给 JS。"""

    def open_external(self, url: str) -> Dict[str, Any]:
        """在**系统默认浏览器**里打开 url，不动本应用窗口。

        返回 dict 而不是抛异常：pywebview 会把 Python 异常转成 JS 侧的
        拒绝态，前端拿到的信息反而更少。调用方读 `ok` 与 `reason`。
        """
        raw = (url or "").strip()
        if not raw:
            return {"ok": False, "reason": "空链接"}
        try:
            parsed = urlparse(raw)
        except ValueError as e:
            return {"ok": False, "reason": f"链接解析失败: {type(e).__name__}"}
        scheme = (parsed.scheme or "").lower()
        if scheme not in _ALLOWED_SCHEMES:
            # 说清拒的是**哪个** scheme，不笼统说「非法链接」
            return {"ok": False, "reason": f"不打开 {scheme or '无协议'} 链接（只放行 http/https）"}
        if not parsed.netloc:
            return {"ok": False, "reason": "链接里没有主机名"}
        try:
            accepted = bool(webbrowser.open(raw))
        except Exception as e:  # 拉不起浏览器时也要给得出话
            return {"ok": False, "reason": f"{type(e).__name__}: {e}"}
        if not accepted:
            # webbrowser.open 返回 False 表示「系统没能接受这个请求」。
            # 不编「已打开」。
            return {"ok": False, "reason": "系统没能打开浏览器"}
        # ⚠ **措辞只能是「已交给系统」，不能是「已打开」**（2026-10-02 实测纠正）。
        #   `webbrowser.open()` 返回 True 只表示**系统接受了打开请求**，
        #   不表示真的弹出了浏览器窗口。实测在这个沙箱里压根没有浏览器，
        #   osascript 打了「Connection invalid」而 `webbrowser.open` 仍返回 True ——
        #   那一刻我的文案是「已在系统浏览器打开」，**那是编的**。
        #   真实结果只有用户看得见，所以他必须自己判断。
        return {"ok": True, "reason": "已交给系统浏览器处理（是否真的弹出请看你的浏览器）"}

    # ── 文本落盘 ────────────────────────────────────────────────
    #
    # 导出带引用的会话需要**把文件交到用户手里**。浏览���里是 `<a download>`，
    # 桌面端（WKWebView）那条路实测不可靠，所以走这里：写到应用自己的
    # 可写数据目录，把**绝对路径**回给前端，由界面如实显示。

    def save_text_file(self, filename: str, content: str, subdir: str = "exports") -> Dict[str, Any]:
        """把一段文本写进数据目录，返回绝对路径。

        ⚠ **刻意不用系统「另存为」对话框**（2026-10-02 实测 pywebview 6.2.1，
          沙箱无 GUI）：

            Window.create_file_dialog(dialog_type, directory, allow_multiple,
                                      save_filename, file_types, self.uid)
                                              ↑ 第 6 个位置参数
            cocoa.create_file_dialog(..., file_filter, main_thread=False)
                                                   ↑ 这里接的是 main_thread

          `self.uid` 是个**非空字符串**（真值）⇒ 走 `if main_thread:` 分支，
          `NSSavePanel.runModal()` 会在**当前线程**直接跑。而 js_api 方法
          跑在 pywebview 的**非主线程**上 —— 在那里弹 Cocoa 模态面板是
          未定义行为，沙箱里无法验证。**不赌**，改成写自己的目录 + 回路径。

        文件名会被清洗：目录分隔符、`..`、控制字符一律去掉，
        免得论文标题里的 `/` 或 `../` 把文件写到数据目录外面去。
        """
        from core.paths import data_path

        safe = _safe_basename(filename)
        if not safe:
            return {"ok": False, "reason": "文件名清洗后是空的"}
        # subdir 也只留一段，防 `../../etc`
        seg = "".join(c for c in str(subdir or "exports") if c.isalnum() or c in "-_") or "exports"
        try:
            target = data_path(seg, safe)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content or ""), encoding="utf-8")
        except Exception as e:  # 写不了就说写不了，不假装成功
            return {"ok": False, "reason": f"{type(e).__name__}: {e}"}
        # 存在性**再确认一次**再报成功 —— 上面 write_text 抛异常才算失败，
        # 但文件系统撒谎的情况（配额、只读挂载）不能靠"没抛异常"推断。
        if not target.is_file():
            return {"ok": False, "reason": "写完了但文件不在说好的位置"}
        return {"ok": True, "path": str(target), "filename": target.name}

    # pywebview 6.x 会先探测每个公开属性来决定暴露哪些方法。
    # 属性读取抛异常会让它把整个对象判成不可用，所以这里必须安静地返回。
    def __getattr__(self, name: str) -> Any:  # pragma: no cover - 防御性
        print(f"[bridge] 未知调用: {name}", file=sys.stderr)
        return None


def _safe_basename(filename: str) -> str:
    """把任意标题压成一个安全的单段文件名（不含分隔符 / .. / 控制字符）。"""
    s = str(filename or "").strip()
    # 先砍掉所有路径成分：无论用户传的是 "a/b" 还是 "../../etc/passwd"
    s = s.replace("\\", "/").split("/")[-1]
    s = "".join(c for c in s if c.isprintable() and c not in '/:*?"<>|')
    s = s.strip(". ")          # 前导的 ".." 会让上层的 join 逃出目录
    if len(s) <= _MAX_FILENAME_CHARS and len(s.encode("utf-8")) <= _MAX_FILENAME_BYTES:
        return s

    stem, suffix = splitext(s)
    stem_chars = _MAX_FILENAME_CHARS - len(suffix)
    stem_bytes = _MAX_FILENAME_BYTES - len(suffix.encode("utf-8"))
    # 至少为文件名保留一个完整字符。过长的后缀和正文一起截断。
    if stem_chars <= 0 or stem_bytes < len(stem[0].encode("utf-8")):
        stem, suffix = s, ""
        stem_chars, stem_bytes = _MAX_FILENAME_CHARS, _MAX_FILENAME_BYTES

    # 字节边界可能切断多字节字符，丢掉末尾不完整的字符。
    prefix = stem[:stem_chars].encode("utf-8")[:stem_bytes].decode("utf-8", errors="ignore")
    return prefix.rstrip(". ") + suffix
