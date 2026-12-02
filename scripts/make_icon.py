#!/usr/bin/env python3
"""scripts/make_icon.py — 从 SVG 或 PNG 生成 macOS .icns 或 Windows .ico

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
    python scripts/make_icon.py <input.svg|input.png> <output.icns|output.ico>
"""
from __future__ import annotations

import io
import struct
import sys
from pathlib import Path

import pymupdf

try:
    from PIL import Image
except ImportError:
    Image = None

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
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
TRANSLUCENT_ALPHA = bytes(range(128))


def prefer_png(source: Path) -> Path:
    if source.suffix.lower() == ".svg":
        sibling = source.with_suffix(".png")
        if sibling.is_file():
            with sibling.open("rb") as file:
                if file.read(len(PNG_MAGIC)) == PNG_MAGIC:
                    return sibling
    return source


def render_square(page: pymupdf.Page, size: int) -> pymupdf.Pixmap:
    matrix = pymupdf.Matrix(size / page.rect.width, size / page.rect.height)
    return page.get_pixmap(matrix=matrix, alpha=True)


def windows_canvas(bounds: tuple[int, int, int, int]) -> tuple[int, int, int]:
    """返回实色区域居中后的画布原点和边长，每侧留约 4% 透明边。"""
    left, top, right, bottom = bounds
    extent = max(right - left, bottom - top)
    side = extent + 2 * round(extent * 0.04)
    return (left + right - side) // 2, (top + bottom - side) // 2, side


def render_with_pillow(source: Path, sizes: tuple[int, ...], *, is_ico: bool) -> dict[int, bytes]:
    raster: Path | io.BytesIO = source
    if source.suffix.lower() == ".svg":
        with pymupdf.open(source) as doc:
            raster = io.BytesIO(render_square(doc[0], 1024).tobytes("png"))
    with Image.open(raster) as image:
        master = image.convert("RGBA")
    if is_ico:
        bounds = master.getchannel("A").point(lambda alpha: 255 if alpha >= 128 else 0).getbbox()
        bounds = bounds or (0, 0, *master.size)
        left, top, side = windows_canvas(bounds)
        canvas = Image.new("RGBA", (side, side))
        canvas.paste(master.crop(bounds), (bounds[0] - left, bounds[1] - top))
        master = canvas

    pngs = {}
    for size in sizes:
        scaled = master.resize((size, size), Image.Resampling.LANCZOS)
        with io.BytesIO() as output:
            scaled.save(output, format="PNG")
            pngs[size] = output.getvalue()
    return pngs


def pixmap_solid_bounds(pixmap: pymupdf.Pixmap) -> tuple[int, int, int, int]:
    """PyMuPDF 路径按行找 alpha ≥ 128 的首尾像素。"""
    alpha = pixmap.samples[pixmap.n - 1::pixmap.n]
    left, top, right, bottom = pixmap.width, pixmap.height, 0, 0
    for y in range(pixmap.height):
        row = alpha[y * pixmap.width:(y + 1) * pixmap.width]
        solid = row.lstrip(TRANSLUCENT_ALPHA)
        if solid:
            left = min(left, pixmap.width - len(solid))
            right = max(right, len(row.rstrip(TRANSLUCENT_ALPHA)))
            top = min(top, y)
            bottom = y + 1
    return (left, top, right, bottom) if bottom else tuple(pixmap.irect)


def render_with_pymupdf(source: Path, sizes: tuple[int, ...], *, is_ico: bool) -> dict[int, bytes]:
    with pymupdf.open(source) as doc:
        if not is_ico:
            return {size: render_square(doc[0], size).tobytes("png") for size in sizes}
        if source.suffix.lower() == ".svg":
            master = render_square(doc[0], 1024)
        else:
            master = doc[0].get_pixmap(alpha=True)

    bounds = pixmap_solid_bounds(master)
    left, top, side = windows_canvas(bounds)
    canvas = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(left, top, left + side, top + side), True)
    canvas.clear_with()
    canvas.copy(master, pymupdf.IRect(bounds))
    with pymupdf.open(stream=canvas.tobytes("png"), filetype="png") as doc:
        return {size: render_square(doc[0], size).tobytes("png") for size in sizes}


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
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    if len(argv) != 3:
        print(__doc__)
        return 2
    source = Path(argv[1])
    out = Path(argv[2])
    if source.suffix.lower() not in {".svg", ".png"} or out.suffix.lower() not in {".icns", ".ico"}:
        print(__doc__, file=sys.stderr)
        return 2
    if not source.is_file():
        print(f"找不到图标源文件: {source}", file=sys.stderr)
        return 1

    source = prefer_png(source)
    is_ico = out.suffix.lower() == ".ico"
    sizes = ICO_SIZES if is_ico else tuple(dict.fromkeys(size for _, size in CHUNKS))
    render = render_with_pillow if Image is not None else render_with_pymupdf
    pngs = render(source, sizes, is_ico=is_ico)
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
    print(f"[icon] {source} → {out} ({total / 1024:.0f} KB, {len(pngs)} 种尺寸，校验通过)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
