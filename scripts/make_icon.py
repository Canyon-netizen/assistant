#!/usr/bin/env python3
"""scripts/make_icon.py — 从 icon.svg 生成 .icns（不依赖 iconutil）

为什么不用 iconutil
-------------------
`iconutil` 在受限环境（CI 沙箱 / 受限 HOME）下会失败：
它要往系统临时目录写中间文件，报
    Failed to generate ICNS  /  Cannot write to file /var/folders/...
`build_app.sh` 里那条 iconutil 路径就是这么挂的 —— 结果 .app 一直用的是
macOS 默认图标，图标这步从来没成功过。

.icns 本身其实是个很简单的容器格式，手写反而更可控：

    文件 = 'icns' (4B) + 总长度 (4B, 大端, 含头)
         + 若干 chunk: 类型(4B) + 长度(4B, 大端, 含这 8B 头) + 数据

chunk 类型与尺寸（PNG 数据即可）：
    ic11 32    ic12 64    ic07 128   ic13 256   ic08 256   ic14 512   ic09 512   ic10 1024

用法：
    python scripts/make_icon.py app/assets/icon.svg packaging/macos/icon.icns
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

import pymupdf

# (ICNS chunk 类型, 边长)
CHUNKS = [
    (b"ic11", 32),      # 16@2x
    (b"ic12", 64),      # 32@2x
    (b"ic07", 128),
    (b"ic13", 256),     # 128@2x
    (b"ic08", 256),
    (b"ic14", 512),     # 256@2x
    (b"ic09", 512),
    (b"ic10", 1024),    # 512@2x
]


def render_pngs(svg: str, out_dir: Path) -> dict[int, bytes]:
    """把 SVG 各尺寸栅格化成 PNG 字节。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(svg)
    page = doc[0]
    base = 512.0  # SVG viewBox 是 512

    pngs: dict[int, bytes] = {}
    for _tag, size in CHUNKS:
        if size in pngs:
            continue
        scale = size / base
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        path = out_dir / f"{size}.png"
        pix.save(str(path))
        pngs[size] = path.read_bytes()
    return pngs


def build_icns(pngs: dict[int, bytes]) -> bytes:
    """拼装 .icns 容器。"""
    body = b""
    for tag, size in CHUNKS:
        data = pngs[size]
        body += tag + struct.pack(">I", len(data) + 8) + data
    # 头里的总长度包含头本身 8 字节
    return b"icns" + struct.pack(">I", len(body) + 8) + body


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    svg = Path(argv[1])
    out = Path(argv[2])
    if not svg.is_file():
        print(f"找不到 SVG: {svg}", file=sys.stderr)
        return 1

    cache = out.parent / "_icon_pngs"
    pngs = render_pngs(str(svg), cache)
    blob = build_icns(pngs)
    out.write_bytes(blob)

    print(f"[icon] {svg} → {out}  ({len(blob) / 1024:.0f} KB, "
          f"{len(pngs)} 种尺寸, {len(CHUNKS)} 个 chunk)")
    # 校验能读回来
    magic = out.read_bytes()[:4]
    total = struct.unpack(">I", out.read_bytes()[4:8])[0]
    assert magic == b"icns", f"magic 不对: {magic!r}"
    assert total == out.stat().st_size, (
        f"头里的总长度 {total} 与实际 {out.stat().st_size} 不符")
    print(f"[icon] 校验通过：magic=icns, 总长 {total} 字节与文件一致")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
