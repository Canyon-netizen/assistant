"""
守卫：入库的 .app 产物必须与当前源码一致。

背景（2026-10-03 实测）
------------------------
`dist/ResearchAssistant.app` 是在 commit `61aeff3` 构建并入库的，
之后我又修了 8 个前端缺陷（chat.js / papers.js / onboarding.js /
health.js / model-manager.js / proactive-client.js / cursor.css）。
**产物没有跟着重建。**

实测那个入库的产物里：

    chat.js 里 longFacts（把记忆条数当「已索引文档」那个 bug）出现 2 次
    chat.js 里 /api/papers/stats（修好之后的正确实现）出现 0 次

⇒ 谁下载这个 .app，谁拿到的就是**修复前**的版本：
侧栏写着「已索引文档 6」而库里 837 篇、点「全部 66 个 ▾」必炸、
从引用点进论文再返回会被告知「后端响应看不懂」。

这属于「产物在磁盘上 ≠ 交付物里有」——提交那一刻两边是一致的，
之后源码单方面演进，产物悄悄烂掉，**没有任何测试会红**。

所以本文件把「入库产物 == 当前源码」钉住。

⚠️ 本文件**不测**产物能不能跑起来（那要真机），只测两边**逐字节一致**。
"""

import filecmp
import json
import os
import plistlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.write_source_manifest import (  # noqa: E402
    MANIFEST_NAME,
    compute_manifest,
)

PROJECT_ROOT = Path(__file__).parent.parent.parent


def _plist_value(key):
    with (PROJECT_ROOT / "packaging/macos/Info.plist").open("rb") as stream:
        return plistlib.load(stream)[key]


APP = Path(os.environ.get("ASSISTANT_RELEASE_APP_PATH") or PROJECT_ROOT / "dist" / f"{_plist_value('CFBundleName')}.app")
FRONT = PROJECT_ROOT / "app" / "frontend"
# PyInstaller 把 datas 摊平到 Contents/Resources 下
ARTIFACT_FRONT = APP / "Contents" / "Resources" / "app" / "frontend"
MANIFEST_PATH = APP / "Contents" / "Resources" / MANIFEST_NAME

# 本轮修过、且必须与产物一致的静态资源。
# 刻意**列名**而不是整目录对比：产物里还有 __pycache__ 等
# 源目录没有的东西，列名才能把「漏拷贝」和「多拷贝」分开报。
MUST_MATCH = [
    "js/chat.js",
    "js/papers.js",
    "js/onboarding.js",
    "js/health.js",
    "js/model-manager.js",
    "js/proactive-client.js",
    "js/settings.js",
    "js/assembler.js",
    "css/cursor.css",
    "css/papers.css",
    "index.html",
]


@pytest.fixture(autouse=True)
def _require_artifact():
    if not APP.exists():
        if os.environ.get("ASSISTANT_RELEASE_APP_PATH"):
            pytest.fail(f"指定产物不存在: {APP}")
        pytest.skip(f"没有入库产物 {APP}，跳过一致性校验")


def test_产物存在():
    assert APP.exists(), f"{APP} 不存在"


@pytest.mark.parametrize("rel", MUST_MATCH)
def test_入库产物与源码逐字节一致(rel):
    """产物里的每个前端静态资源都必须与源码一模一样。

    不一致 = 你下载到的 .app 里是**旧代码**，源码里的修复一个都没进去。
    """
    src = FRONT / rel
    art = ARTIFACT_FRONT / rel

    assert src.exists(), f"源码不存在: {src}"
    assert art.exists(), (
        f"产物里缺 {rel} —— PyInstaller 没把它打进 datas"
    )
    assert filecmp.cmp(src, art, shallow=False), (
        f"{rel} 与入库产物不一致：\n"
        f"  源码 {src}\n"
        f"  产物 {art}\n"
        f"⇒ 产物是**旧的**。重建：./packaging/macos/build_app.sh --clean\n"
        f"  然后必须过闸门：python3 scripts/release/check_release_artifact.py"
    )


def test_产物不含修复前的那处已知坏实现():
    """定点检查：把「已索引文档」算成记忆条数的那段必须不在产物里。

    这条比逐字节对比更耐人寻味 —— 逐字节对比会在**任何**源码改动后报红，
    而这条只在那处 bug 回来时报红。作为对照，两者一起留着。
    """
    art = ARTIFACT_FRONT / "js/chat.js"
    if not art.exists():
        pytest.skip("产物里没有 chat.js")
    text = art.read_text(encoding="utf-8")
    assert "longFacts" not in text, (
        "产物里的 chat.js 还在用 long.facts + mid.notes 算「已索引文档」，"
        "那是修复前的实现（真库 837 篇会显示成 6）"
    )
    assert "api/papers/stats" in text, (
        "产物里的 chat.js 没有读 /api/papers/stats —— 修复不在产物里"
    )


# ══════════════════════════════════════════════════════════════════
# 后端那一半：源码指纹
# ══════════════════════════════════════════════════════════════════
#
# 上面那些逐字节比对只能看**前端**。原因（父会话实测）：
#   产物 Contents/Resources/app/ 下只有 frontend / assets / i18n /
#   shortcuts / windows / accessibility / integration / onboarding /
#   skills 这些**数据目录**，一个后端 .py 都没有 ——
#   `app/backend/*.py`、`core/`、`indexer/`、`agents/` 全被 PyInstaller
#   **编译进 PYZ 归档**。
#
# ⇒ 改后端源码，这个守卫**一声不响**。本会话就踩到：
#   `proactive_api.py`（周报返回编造数字那笔）提交后，
#   产物里跑的仍是修复前的逻辑。
#
# 特征串方案走过，**走不通**（否定结论，别再试）：搜新代码独有的字面量
# （`data_available` / `不认识的命令行参数`），重建前后在
# `Contents/MacOS/ResearchAssistant` 里**都**搜不到 —— PYZ 是 zlib 压缩的。
#
# 所以构建时（build_app.sh 第 6 步）写一份源码 sha256 清单进产物，
# 这里重算比对。任何源码改了没重建 ⇒ 红。
#
# ⚠️ 这个清单**不是密码学证明**：它由构建脚本自己写入，
#    手改它能让守卫变绿。它防的是「忘了重建」这个高频真实失效，
#    不是防恶意篡改。前端那半边另有逐字节真比对。

def test_产物里带着源码指纹清单():
    assert MANIFEST_PATH.exists(), (
        f"产物里没有 {MANIFEST_NAME} —— build_app.sh 的第 6 步没跑，"
        f"后端改动的守卫等于没有。重建：./packaging/macos/build_app.sh --clean"
    )
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and data, "指纹清单是空的"
    # 至少得覆盖到后端那几个真出过事的模块，否则清单形同虚设
    for must in ("app/backend/server.py", "app/backend/onboarding.py",
                 "app/backend/chat.py", "app/backend/proactive_api.py",
                 "app/frontend/js/papers.js"):
        assert must in data, f"指纹清单没覆盖 {must}"


def test_源码指纹与产物一致():
    """任一源码改动而没重建 ⇒ 这里红。"""
    shipped = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    current = compute_manifest(PROJECT_ROOT)

    changed = sorted(k for k in current
                     if k in shipped and shipped[k] != current[k])
    assert not changed, (
        "这些源码变了，但入库产物还是旧的（重建后用户下载到的 .app "
        "里跑的是修复前的代码）：\n"
        + "\n".join(f"  {k}" for k in changed[:30])
        + (f"\n  …共 {len(changed)} 个" if len(changed) > 30 else "")
        + "\n重建：./packaging/macos/build_app.sh --clean"
    )

    added = sorted(set(current) - set(shipped))
    assert not added, (
        "这些源码文件是产物构建之后**新增**的：\n"
        + "\n".join(f"  {k}" for k in added[:30])
        + "\n新增文件同样没进产物 ⇒ 那部分功能在 .app 里不存在。"
    )


def test_指纹算法没退化成空壳():
    """负控：清单不能是「所有文件同一个摘要」这种恒真的写法。

    原来这一条用「不同摘要占比 > 99%」当判据，**实测 98.85% 就红** ——
    仓库里有 18 个内容相同的文件（重复的 LICENSE、几个空 __init__.py），
    比例判据把「本来就有重复」误当成「算法坏了」。

    换成直接比对：挑几个**一定不同**的文件，摘要必须两两不同。
    这才是「摘要真的按内容算」的判据，不受仓库里有多少重复文件影响。
    """
    shipped = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert all(len(v) == 64 for v in shipped.values()), "摘要长度不是 64（不是 sha256）"

    must_differ = [
        "app/backend/server.py",
        "app/backend/chat.py",
        "app/frontend/js/papers.js",
        "app/frontend/js/chat.js",
        "app/frontend/index.html",
    ]
    for k in must_differ:
        assert k in shipped, f"清单里没有 {k}"
    digests = [shipped[k] for k in must_differ]
    assert len(set(digests)) == len(digests), (
        f"这 {len(digests)} 个**内容不同**的文件拿到了相同摘要 "
        f"{digests} ⇒ 指纹没按内容算，守卫恒真"
    )
