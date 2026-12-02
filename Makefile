.PHONY: help test test-all test-report test-frontend lint format run coverage clean install dev check

# 单个测试目录的墙钟上限（秒），可用 TEST_TIMEOUT=600 make test 覆盖
TEST_TIMEOUT ?= 900

# 默认目标
help:
	@echo "Available targets:"
	@echo "  make test       - Run all tests"
	@echo "  make test-report - Summarize the last 'make test-all' log (红的数)"
	@echo "  make test-frontend - Run frontend (node) tests in app/frontend/tests/ and tests/e1/"
	@echo "  make lint       - Run linting (if available)"
	@echo "  make format     - Format code (if available)"
	@echo "  make run        - Start the backend server"
	@echo "  make coverage   - Generate coverage report"
	@echo "  make clean      - Clean cache files"
	@echo "  make install    - Install dependencies"
	@echo "  make dev        - Run in development mode"

# 运行测试
# ⚠️ 必须**按目录分进程**跑，不能 `pytest tests/ skills/tests/ ...` 一把梭。
#
# 原因：`tests/test_skill_auto.py` 的 mock_all() 会 patch json.load / yaml.safe_load /
# pathlib.Path.exists / importlib.import_module 等全局对象，而其中 json.load 与
# yaml.safe_load 实测在 m.stop() 之后**仍然是 MagicMock**（Path.exists 能正常还原，
# 所以不是所有目标都这样）。这些泄漏会让后面 skills/tests 的用例集体报错：
#     assert <MagicMock name='loads()...'> == {}
#     Object of type MagicMock is not JSON serializable
# 同一批用例**单独跑是全绿的**（skills/tests 单独跑 869 passed）。
# 一把梭的实测结果：151 failed / 869 errors —— 全是污染，不是真缺陷。
#
# 试过在 conftest 里加 autouse fixture 每个测试后还原原值，能挡住泄漏，
# 但会暴露 41 个新失败 —— 那 41 个用例原本是**靠泄漏的 mock 才"通过"**的
# （Path.exists 被 mock 成 True，skill 于是去开真实文件 → FileNotFoundError → skip；
# 还原后走另一条分支 → AttributeError/ValueError → 不在 except 名单里 → fail）。
# 也就是说 test_skill_auto.py 本身就是坏的，修它属于另一件事。
# 在那之前，分进程跑是唯一能拿到可信数字的办法。
# ⚠ 这里**不再手写目录清单**。
#
# 2026-10-03 实测：原来 `TEST_DIRS` 里的 `tests/` 是**整棵树一个进程**，
# 正是 CLAUDE.md 明说「数字不可信」的那种一把梭；而 CLAUDE.md 里另一份
# 「完整清单」只有 9 项，实测全仓有 62 个 pytest 目录。
# 两份都不对 ⇒ 改为从 tests/TEST_DIRS.txt 读（由 scripts/gen_test_dirs.py 生成）。
#
# ⚠⚠ 2026-10-23：清单里现在装的不只是**目录**，还有 `tests/` **根目录**下的
#   测试文件（13 个、约 1326 条判据）—— 它们此前**从来没被跑过**
#   （实测见 scripts/gen_test_dirs.py 的说明）。
#   ⇒ 所以下面的循环体是「一个**条目**一个进程」，条目可以是目录也可以是文件。
#   ⇒ ⚖ **文件也必须单独一个进程**：`tests/test_skill_auto.py` 的 mock 会泄漏
#     （`m.stop()` 之后 `json.load`/`yaml.safe_load` 仍是 MagicMock）
#     ⇒ 和别的根目录文件放一个进程里跑会互相污染。
#
#   make test-all              按清单全跑，一个条目一个进程
#   make test CORE="tests/app tests/b3"    只跑改动波及的那几个
#
# 新增/删除测试目录（或根目录下的测试文件）后跑 `$(PY) -m scripts.gen_test_dirs`，
# 否则 tests/repo_hygiene/test_test_dirs_are_registered.py 会判红。
TEST_DIRS_FILE = tests/TEST_DIRS.txt

# 回归日志 —— `make test-all` 顺手落在这儿，`make test-report` 再读它。
# ⚠ 为什么要有它：账本里那些「92 条红 / 150 条红」以前是**一次性手测数**，
#   仓里**没有任何工具**能重算 ⇒ ⇒ 现在每次回归都留一份日志 + 一份机器可读的报告
#   ⇒ ⇒ 「红的数」有人能复核了。
# ⚠ `scripts/test_entry_report.py` 读它 ⇒ ⇒ 收集期错误也会**计入红**
#   （pytest 把它们归成 error 而不是 failed ⇒ 只数 failed 的报数偏少）。
TEST_LOG = .runtime/last_test_all.log

# ⚠ 2026-10-03 修：原来这里直接写 `$(PY) -m pytest`。
#   本机 PATH 上的 python3 是**系统的 3.9**，而项目 venv 是 **3.11.15**
#   （dist 里的 .pyc 也是 cpython-311）—— 于是 `make test` 一直在
#   **另一个解释器**上跑测试。证据：它的输出里有一堆
#   `PytestConfigWarning: Unknown config option: timeout`，
#   因为系统 3.9 那个环境没装 pytest-timeout。
#   「跑的是不是同一套依赖」这件事以前没人核过。
#
#   CI 不受影响：那边 setup-python 把矩阵版本装成 python3，且没有 .venv，
#   所以会落到 fallback 分支，行为与原来一致（3.9~3.12 矩阵照常覆盖）。
PY ?= $(shell test -x .venv/bin/python && echo .venv/bin/python || echo python3)

# 单个测试目录的墙钟上限（秒）。超了就杀掉该目录的 pytest，继续跑下一个。
#
# 为什么需要它：pytest-timeout 的两种方式都打不断**硬阻塞在 C 层**的调用。
# thread 方式的定时器线程在目标持有 GIL 时根本拿不到执行机会；
# signal 方式只对 Python 层阻塞有效。实测 tests/ 目录有个用例卡在 18% 不动，
# 两种都没拦住 —— 最后是靠进程级看门狗（SIGALRM）才杀掉的。
#
# macOS 自带没有 coreutils 的 timeout(1)，用 perl 的 alarm + exec 实现等效效果：
#     perl -e 'alarm shift; exec @ARGV' <秒数> <命令...>
RUNNER = perl -e 'alarm shift; exec @ARGV' $(TEST_TIMEOUT)

test: test-all

.PHONY: test-all
test-all:
	@if [ -n "$(CORE)" ]; then \
	  list="$(CORE)"; \
	  partial="--partial"; \
	else \
	  test -f $(TEST_DIRS_FILE) || { \
	    echo "✗ 缺 $(TEST_DIRS_FILE)：先跑 $(PY) -m scripts.gen_test_dirs"; exit 2; }; \
	  list=`grep -v '^[[:space:]]*#' $(TEST_DIRS_FILE)`; \
	  partial=""; \
	fi; \
	test -n "$$list" || { echo "✗ 回归清单读出来是空的"; exit 2; }; \
	mkdir -p .runtime; \
	log=$(TEST_LOG); : > "$$log"; \
	$(PY) -m scripts.tree_fingerprint --snapshot .runtime/tree_before.json; \
	echo "一个条目一个进程：$$list"; \
	rc=0; rr=0; n=0; \
	for d in $$list; do \
	  case "$$d" in ''|'#'*) continue;; esac; \
	  n=`expr $$n + 1`; \
	  printf '\n=== %s ===\n' "$$d" | tee -a "$$log"; \
	  rcf=.runtime/.last_entry_rc; : > "$$rcf"; \
	  ( $(RUNNER) $(PY) -m pytest "$$d" -q -p no:cacheprovider --tb=short; echo "$$?" > "$$rcf" ) 2>&1 | tee -a "$$log"; \
	  r=`cat "$$rcf" 2>/dev/null`; \
	  if [ -z "$$r" ]; then r=1; fi; \
	  [ "$$r" -eq 0 ] || rc=1; \
	done; \
	echo; echo "共跑了 $$n 个条目（目录 + tests/ 根目录下的测试文件）"; \
	$(PY) -m scripts.tree_fingerprint --verify .runtime/tree_before.json || rc=1; \
	$(PY) -m scripts.test_entry_report --log "$$log" --entries-file $(TEST_DIRS_FILE) $$partial || rr=$$?; \
	if [ "$$rr" -eq 2 ]; then \
	  rc=1; \
	  echo "⚠ 报告**看不懂**这次回归（退出码 2）⇒ ⇒ 判红 ⇒ ⇒ 「没跑」不许长得像「跑过了」"; \
	fi; \
	if [ $$rc -eq 0 ]; then echo "✅ 全部通过"; else echo "❌ 有失败条目（见上）"; fi; \
	exit $$rc

# 回归报告 —— 把上一次 `make test-all` 的日志汇成「说真话」的数。
#
# ⚠ 为什么要单独一个目标：
#   「红的数」以前是**一次性手测数**手抄进账本 ⇒ 没人能复核 ⇒ 也没人会发现它漂了。
#   现在每次 `make test-all` 都留一份日志，这个目标把它汇成**机器可读**的数：
#   · **收集期错误计入红**（pytest 把它归成 error 而不是 failed ⇒ 只数 failed 偏少）
#   · 「**一条判据都没跑**」的条目单独列出来
#   · 日志少了条目 / 有清单外的条目 / 看不懂 ⇒ **退出码 2**（≠ 0/1）⇒ 响亮失败
#
# ⚠ 退出码是契约：0 = 无红 · 1 = 有红 · 2 = 看不懂或不是全量。
.PHONY: test-report
test-report:
	@$(PY) -m scripts.test_entry_report --log $(TEST_LOG) --entries-file $(TEST_DIRS_FILE)
# 前端测试（node 直接跑，不是 pytest）
#
# 为什么单独一个目标、而且这次才补上：
#   app/frontend/tests/ 下有 17 个 .test.mjs，它们是 node 脚本，pytest 收不了；
#   而在此之前 **CI 和 Makefile 里一次都没提过 frontend** —— 这 17 个文件
#   （聊天 UI / 引用来源 / 小节导航 / 技能面板 / 工作流状态…）从来没在 CI 跑过，
#   只有人手动敲 `node xxx.test.mjs` 才会跑。写好了却从没人跑，跟没写一样。
#   现在 ci.yml 里 `make test` 之后紧跟一步 `make test-frontend`。
#
# 任何一个文件红都让整步红（rc=1 汇总，最后 exit）。
# 依赖：node >= 16（用到 node: 导入与 ||= 语法）；CI 的 ubuntu-latest 自带 node 20+。
#
# ⚖⚠ 2026-10-21（第十八轮）：node 的位置**只有一个测量点** —— `tests/nodeenv.py`。
#   原来这里硬写 `node "$$f"` ⇒ 在 node 不在默认 PATH 上的机器上（本机就是这样：
#   node 装在 ~/.local/node/bin/node）⇒ 整步**全红**，而且报的是「node 不存在」，
#   跟「判据红」长得一样 ⇒ ⇒ 两种失败分不开。
#   现在改成先问那份规则要 node 的路径 ⇒ 找不到就**明确说「根本没跑」**并 exit 1。
test-frontend:
	@NODE="$$( $(PY) tests/nodeenv.py 2>/dev/null | head -1 )"; \
	if [ -z "$$NODE" ] || [ ! -x "$$NODE" ]; then \
	  echo "❌ 找不到 node ⇒ 这一步**根本没跑** ⇒ 前端这一层**没有证据**"; \
	  echo "⚖ 定位规则只有一份：tests/nodeenv.py"; exit 1; \
	fi; \
	rc=0; n=0; \
	for f in app/frontend/tests/*.test.mjs tests/e1/*.mjs; do \
	  test -f "$$f" || continue; \
	  n=$$((n+1)); \
	  printf '\n=== %s ===\n' "$$f"; \
	  "$$NODE" "$$f" || rc=1; \
	done; \
	if [ $$rc -eq 0 ]; then echo "\n✅ 前端测试全部通过（$$n 个文件）"; \
	else echo "\n❌ 前端测试有失败（见上）"; fi; \
	exit $$rc

# 单目录跑（调试用）
test-one:
	$(RUNNER) $(PY) -m pytest $(DIR) -q -p no:cacheprovider --tb=short

# 运行脚本测试
test-scripts:
	$(PY) -m pytest tests/scripts/ -v

# Lint 闸门
#
# ⚠⚠ 2026-10-22 修：原来写的是 `command - ruff`（**少了一个 `v`**）⇒
#   bash 把 `-` 当成选项终止符、然后去执行一个**名为 `-`** 的命令 ⇒ exit 127
#   ⇒ ⇒ 永远走 `||` 分支 ⇒ ⇒ **即使 ruff 就在 PATH 上**，
#   `make lint` 也只会打印 "ruff not installed, skipping lint" 并 **exit 0**。
#   （已实测：把 `.venv/bin` 放进 PATH 后仍打印「跳过」。）
#   ⇒ 本仓的规矩是「**没检查**」与「**检查了、没有**」在输出里必须长得不一样
#   ⇒ ⇒ 而原版把这两种情况**说得一模一样**（都像是「没事」）⇒ 必须改。
#
# 现在的约定：
#   · 找不到 ruff ⇒ 明确说「**这一层根本没检查**」+ **非零退出**（不许 exit 0）
#   · 找到了      ⇒ `ruff check .`（规则集读仓库根的 `ruff.toml`），退出码透传
#
# ⚖ `ruff.toml` 里只选了「只抓缺陷」的那组规则（E9/F821/F811/F601/F632/F702/F706）
#   ⇒ 这里**不做**任何额外过滤 —— 规则集的唯一真相源是 `ruff.toml`。
lint:
	@if ! command -v ruff >/dev/null 2>&1; then \
	  echo "❌ 找不到 ruff ⇒ **这一层根本没检查过** ⇒ 不等于「通过」"; \
	  echo "⚖ 装它：pip install -r requirements-dev.txt（已声明 ruff>=0.17,<0.18）"; \
	  exit 1; \
	fi; \
	ruff check .

# 代码格式化 (if black is available)
format:
	@command - black >/dev/null 2>&1 && black . || echo "black not installed, skipping format"

# 启动后端
run:
	$(PY) -m app.backend.server

# 启动桌面应用
app:
	$(PY) -m app.app

# 覆盖率报告
coverage:
	$(PY) -m pytest tests/ skills/tests/ memory/tests/ agents/tests/ agents/designer/tests/ agents/bridge/tests/ workflows/tests/ --cov=. --cov-report=html --cov-report=term

# 清理缓存
#
# `rm -rf **/__pycache__` 是无效的：bash 的 globstar **默认关闭**，
# `**/` 实际等价于 `*/`，只清一层 —— skills/arxiv_search.py 那种
# 两层深的 __pycache__ 根本清不掉。
#
# 下面两行 find 才是对的，-prune 必加：没有它，find 会**边删边继续
# 往下走**（rm -rf 刚删掉的目录它还想进去），在深层树上可能死循环。
#
# 2026-10-02 补：还得**剪掉大目录**。本仓实测 4.7GB / 96,428 个文件，
# 其中 .cache 3.1GB / 70,506 个、.venv 291MB / 11,708 个、dist 342MB、
# memory_store 113MB —— 而它们**全是 gitignore 的产物**：
#   · `find . -name '*.pyc' -delete` 会走进 .venv（那 11k 个文件是别人的
#     虚拟环境，删了等于毁掉开发环境）
#   · `-name '__pycache__' -exec rm -rf` 会删掉 dist/ 里那 17 个 ——
#     它们是 PyInstaller 打包产物的一部分
#   · 单纯遍历这 96k 个文件就要 23 秒（实测 tests/scripts/test_makefile.py
#     的 test_make_clean 单条用例就 23.39s）
clean:
	rm -rf .pytest_cache .coverage htmlcov .mypy_cache .ruff_cache
	@find . -type d \( -name '.git' -o -name 'dist' -o -name '.cache' \
		-o -name 'memory_store' -o -name '.venv' -o -name 'venv' \
		-o -name 'node_modules' -o -name '.tox' \) -prune \
		-o -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
	@find . -type d \( -name '.git' -o -name 'dist' -o -name '.cache' \
		-o -name 'memory_store' -o -name '.venv' -o -name 'venv' \
		-o -name 'node_modules' -o -name '.tox' \) -prune \
		-o -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete 2>/dev/null || true

# 安装依赖
install:
	pip install -e .
	pip install -r requirements.txt 2>/dev/null || true

# 开发模式
dev: install test

# 代码检查
check:
	python3 -m py_compile **/*.py 2>/dev/null || true
	@echo "Syntax check complete"
