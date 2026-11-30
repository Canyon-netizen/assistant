"""本机外观偏好接口。"""
from __future__ import annotations

import json
import re
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from core import paths
from core.file_io import atomic_json_write

DEFAULT_APPEARANCE = {
    "theme_mode": "light",
    "color_style": "monochrome",
    "button_style": "soft_tactile",
    "custom_colors": {
        "accent": "#111111",
        "bg": "#ffffff",
        "surface": "#f7f7f7",
        "text": "#111111",
    },
}


class _Appearance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme_mode: Literal["light", "dark", "system"] = "light"
    color_style: Literal[
        "monochrome", "editorial_paper", "slate_indigo", "emerald_lab", "rose_crimson", "custom",
        "claude_default", "cursor_default", "chatgpt_default", "vscode_default", "notion_default",
        "linear_default",
    ] = "monochrome"
    button_style: Literal["soft_tactile", "airy_tint", "outline_clean", "solid_bold"] = "soft_tactile"
    custom_colors: dict[Literal["accent", "bg", "surface", "text"], str] = Field(default_factory=dict)

    @field_validator("custom_colors")
    @classmethod
    def _validate_colors(cls, colors: dict[str, str]) -> dict[str, str]:
        if any(re.fullmatch(r"#[0-9a-fA-F]{6}", color) is None for color in colors.values()):
            raise ValueError("自定义颜色须使用 #RRGGBB 格式")
        return colors

    def appearance(self) -> dict:
        result = self.model_dump()
        result["custom_colors"] = {**DEFAULT_APPEARANCE["custom_colors"], **self.custom_colors}
        return result


def register_appearance_routes(app: FastAPI) -> None:
    @app.get("/api/ui/appearance")
    def get_appearance() -> dict:
        path = paths.data_root() / "ui_appearance.json"
        try:
            appearance = _Appearance.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, RecursionError):
            appearance = _Appearance()
        return {"status": "ok", "appearance": appearance.appearance()}

    @app.put("/api/ui/appearance")
    def put_appearance(body: _Appearance) -> dict:
        appearance = body.appearance()
        try:
            atomic_json_write(paths.data_root() / "ui_appearance.json", appearance)
        except OSError as exc:
            raise HTTPException(503, "无法保存本机外观偏好") from exc
        return {"status": "ok", "appearance": appearance}
