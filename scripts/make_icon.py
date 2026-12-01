#!/usr/bin/env python3
"""scripts/make_icon.py — 从 icon.svg 生成 macOS .icns 或 Windows .ico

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
    python scripts/make_icon.py app/assets/icon.svg packaging/windows/icon.ico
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
ICO_SIZES = (16, 32, 48, 64, 128, 256)
ICO_HEADER = struct.Struct("<HHH")
ICO_ENTRY = struct.Struct("<BBBBHHII")


def render_pngs(svg: Path, sizes: tuple[int, ...], *, alpha: bool) -> dict[int, bytes]:
    """把 SVG 各尺寸栅格化成 PNG 字节。"""
    pngs: dict[int, bytes] = {}
    with pymupdf.open(svg) as doc:
        page = doc[0]
        for size in dict.fromkeys(sizes):
            matrix = pymupdf.Matrix(size / page.rect.width, size / page.rect.height)
            pngs[size] = page.get_pixmap(matrix=matrix, alpha=alpha).tobytes("png")
    return pngs


def build_icns(pngs: dict[int, bytes]) -> bytes:
    """拼装 .icns 容器。"""
    body = b""
    for tag, size in CHUNKS:
        data = pngs[size]
        body += tag + struct.pack(">I", len(data) + 8) + data
    # 头里的总长度包含头本身 8 字节
    return b"icns" + struct.pack(">I", len(body) + 8) + body


def build_ico(pngs: dict[int, bytes]) -> bytes:
    """写入 ICO 目录，再按目录偏移拼接 32 位 PNG 数据。"""
    offset = ICO_HEADER.size + ICO_ENTRY.size * len(ICO_SIZES)
    entries = []
    for size in ICO_SIZES:
        length = len(pngs[size])
        dimension = size % 256  # ICO 用 0 表示 256 像素。
        entries.append(ICO_ENTRY.pack(dimension, dimension, 0, 0, 1, 32, length, offset))
        offset += length
    return b"".join([
        ICO_HEADER.pack(0, 1, len(entries)),
        *entries,
        *(pngs[size] for size in ICO_SIZES),
    ])


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    svg = Path(argv[1])
    out = Path(argv[2])
    if not svg.is_file():
        print(f"找不到 SVG: {svg}", file=sys.stderr)
        return 1

    is_ico = out.suffix.lower() == ".ico"
    sizes = ICO_SIZES if is_ico else tuple(size for _, size in CHUNKS)
    pngs = render_pngs(svg, sizes, alpha=is_ico)
    blob = build_ico(pngs) if is_ico else build_icns(pngs)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(blob)

    data = out.read_bytes()
    if is_ico:
        assert ICO_HEADER.unpack_from(data) == (0, 1, len(ICO_SIZES))
        *_, length, offset = ICO_ENTRY.unpack_from(
            data, ICO_HEADER.size + ICO_ENTRY.size * (len(ICO_SIZES) - 1)
        )
        total = offset + length
    else:
        assert data[:4] == b"icns", f"magic 不对: {data[:4]!r}"
        total = struct.unpack_from(">I", data, 4)[0]
    assert total == len(data), f"目录总长 {total} 与实际 {len(data)} 不符"
    print(f"[icon] {svg} → {out} ({total / 1024:.0f} KB, {len(pngs)} 种尺寸，校验通过)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
