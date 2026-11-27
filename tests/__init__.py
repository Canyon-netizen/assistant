"""让 tests/ 本身成为一个包 —— **这个空文件不能删**。

为什么需要它
------------
pytest 默认用 ``prepend`` 导入模式：它从测试文件所在目录**逐级向上**找
``__init__.py``，把**第一个没有 ``__init__.py`` 的目录**插到 ``sys.path[0]``，
并以该目录为基准给测试模块命名。

本仓库里 ``tests/`` 下面有 7 个目录和仓库根的**同名生产包**：

    tests/app/       <->  app/
    tests/benchmarks/ <->  benchmarks/
    tests/db/        <->  db/
    tests/indexer/   <->  indexer/
    tests/scripts/   <->  scripts/
    tests/skills/    <->  skills/
    tests/workflows/ <->  workflows/

这些子目录**各自都有** ``__init__.py``（已入库），但父目录 ``tests/`` 原本没有。
于是基准目录被算成 ``tests/``，``sys.path[0]`` 变成 ``.../assistant/tests``，
**排在仓库根之前**。结果：测试里一句普通的 ``from skills.router import ...``
会先命中 ``tests/skills/``，而不是真的 ``skills/`` 包。

实测（把本文件移走后再跑）::

    $ python3 -m pytest tests/app -q --co
    ModuleNotFoundError: No module named 'skills.router'
    ModuleNotFoundError: No module named 'indexer.search'
    ModuleNotFoundError: No module named 'workflows.auto_route'
    ImportError: cannot import name 'chat' from 'app.backend'
    ... 共 24 个文件收集失败（Interrupted: 24 errors during collection）

有了本文件，向上查找会一直走到仓库根，基准目录变成仓库根，
``sys.path[0]`` 也就是仓库根，遮蔽消失，全部测试模块被命名为 ``tests.*``。

**为什么这是个必须入库的修复**
------------------------------
本文件曾经一直是「本地有、git 里没有」的状态。
未跟踪文件 == 全新 clone 的状态，所以**任何人的全新 clone 都会在收集阶段直接失败**
（``tests/app`` 整目录不可用），而本地因为有这个文件一直是绿的 ——
典型的「本地能跑、CI/同事那边全红」。

守卫测试：``tests/repo_hygiene/test_tests_package_init.py``
它同时钉住文件存在、钉住机制、并带一条负控证明这个守卫真的承重。
"""
