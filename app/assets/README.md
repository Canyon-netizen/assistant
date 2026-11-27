# 图标资源说明

## 设计意图

本图标用于「AI 助手」应用，旨在传达"AI + 知识检索"的核心功能。

### 视觉元素

| 元素 | 含义 |
|------|------|
| 放大镜 | 搜索/查询功能 |
| 书本 | 知识库/文档 |
| AI 文字 | 强调 AI 能力 |
| 星星 (Spark) | AI 智能/灵感 |

### 配色方案

- 背景色：`#0f1419` (深炭黑)
- 主色调：`#4a9eff` (明亮蓝)
- 风格：单色简约，深色背景适配

### 设计原则

1. **简洁可识别** — 放大镜+书本组合直观表达"搜索知识库"
2. **单色风格** — 仅使用蓝色 (#4a9eff) 和深色背景，适配各种场景
3. **多尺寸适配** — 简化线条确保在 favicon (16x16) 尺寸也清晰

---

## 各平台图标文件

| 平台 | 推荐格式 | 说明 |
|------|----------|------|
| macOS | `.icns` | 需要 16x16, 32x32, 128x128, 256x256, 512x512, 1024x1024 |
| Windows | `.ico` | 包含多尺寸 (16/32/48/64/128/256) |
| Linux | `.png` | 至少 512x512，推荐多种尺寸 |

### 文件清单

```
assets/
├── icon.svg      # 源文件，所有平台的根本
├── icon.png      # 512x512 PNG (从 SVG 生成)
├── icon.ico      # Windows ICO (从 PNG 生成)
├── icon.icns     # macOS ICNS (从 SVG 生成，生成脚本会创建)
├── README.md     # 本文件
└── build_icons.sh # 生成脚本
```

---

## 从 SVG 生成各平台图标

### 准备工作

```bash
# 安装依赖工具 (macOS)
brew install rsvg-convert imagemagick

# 或使用 pip 安装 Python 依赖
pip install pillow cairosvg
```

### 生成命令

#### 1. 生成 PNG

```bash
# 使用 rsvg-convert (推荐)
rsvg-convert -w 512 -h 512 icon.svg -o icon.png

# 使用 Inkscape
inkscape icon.svg --export-width=512 --export-height=512 --export-filename=icon.png

# 使用 cairosvg (Python)
python -c "import cairosvg; cairosvg.svg2png(url='icon.svg', write_to='icon.png', output_width=512, output_height=512)"
```

#### 2. 生成 ICO (Windows)

```bash
# 方法1: 使用 Python Pillow
python3 << 'EOF'
from PIL import Image
sizes = [(16,16), (32,32), (48,48), (64,64), (128,128), (256,256)]
images = []
for size in sizes:
    img = Image.new('RGBA', size, (0,0,0,0))
    # 这里需要先有 PNG 文件
    img = Image.open('icon.png').resize(size, Image.LANCZOS)
    images.append(img)
images[0].save('icon.ico', format='ICO', append_images=images[1:], sizes=sizes)
EOF

# 方法2: 使用 ImageMagick
convert icon.png -define icon:auto-resize=256,128,64,48,32,16 icon.ico
```

#### 3. 生成 ICNS (macOS)

```bash
# 方法1: 使用 sips + iconutil (macOS 原生)
# 创建 iconset 目录
mkdir -p Icon.iconset
for size in 16 32 64 128 256 512 1024; do
  rsvg-convert -w $size -h $size icon.svg -o "Icon.iconset/icon_${size}x${size}.png"
done
# 2x 版本
for size in 32 64 128 256 512; do
  rsvg-convert -w $((size*2)) -h $((size*2)) icon.svg -o "Icon.iconset/icon_${size}x${size}@2x.png"
done
iconutil -c icns Icon.iconset -o icon.icns
rm -rf Icon.iconset

# 方法2: 使用 Python
pip install png2icons
python3 << 'EOF'
import png2icons
import cairosvg
import io
cairosvg.svg2png(url='icon.svg', write_to='temp.png', output_width=1024, output_height=1024)
png2icons.create_icns('temp.png', 'icon.icns', allow_alpha=True)
import os
os.remove('temp.png')
EOF
```

#### 4. Linux (PNG)

```bash
# 只需生成大尺寸 PNG
rsvg-convert -w 512 -h 512 icon.svg -o icon.png

# 或生成多种尺寸
for size in 16 32 48 64 128 256 512; do
  rsvg-convert -w $size -h $size icon.svg -o "icon_${size}.png"
done
```

---

## 快速运行生成脚本

项目已提供 `build_icons.sh` 脚本，一键生成所有格式：

```bash
cd app/assets
chmod +x build_icons.sh
./build_icons.sh
```

脚本会自动检测依赖并生成：
- `icon.png` (512x512)
- `icon.ico` (多尺寸)
- `icon.icns` (macOS)
