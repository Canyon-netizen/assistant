# ResearchAssistant macOS Packaging Makefile

.PHONY: all clean build dmg sign notarize test install uninstall help

# 应用名**只有一个来源**：Info.plist 的 CFBundleName。
# 原文这里写死 "Assistant"，与 build_app.sh / Info.plist 的 "ResearchAssistant"
# 不一致，导致 `make dmg` 永远找不到 build_app.sh 的产物。
# 三处各写一份字面量必然漂移，现在统一读 Info.plist。
APP_NAME = $(shell /usr/libexec/PlistBuddy -c 'Print :CFBundleName' packaging/macos/Info.plist 2>/dev/null || echo ResearchAssistant)
VERSION ?= 1.0.0
BUILD_DIR = build/mac
DIST_DIR = dist
DMG_NAME = $(APP_NAME)-$(VERSION).dmg

# 默认目标
all: build

# 清理
clean:
	@echo "==> Cleaning build directories..."
	rm -rf $(BUILD_DIR) $(DIST_DIR)/$(APP_NAME).app
	find . -name "*.pyc" -delete
	find . -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true

# 构建应用
build: clean
	@echo "==> Building $(APP_NAME) v$(VERSION)..."
	@bash packaging/macos/build_app.sh

# 构建 DMG
dmg: build
	@echo "==> Creating DMG..."
	@bash packaging/macos/dmg_build.sh

# 代码签名
# ⚠ 原来指向 packaging/macos/codesign.sh —— **该文件不存在**，
# 所以 `make sign` 一直是个死目标。签名逻辑其实在 build_app.sh 末尾
# （ad-hoc：`codesign --force --deep --sign -`）。
# 真正的 Developer ID 签名 + 公证需要证书，属于部署凭据，不在这里编造。
sign:
	@echo "==> 签名由 build_app.sh 完成（ad-hoc）"
	@if [ -d "$(DIST_DIR)/$(APP_NAME).app" ]; then \
		codesign --force --deep --sign - "$(DIST_DIR)/$(APP_NAME).app" && \
		echo "Signed: $(DIST_DIR)/$(APP_NAME).app"; \
	else \
		echo "Error: App not found. Run 'make build' first."; \
		exit 1; \
	fi

# 公证
notarize:
	@echo "==> Notarizing..."
	@bash packaging/macos/notarize.sh

# 完整打包流程（不含签名公证）
package: build dmg
	@echo "==> Package complete: dist/$(DMG_NAME)"
	@ls -lh dist/$(DMG_NAME)

# 测试
test:
	@echo "==> Running tests..."
	cd tests/e1 && python3 -m pytest test_packaging.py -v

# 安装到 /Applications
install:
	@echo "==> Installing to /Applications..."
	@if [ -d "$(DIST_DIR)/$(APP_NAME).app" ]; then \
		cp -R "$(DIST_DIR)/$(APP_NAME).app" /Applications/; \
		echo "Installed to /Applications/$(APP_NAME).app"; \
	else \
		echo "Error: App not found. Run 'make build' first."; \
		exit 1; \
	fi

# 卸载
uninstall:
	@echo "==> Uninstalling..."
	@rm -rf /Applications/$(APP_NAME).app
	@echo "Uninstalled."

# 帮助
help:
	@echo "Assistant macOS Packaging Makefile"
	@echo ""
	@echo "Targets:"
	@echo "  all       - Default: build the app"
	@echo "  clean     - Clean build directories"
	@echo "  build     - Build the app bundle"
	@echo "  dmg       - Create DMG installer"
	@echo "  sign      - Code sign the app"
	@echo "  notarize  - Notarize the DMG"
	@echo "  package   - Full package (build + dmg)"
	@echo "  test      - Run packaging tests"
	@echo "  install   - Install to /Applications"
	@echo "  uninstall - Uninstall from /Applications"
	@echo ""
	@echo "Variables:"
	@echo "  VERSION=1.0.0  - Set version number"
