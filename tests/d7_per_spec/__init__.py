# D7 监控测试按规格测试包
#
# ⚠ 文件命名约定：已实现的规格用 `test_D-0XX-1-<slug>.py`（**以 test_ 开头**），
# 这样 `scripts/gen_test_dirs.py` 认得、该目录才会进 `tests/TEST_DIRS.txt`、
# `make test-all` 才会跑到它。未实现的规格保留 `D-0XX-1-<slug>.py` 占位
# （21 行 class stub，无 `def test_*`，pytest 收集 0 条）。
#
# ⚠ **占位目录不能进回归清单**：pytest 收集 0 条时退出码是 5，
# 而 `Makefile:92` 是 `pytest "$$d" ... || rc=1` ⇒ 空目录会让 `make test-all` 判失败。
#
# ✅ 本目录 D-061~D-070 十个规格已实现（真测试），文件已改名为 test_D-*.py。
