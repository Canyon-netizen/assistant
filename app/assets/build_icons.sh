#!/bin/bash
# build_icons.sh - 从 SVG 生成各平台图标
# 用法: ./build_icons.sh

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo "=== 图标生成脚本 ==="
echo "工作目录: $SCRIPT_DIR"

# 检查 SVG 文件
if [ ! -f "icon.svg" ]; then
    echo "错误: icon.svg 不存在"
    exit 1
fi

# 检测可用工具
check_tool() {
    command -v "$1" >/dev/null 2>&1
}

echo ""
echo "=== 检查依赖 ==="

# 检查 rsvg-convert
if check_tool rsvg-convert; then
    echo "✓ rsvg-convert 已安装"
    RSVG_AVAILABLE=true
else
    echo "✗ rsvg-convert 未安装 (brew install librsvg)"
    RSVG_AVAILABLE=false
fi

# 检查 inkscape
if check_tool inkscape; then
    echo "✓ inkscape 已安装"
    INKSCAPE_AVAILABLE=true
else
    echo "✗ inkscape 未安装 (brew install inkscape)"
    INKSCAPE_AVAILABLE=false
fi

# 检查 imagemagick
if check_tool convert; then
    echo "✓ ImageMagick 已安装"
    IMAGEMAGICK_AVAILABLE=true
else
    echo "✗ ImageMagick 未安装 (brew install imagemagick)"
    IMAGEMAGICK_AVAILABLE=false
fi

# 检查 Python
if check_tool python3; then
    echo "✓ Python3 已安装"
    PYTHON_AVAILABLE=true

    # 检查 Pillow
    if python3 -c "from PIL import Image" 2>/dev/null; then
        echo "✓ Pillow 已安装"
        PILLOW_AVAILABLE=true
    else
        echo "✗ Pillow 未安装 (pip install pillow)"
        PILLOW_AVAILABLE=false
    fi
else
    echo "✗ Python3 未安装"
    PYTHON_AVAILABLE=false
fi

# 检查 iconutil (macOS)
if check_tool iconutil; then
    echo "✓ iconutil 已安装 (macOS)"
    ICONUTIL_AVAILABLE=true
else
    echo "✗ iconutil 未安装 (仅 macOS 可用)"
    ICONUTIL_AVAILABLE=false
fi

echo ""
echo "=== 生成图标 ==="

# ========== 生成 PNG ==========
echo ""
echo "--- 生成 PNG ---"

if [ "$RSVG_AVAILABLE" = true ]; then
    echo "使用 rsvg-convert 生成 PNG..."
    rsvg-convert -w 512 -h 512 icon.svg -o icon.png
    echo "✓ 生成 icon.png (512x512)"

    # 生成多种尺寸
    for size in 16 32 48 64 128 256; do
        rsvg-convert -w $size -h $size icon.svg -o "icon_${size}.png"
        echo "✓ 生成 icon_${size}.png"
    done
elif [ "$INKSCAPE_AVAILABLE" = true ]; then
    echo "使用 Inkscape 生成 PNG..."
    inkscape icon.svg --export-width=512 --export-height=512 --export-filename=icon.png
    echo "✓ 生成 icon.png"
else
    echo "无法生成 PNG: 请安装 rsvg-convert 或 inkscape"
    echo "  brew install librsvg"
    echo "  或"
    echo "  brew install inkscape"
fi

# ========== 生成 ICO (Windows) ==========
echo ""
echo "--- 生成 ICO ---"

if [ "$PYTHON_AVAILABLE" = true ] && [ "$PILLOW_AVAILABLE" = true ]; then
    echo "使用 Pillow 生成 ICO..."

    python3 << 'PYTHON_SCRIPT'
import os
from PIL import Image

sizes = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
images = []

# 读取 512x512 PNG 作为源
base_img = Image.open('icon.png').convert('RGBA')

for size in sizes:
    img = base_img.resize(size, Image.LANCZOS)
    images.append(img)

# 保存为 ICO
images[0].save(
    'icon.ico',
    format='ICO',
    append_images=images[1:],
    sizes=sizes,
    quality=95
)

print("✓ 生成 icon.ico (多尺寸)")
PYTHON_SCRIPT

elif [ "$IMAGEMAGICK_AVAILABLE" = true ] && [ -f "icon.png" ]; then
    echo "使用 ImageMagick 生成 ICO..."
    convert icon.png -define icon:auto-resize=256,128,64,48,32,16 icon.ico
    echo "✓ 生成 icon.ico"
else
    echo "无法生成 ICO: 请安装 Python3 + Pillow"
    echo "  pip install pillow"
fi

# ========== 生成 ICNS (macOS) ==========
echo ""
echo "--- 生成 ICNS ---"

if [ "$ICONUTIL_AVAILABLE" = true ] && [ "$RSVG_AVAILABLE" = true ]; then
    echo "使用 iconutil 生成 ICNS..."

    # 创建 iconset 目录
    mkdir -p Icon.iconset

    # 生成 1x 图片
    for size in 16 32 64 128 256 512; do
        rsvg-convert -w $size -h $size icon.svg -o "Icon.iconset/icon_${size}x${size}.png"
    done

    # 生成 2x 图片 (@2x)
    for size in 32 64 128 256 512; do
        rsvg-convert -w $((size * 2)) -h $((size * 2)) icon.svg -o "Icon.iconset/icon_${size}x${size}@2x.png"
    done

    # 生成 icns
    iconutil -c icns Icon.iconset -o icon.icns

    # 清理
    rm -rf Icon.iconset

    echo "✓ 生成 icon.icns"

elif [ "$PYTHON_AVAILABLE" = true ] && [ "$PILLOW_AVAILABLE" = true ]; then
    echo "尝试使用 Python 生成 ICNS..."

    # 尝试安装 png2icons
    if ! python3 -c "import png2icons" 2>/dev/null; then
        echo "安装 png2icons..."
        pip install png2icons 2>/dev/null || true
    fi

    if python3 -c "import png2icons" 2>/dev/null; then
        python3 << 'PYTHON_SCRIPT'
import os
try:
    import png2icons
    import cairosvg

    # 生成 1024x1024 PNG
    cairosvg.svg2png(url='icon.svg', write_to='temp_icon.png', output_width=1024, output_height=1024)

    # 转换为 ICNS
    png2icons.create_icns('temp_icon.png', 'icon.icns', allow_alpha=True)

    # 清理
    os.remove('temp_icon.png')

    print("✓ 生成 icon.icns")
except Exception as e:
    print(f"生成 ICNS 失败: {e}")
    print("提示: 在 macOS 上运行可获得最佳结果")
PYTHON_SCRIPT
    else
        echo "无法生成 ICNS: 请在 macOS 上运行此脚本"
        echo "或手动使用 iconutil 命令"
    fi
else
    echo "无法生成 ICNS: 需要 macOS 的 iconutil 工具"
    echo "  此脚本应在 macOS 上运行以生成 .icns 文件"
fi

# ========== 完成 ==========
echo ""
echo "=== 生成完成 ==="
echo ""
echo "生成的文件:"
ls -la icon.* 2>/dev/null || echo "  (部分文件可能生成失败)"
echo ""
echo "多尺寸 PNG:"
ls -la icon_*.png 2>/dev/null || echo "  (多尺寸 PNG 未生成)"
echo ""
echo "提示: 如有失败，请根据上方依赖检查安装相应工具"
