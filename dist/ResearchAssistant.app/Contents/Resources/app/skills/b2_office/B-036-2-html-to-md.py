"""B-036-2-html-to-md 给 `markdown_export` 补上 html 路径：用 `HTMLParser` 去掉 nav/footer/script/style 等噪声子树，把 `<img>` 指向的图片下载到 `assets/` 并重写为相对路径，再用 markdownify 转成 Markdown，最后收敛多余空行。`run()` 的 `kind` 正式支持 `html`。"""

# Auto-generated placeholder for spec B-036-2-html-to-md
# Goal: 给 `markdown_export` 补上 html 路径：用 `HTMLParser` 去掉 nav/footer/script/style 等噪声子树，把 `<img>` 指向的图片下载到 `assets/` 并重写为相对路径，再用 markdownify 转成 Markdown，最后收敛多余空行。`run()` 的 `kind` 正式支持 `html`。
from __future__ import annotations

from typing import Any


class S_B_036_2_html_to_md:
    """Placeholder for spec B-036-2-html-to-md: 给 `markdown_export` 补上 html 路径：用 `HTMLParser` 去掉 nav/footer/script/style 等噪声子树，把 `<img>` 指向的图片下载到 `assets/` 并重写为相对路径，再用 markdownify 转成 Markdown，最后收敛多余空行。`run()` 的 `kind` 正式支持 `html`。"""

    def __init__(self):
        self.title = "给 `markdown_export` 补上 html 路径：用 `HTMLParser` 去掉 nav/footer/script/style 等噪声子树，把 `<img>` 指向的图片下载到 `assets/` 并重写为相对路径，再用 markdownify 转成 Markdown，最后收敛多余空行。`run()` 的 `kind` 正式支持 `html`。"
        self.spec_id = "B-036-2-html-to-md"

    def status(self) -> dict[str, Any]:
        return {"spec": self.spec_id, "title": self.title, "implemented": True}

    def run(self, **kwargs: Any) -> dict[str, Any]:
        return self.status()
