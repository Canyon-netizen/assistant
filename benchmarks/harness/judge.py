"""LLM 判分器（与生成器隔离的独立 prompt）。

原则：
- judge prompt 独立于被测模型使用的任何 prompt
- 输出必须可解析（分数 0/0.5/1.0 + 理由）
- 无 LLM 时上层会退化为关键词覆盖打分

## 判分器去哪儿找模型（2026-10-06 补的第三档）

原来只认环境变量，兜底打 ``http://localhost:11434/v1``。而**用户在 GUI 里
配好的模型写的是应用自己的 ``config.json``，判分器从不去看** ——
于是「模型明明配好了、/chat 也能正常对话」，判分器却连一个都够不着，
每道题都记 ``judge_unavailable``。

这不是模型问题，是**找错了地方**。2026-10-01 那份 50 题基线就是这么废掉的：
20 道 paper 题 judge 全挂、全部以 ``score=0.0`` 落盘，
头条照样打「平均分 83.3%· 有效 30/50」，而真实情况是 40% 的题**根本没测**。
`benchmarks/results/README.md` 写明「要一份可用的基线，只有一条路：修好判分链路后重跑」。

现在按**四档**找，顺序即优先级，且每一档都要能自报出处：

==============  ==========================================  ==========
档位``tier``    来源                                        用途
==============  ==========================================  ==========
``judge_env``   ``JUDGE_BASE_URL`` / ``JUDGE_MODEL``       显式指定（可复现）
``llm_env``     ``LLM_BASE_URL`` / ``LLM_MODEL``           跟被测模型同源
``app_config``  ``<data_root>/config.json`` 的 ``llm.*``   **GUI 配好的模型**
``ollama_default``  固定兜底 11434 + ``qwen3:8b``          没配时的最后退路
==============  ==========================================  ==========

⚠ 兜底档**大概率是不通的**（用户根本没装 ollama）。
  原来这种情况静默退回 ``-1``，读的人只看到「判分成功率 0%」，
  查不出是「judge 在乱判」还是「压根没配模型」。
  ⇒ ``last_failure_reason()`` 会把原因分成三类，见下。
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional
import logging
logger = logging.getLogger(__name__)

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

JUDGE_PROMPT = """你是一个严格的技术评分员。根据参考答案评估候选回答。

评分标准：
- 1.0：核心知识点全部覆盖，表述准确
- 0.5：覆盖主要知识点但有遗漏或小错误
- 0.0：重大错误、关键知识点缺失、或答非所问

问题：{question}
参考答案：{reference}
候选回答：{answer}

只输出 JSON（不要其他内容）：{{"score": 0.0|0.5|1.0, "reason": "<20字内理由>"}}"""

#: 四档来源，按优先级排列。``None`` 表示这一档没配上。
_TIERS = ("judge_env", "llm_env", "app_config", "ollama_default")

_last_failure: str = ""


def last_failure_reason() -> str:
    """上一次判分失败的原因（空串 = 还没失败过）。

    ⚠ 分三类，因为三者的**下一步动作完全不同**：

    ``no_endpoint``   压根没配到模型 —— 去设置里配，或 export ``JUDGE_BASE_URL``
    ``call_failed``  配了但连不上/报错 —— 查网络、key、模型名
    ``unparseable``  连上了但输出不是合法 JSON —— 查 judge prompt 或模型指令遵循

    原来这三者**全部**塌成 ``-1``，读的人拿到「判分成功率 0%」却不知道该查哪。
    """
    return _last_failure


def _app_config_llm() -> Dict[str, str]:
    """读应用自己的配置（GUI 配好的那一份）。

    ⚠⚠ **成功与失败必须返回同一个形状**（三个键，失败时是空串）。
      原来失败时 ``return {}``，而下游 ``cfg["base_url"]`` 直接 KeyError ——
      整条解析链在「读不到配置」时抛异常，而不是优雅退到下一档。
      而这一支**只在测试环境触发**（pytest 把 ``ASSISTANT_DATA_DIR`` 指向
      沙箱，沙箱里没有 config.json；真机有配置，永远走不到），
      所以它能一路绿灯跑到今天。

    ⚠ 走 ``core.paths.data_root()`` 而不是拼 ``<项目根>/memory_store``：
      打包成 .app 之后配置在 ``~/Library/Application Support/...``，
      拼项目根会**永远读不到**（而开发态两者恰好一样，测不出来）。
    """
    empty = {"base_url": "", "api_key": "", "model": ""}
    try:
        from core.paths import data_root
        path = Path(data_root()) / "config.json"
        if not path.is_file():
            return empty
        data = json.loads(path.read_text(encoding="utf-8"))
        llm = (data.get("llm") or {}) if isinstance(data, dict) else {}
        return {
            "base_url": str(llm.get("llm_base_url") or "").strip(),
            "api_key": str(llm.get("llm_api_key") or "").strip(),
            "model": str(llm.get("llm_model") or "").strip(),
        }
    except Exception:
        # 读不到配置不是致命的 —— 退到下一档。
        # ⚠ 必须 return empty 而不是 {}（见上面那条警告）。
        return empty


def resolve_judge_endpoint() -> Dict[str, Any]:
    """按四档优先级解析判分器该连哪儿。

    返回 ``{tier, base_url, model, api_key, detail}``。
    ``detail`` 是**给人看**的一句话，写清这一档为什么被选中/被跳过。
    """
    env_j = {
        "base_url": (os.environ.get("JUDGE_BASE_URL") or "").strip(),
        "model": (os.environ.get("JUDGE_MODEL") or "").strip(),
        "api_key": (os.environ.get("JUDGE_API_KEY") or "").strip(),
    }
    if env_j["base_url"]:
        return dict(tier="judge_env", detail="JUDGE_BASE_URL 环境变量（显式指定）", **env_j)

    env_l = {
        "base_url": (os.environ.get("LLM_BASE_URL") or "").strip(),
        "model": (os.environ.get("LLM_MODEL") or "").strip(),
        "api_key": (os.environ.get("LLM_API_KEY") or "").strip(),
    }
    if env_l["base_url"]:
        return dict(tier="llm_env", detail="LLM_BASE_URL 环境变量（跟被测模型同源）", **env_l)

    cfg = _app_config_llm()
    if cfg["base_url"] and cfg["model"]:
        return dict(tier="app_config", detail="应用设置里配好的模型（config.json）", **cfg)

    return {
        "tier": "ollama_default",
        "base_url": "http://localhost:11434/v1",
        "model": os.environ.get("JUDGE_MODEL") or "qwen3:8b",
        "api_key": "ollama",
        "detail": "⚠ 兜底档：没找到任何已配置的模型，"
                  "默认打本地 ollama:11434 —— 大概率不通",
    }


def judge_identity() -> str:
    """判分器是谁 —— **可安全落进评测产物**的一行身份。

    ⚠⚠ 为什么必须有它：**同一个模型自评自判有系统性偏好偏差**。
      本仓库默认就是这种情况（被测与判分都是应用里配的那个模型），
      基线读起来会比真实水平偏高。产物里不写这一行，
      读的人就会把「自评分」当成「客观分」——
      这是比分数偏高更严重的问题：**结论的可靠性被隐藏了**。

    ⚠ **绝不返回 api_key**：评测产物是要进 git 的。
      只记档位 + 模型名 + base_url 的 host 部分。
    """
    ep = resolve_judge_endpoint()
    host = ""
    try:
        host = ep["base_url"].split("/")[2] if "//" in ep["base_url"] else ""
    except Exception:
        host = ""
    return f"{ep['model']}@{host or ep['base_url']} via {ep['tier']}"


_llm_client = None


def _get_client():

    """惰性获取 LLM 客户端（四档解析见模块 docstring）。"""
    global _llm_client
    if _llm_client is not None:
        return _llm_client
    ep = resolve_judge_endpoint()
    try:
        from skills.router import LLMClient
        _llm_client = LLMClient(base_url=ep["base_url"],
                                api_key=ep["api_key"] or "ollama",
                                model=ep["model"])
    except Exception:
        _llm_client = False
    return _llm_client


def llm_judge(question: str, reference: str, answer: str) -> float:
    """返回 0.0 / 0.5 / 1.0。任何异常返回 -1 表示判分失败（上层分辨）。

    ⚠ 返回值契约**没变**（仍是 -1 表示失败）——
      改它会打破 runner / scorer / gate 三处的 `score < 0` 判据。
      失败原因的细分走 ``last_failure_reason()``，不动返回类型。
    """
    global _last_failure
    _last_failure = ""
    client = _get_client()
    if not client:
        _last_failure = "no_endpoint"
        return -1.0
    template = JUDGE_PROMPT
    try:
        from prompts import get_prompt
        template = get_prompt("judge.judge").template
    except Exception as _exc:
        logger.debug("Ignored error in benchmarks/harness/judge.py:210: %s", _exc)
    prompt = template.format(
        question=question[:800], reference=reference[:1200], answer=answer[:2000])
    try:
        try:
            out = client.chat(system="You are a strict technical grader.",
                              user=prompt)
        except TypeError:
            out = client.chat(prompt)
        m = re.search(r'"score"\s*:\s*([01](?:\.\d+)?)', str(out))
        if m:
            return float(m.group(1))
        # ⚠ 连上了但输出不是合法 JSON —— 与「连不上」是**两件事**，
        #   下一步动作也不同（前者查指令遵循，后者查网络/配置）。
        _last_failure = "unparseable"
        return -1.0
    except Exception as e:
        _last_failure = f"call_failed: {type(e).__name__}"
        return -1.0
