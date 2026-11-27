"""prompts 注册表测试：加载 / 渲染 / 快照防漂移（G-012）。"""
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from prompts import get_prompt, list_all

SNAP_DIR = _ROOT / "tests" / "snapshots" / "prompts"


def test_list_all_nonempty():
    keys = list_all()
    assert "router.intent_route" in keys
    assert "judge.judge" in keys
    assert "designer.proposals" in keys
    assert "feedback.score_proposal" in keys


def test_get_and_render_router():
    p = get_prompt("router.intent_route")
    text = p.render(skills_description="- arxiv_search: 搜论文",
                    user_query="帮我找 transformer 论文")
    assert "arxiv_search" in text
    assert "帮我找 transformer 论文" in text
    assert '"selected_skill"' in text          # {{ }} 转义为字面花括号


def test_render_numeric_var():
    p = get_prompt("designer.proposals")
    text = p.render(n=4, user_request="复现一篇论文")
    assert "4 个不同的提案" in text
    assert "复现一篇论文" in text


def test_unknown_key_raises():
    with pytest.raises(KeyError):
        get_prompt("router.not_exist")


def test_metadata_present():
    for key in list_all():
        p = get_prompt(key)
        assert p.version.startswith("v")
        assert p.model_family
        assert len(p.digest()) == 12


@pytest.mark.parametrize("key", list_all())
def test_snapshot(key):
    """prompt 变更必须显式：digest 变化 → 测试失败 → 人工确认后更新快照。"""
    p = get_prompt(key)
    snap_file = SNAP_DIR / ("%s.json" % key.replace(".", "_"))
    current = {"version": p.version, "digest": p.digest()}
    if not snap_file.exists():
        SNAP_DIR.mkdir(parents=True, exist_ok=True)
        snap_file.write_text(json.dumps(current, ensure_ascii=False, indent=2))
        pytest.skip("首次生成快照: %s" % key)
    baseline = json.loads(snap_file.read_text())
    assert current == baseline, (
        "prompt %s 已变更（%s → %s）。确认改动后更新快照文件 %s"
        % (key, baseline.get("digest"), current["digest"], snap_file))


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))
