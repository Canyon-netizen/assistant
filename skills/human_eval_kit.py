"""生成人工盲评包，保留原始统计并单独报告质控后的结果。"""
from __future__ import annotations

import json
import math
import random
import re
import secrets
from collections import Counter, defaultdict

from skills._research_habits import decode, digest, dispatch, entries, integer, text, table

SKILL_NAME = "human_eval_kit"
SKILL_VERSION = "1.0.0"

_DEFAULT_CRITERIA = (
    ("整体质量 / Overall Quality", "能否按题目要求直接使用？"),
    ("结构忠实度 / Structural Fidelity", "主体、布局与关系是否保留？"),
    ("视觉与语义一致性 / Visual-Semantic Consistency", "画面内容是否与要求相符？"),
)
_PRIVATE_MARKER = re.compile(
    r"""(?<![^\W_])["']?(?:expected[_ -]choice|answer|(?:is[_ -])?attention[_ -]check)["']?"""
    r"""(?:\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^\s,，;；)\]}]+)|(?![^\W_]))""",
    re.I,
)


def _redactor(methods):
    # 下划线和连字符可分隔标识符中的短方法名。
    patterns = []
    for name in sorted(methods, key=lambda name: (-len(name), name)):
        escaped = re.escape(name)
        patterns.append(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])" if len(name) <= 2 else escaped)
    method_pattern = re.compile("|".join(patterns), re.I)

    def redact(value):
        return method_pattern.sub("[方法]", _PRIVATE_MARKER.sub("", value)).strip()

    return redact


def _criteria(values, redact):
    result = []
    for value in entries(values):
        data = value if isinstance(value, dict) else {"name": value}
        name = text(data.get("name") or data.get("label") or data.get("title"))
        if name:
            result.append({"name": redact(name),
                           "anchor": redact(text(data.get("anchor") or data.get("description")))})
    return result or [{"name": redact(name), "anchor": redact(anchor)} for name, anchor in _DEFAULT_CRITERIA]


def _source_ref(item, method, index):
    refs = item.get("refs") or item.get("outputs")
    if isinstance(refs, dict):
        return refs.get(method)
    if isinstance(refs, (tuple, list)):
        return refs[index] if index < len(refs) else None
    return item.get(method) or (item.get("option_a_ref") if index == 0
                                else item.get("option_b_ref") if index == 1 else None)


def _manual(title, scale, criteria):
    scoring = ("为每项标准记录 A 与 B 各自的 1–5 分。1 分表示明显不符合，3 分表示基本符合，"
               "5 分表示完全符合。另记录整体偏好 A、B 或 TIE，以便统计胜率。"
               if scale == "likert5" else "综合以下标准选择 A 或 B，整体质量作为首要依据。")
    return "\n".join([
        "# 一分钟极简人工盲评操作手册", "", f"**{title}**", "",
        "1. 用约 10 秒读任务要求并打开两个匿名素材。",
        f"2. 用约 40 秒并排比较。{scoring}",
        "3. 用约 10 秒提交选择、用时和可选备注。差异无法可靠区分时选 TIE。",
        "", "## 评价标准", "",
        *(f"- **{row['name']}** {row['anchor']}" for row in criteria),
        "", "每题至少观察 5 秒。计时从两份素材均可查看时开始。",
        "保留匿名素材编号。遇到素材缺失时在备注中记录并跳过该题。",
    ]) + "\n"


def _slot_assignments(n_items, opponents, rng):
    slots = {}
    next_extra_in_a = True
    for offset, opponent in enumerate(opponents):
        count = len(range(offset, n_items, len(opponents)))
        half = count // 2
        order = [True] * half + [False] * half
        if count % 2:
            order.append(next_extra_in_a)
            next_extra_in_a = not next_extra_in_a
        rng.shuffle(order)
        slots[opponent] = iter(order)
    return slots


def _generate(title, methods, items, n_items, criteria, seed, attention_checks, scale, pack_nonce):
    method_names = list(dict.fromkeys(text(value) for value in entries(methods, split_commas=True) if text(value)))
    if not method_names:
        method_names = ["Ours", "Baseline"]
    if len(method_names) < 2 or len({name.casefold() for name in method_names}) != len(method_names):
        return {"status": "fail", "mode": "generate", "error": "请提供至少两个互不相同的方法名称。"}
    redact = _redactor(method_names)
    criteria = _criteria(criteria, redact)
    seed = integer(seed, 42)
    scale = text(scale).casefold() or "pairwise"
    if scale not in {"pairwise", "likert5"}:
        return {"status": "fail", "mode": "generate", "error": "scale 须为 pairwise 或 likert5。"}
    n_attention = min(10, max(0, integer(attention_checks, 2)))
    records = [item if isinstance(item, dict) else {"item_id": item}
               for item in entries(items) if isinstance(item, (str, dict))]
    if not records:
        records = [{} for _ in range(min(200, max(2, integer(n_items, 20))))]

    if pack_nonce is None:
        pack_nonce = secrets.token_hex(8)
    rng = random.Random(json.dumps([seed, pack_nonce]))
    rng.shuffle(records)
    opponents = list(range(1, len(method_names)))
    rng.shuffle(opponents)
    reference_in_a = _slot_assignments(len(records), opponents, rng)

    total = len(records) + n_attention
    attention_positions = set(rng.sample(range(total), n_attention))
    default_prompt = redact("请查看两份素材，按给定标准独立评估。")
    prompts = [redact(text(item.get("prompt"))) or default_prompt for item in records]

    tasks, key = [], {"pack_nonce": pack_nonce}
    counts = {method: {"A": 0, "B": 0} for method in method_names}
    regular_index = 0
    for position in range(total):
        task_id = f"T{position + 1:03d}"
        item_id = f"I{position + 1:03d}"
        option_refs = {slot: f"asset-{position + 1:03d}-{slot.lower()}" for slot in ("A", "B")}
        if position in attention_positions:
            correct = rng.choice(("A", "B"))
            prompt = rng.choice(prompts)
            # 发布者据此准备明显完整与故意破损的对照素材，沿用普通盲题字段。
            key[task_id] = dict(item_id=item_id, is_attention_check=True, expected_choice=correct,
                                source_refs={slot: {"control": "intact" if slot == correct else "corrupted"}
                                             for slot in ("A", "B")})
        else:
            item = records[regular_index]
            opponent = opponents[regular_index % len(opponents)]
            order = (0, opponent) if next(reference_in_a[opponent]) else (opponent, 0)
            a, b = (method_names[index] for index in order)
            counts[a]["A"] += 1
            counts[b]["B"] += 1
            prompt = prompts[regular_index]
            mapping = {"A": a, "B": b}
            key[task_id] = dict(mapping, item_id=item_id, is_attention_check=False,
                                reference_method=method_names[0],
                                source_item_id=item.get("item_id") or item.get("id"),
                                source_refs={slot: _source_ref(item, method_names[index], index)
                                             for slot, index in zip(("A", "B"), order)})
            regular_index += 1

        tasks.append(dict(task_id=task_id, item_id=item_id, display_order=["A", "B"],
                          option_a_ref=option_refs["A"], option_b_ref=option_refs["B"],
                          criteria=criteria, prompt=prompt, choice=None,
                          scores={"A": {}, "B": {}} if scale == "likert5" else {},
                          elapsed_sec=None, comment=""))

    title = redact(text(title) or "Blind Human Evaluation")
    key_hash = digest(key)
    return dict(status="pass", mode="generate", seed=seed, scale=scale, n_tasks=len(tasks),
                n_attention=n_attention, balance_counts=counts, unblind_key_hash=key_hash,
                unblind_key=key, tasks=tasks,
                blind_tasks_jsonl="\n".join(json.dumps(task, ensure_ascii=False) for task in tasks) + "\n",
                manual_markdown=_manual(title, scale, criteria),
                summary_markdown=f"**{len(tasks)} 道匿名任务** · {n_attention} 道注意力题 · 私有解盲键 `{key_hash}`")


def _number(value, default=None):
    try:
        value = float(value) if not isinstance(value, bool) else math.nan
        return value if math.isfinite(value) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _choice(value):
    value = text(value).upper()
    value = {"DRAW": "TIE", "平局": "TIE"}.get(value, value)
    return value if value in {"A", "B", "TIE"} else None


def _likert(value):
    score = _number(value)
    return int(score) if score in (1, 2, 3, 4, 5) else None


def _score_choice(scores):
    if not isinstance(scores, dict):
        return None
    first, second = scores.get("A"), scores.get("B")
    if isinstance(first, dict) and isinstance(second, dict):
        # 只比较双方都获得有效评分的标准，避免缺项扭曲偏好。
        pairs = [(a, b) for key in first.keys() & second.keys()
                 if (a := _likert(first[key])) is not None and (b := _likert(second[key])) is not None]
    else:
        a, b = _likert(first), _likert(second)
        pairs = [(a, b)] if a is not None and b is not None else []
    if not pairs:
        return None
    difference = sum(a - b for a, b in pairs)
    return "A" if difference > 0 else "B" if difference < 0 else "TIE"


def _key_index(value):
    value = decode(value)
    if isinstance(value, dict) and "unblind_key" in value:
        return _key_index(value["unblind_key"])
    if isinstance(value, dict):
        pairs = value.items()
    elif isinstance(value, list):
        pairs = ((record.get("task_id") or record.get("item_id") or "", record)
                 for record in value if isinstance(record, dict))
    else:
        return {}
    result = {}
    for key, record in pairs:
        if isinstance(record, dict):
            for identifier in (key, record.get("item_id"), record.get("task_id")):
                if isinstance(identifier, (str, int)) and str(identifier).strip():
                    result[str(identifier).strip()] = record
    return result


def _identifier(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return text(value)


def _rating_records(value):
    decoded = decode(value)
    if isinstance(decoded, str):
        return [decode(line) for line in decoded.splitlines() if line.strip()]
    if isinstance(decoded, dict):
        return [decoded]
    return entries(decoded)


def _ratings(value, key):
    raw = _rating_records(value)
    ratings = []
    seen = set()
    for row in raw:
        if not isinstance(row, dict):
            continue
        item_id = _identifier(row.get("item_id")) or _identifier(row.get("task_id"))
        rater = _identifier(row.get("rater_id"))
        choice = _choice(row.get("choice")) or _score_choice(row.get("scores"))
        score = _likert(row.get("score"))
        if not item_id or not rater or (choice is None and score is None):
            continue
        mapping = key.get(_identifier(row.get("task_id")), key.get(item_id, {}))
        item_id = _identifier(mapping.get("item_id")) or item_id
        if (item_id, rater) in seen:
            continue
        seen.add((item_id, rater))
        attention = mapping.get("is_attention_check", row.get("is_attention_check", False))
        expected = _choice(mapping.get("expected_choice", row.get("expected_choice")))
        a, b = text(mapping.get("A")), text(mapping.get("B"))
        if not (a and b and a != b):
            a, b = text(row.get("true_a")), text(row.get("true_b"))
        if not (a and b and a != b):
            a, b = "A", "B"
        ratings.append(dict(item_id=item_id, rater_id=rater, choice=choice, score=score,
                            category=choice if choice is not None else score,
                            is_attention_check=attention is True or text(attention).casefold() in {"true", "1"},
                            expected_choice=expected, elapsed_sec=_number(row.get("elapsed_sec")),
                            a=a, b=b, reference_method=text(mapping.get("reference_method"))))
    return len(raw), ratings


def _quality(ratings, min_seconds, min_pass):
    groups = defaultdict(list)
    for row in ratings:
        groups[row["rater_id"]].append(row)
    result = {}
    for rater, rows in sorted(groups.items()):
        attention = [row for row in rows if row["is_attention_check"]]
        passed = sum(row["choice"] is not None and row["choice"] == row["expected_choice"] for row in attention)
        rate = passed / len(attention) if attention else None
        speed_rate = sum(row["elapsed_sec"] is not None and row["elapsed_sec"] < min_seconds
                         for row in rows) / len(rows)
        main = [row for row in rows if not row["is_attention_check"]]
        straight_line = len(main) >= 6 and len({row["category"] for row in main}) == 1
        flags = []
        if rate is not None and rate < min_pass:
            flags.append("ATTENTION_CHECK_FAIL")
        if speed_rate > 0.30:
            flags.append("SPEED_TRAP")
        if straight_line:
            flags.append("STRAIGHT_LINING")
        result[rater] = dict(n_ratings=len(rows), attention_passed=passed, attention_total=len(attention),
                             attention_pass_rate=rate, speed_trap_rate=speed_rate,
                             straight_lining=straight_line, flags=flags)
    return result


def _kappa(observed, expected):
    return (observed - expected) / (1 - expected) if expected < 1 else None


def _irr(ratings):
    items = defaultdict(dict)
    for row in ratings:
        items[row["item_id"]][row["rater_id"]] = row["category"]
    shared = [votes for votes in items.values() if len(votes) >= 2]
    raters = sorted({rater for votes in shared for rater in votes})
    counts = [Counter(votes.values()) for votes in shared]
    marginals = Counter()
    matches = pairs = 0
    item_agreement = []
    coincidence_disagreements = 0.0
    for votes in counts:
        size = votes.total()
        agreeing = sum(math.comb(count, 2) for count in votes.values())
        possible = math.comb(size, 2)
        matches += agreeing
        pairs += possible
        item_agreement.append(agreeing / possible)
        marginals.update(votes)
        coincidence_disagreements += 2 * (possible - agreeing) / (size - 1)
    total = marginals.total()
    agreement = matches / pairs if pairs else None
    cohen = fleiss = alpha = None
    if len(raters) == 2:
        first = Counter(votes[raters[0]] for votes in shared)
        second = Counter(votes[raters[1]] for votes in shared)
        expected = sum(count * second[category] for category, count in first.items()) / len(shared)**2
        cohen = _kappa(agreement, expected)
    if len(shared) >= 2:
        expected = sum(count**2 for count in marginals.values()) / total**2
        fleiss = _kappa(sum(item_agreement) / len(shared), expected)
    if total > 1 and len(marginals) > 1:
        # 名义尺度的重合矩阵，每个项目的有序对按 1/(n_i-1) 加权。
        expected_disagreements = (total**2 - sum(count**2 for count in marginals.values())) / (total - 1)
        alpha = 1 - coincidence_disagreements / expected_disagreements
    return dict(pairwise_agreement=agreement, cohens_kappa=cohen, fleiss_kappa=fleiss,
                krippendorff_alpha=alpha, shared_items=len(shared), rater_pairs=pairs)


def _wilson(wins, n):
    if not n:
        return None
    z = 1.959963984540054
    rate = wins / n
    scale = 1 + z**2 / n
    midpoint = (rate + z**2 / (2 * n)) / scale
    radius = z * math.sqrt(rate * (1 - rate) / n + z**2 / (4 * n**2)) / scale
    return [max(0.0, midpoint - radius), min(1.0, midpoint + radius)]


def _sign_test(wins, losses):
    n = wins + losses
    if not n:
        return None
    tail = min(wins, losses)
    if tail == n // 2:
        return 1.0
    term = cumulative = 1
    for k in range(1, tail + 1):
        term = term * (n - k + 1) // k
        cumulative += term
    return cumulative / (1 << (n - 1))


def _item_outcomes(rows):
    items = defaultdict(list)
    for row in rows:
        if row["choice"] is not None:
            items[row["item_id"]].append(row)
    outcomes, inconsistent = [], 0
    for votes in items.values():
        a, b = sorted((votes[0]["a"], votes[0]["b"]))
        if any({vote["a"], vote["b"]} != {a, b} for vote in votes):
            inconsistent += 1
            continue
        winners = Counter(vote[vote["choice"].lower()] for vote in votes if vote["choice"] != "TIE")
        # 胜方必须获得超过半数的有效偏好票，TIE 也占一票。
        choice = "A" if winners[a] * 2 > len(votes) else "B" if winners[b] * 2 > len(votes) else "TIE"
        outcomes.append(dict(a=a, b=b, choice=choice))
    return outcomes, inconsistent


def _win_rates(rows, *, infer=False):
    counts = defaultdict(Counter)
    for row in rows:
        choice, a, b = row["choice"], row["a"], row["b"]
        if choice == "TIE":
            counts[a]["ties"] += 1
            counts[b]["ties"] += 1
        elif choice in {"A", "B"}:
            winner, loser = (a, b) if choice == "A" else (b, a)
            counts[winner]["wins"] += 1
            counts[loser]["losses"] += 1
    results = {}
    for method, values in sorted(counts.items()):
        wins, ties, losses = (values[key] for key in ("wins", "ties", "losses"))
        decisive, total = wins + losses, wins + losses + ties
        result = dict(wins=wins, ties=ties, losses=losses, total=total,
                               win_rate_excluding_ties=wins / decisive if decisive else None,
                               win_rate_including_ties=wins / total)
        if infer:
            result.update(wilson_ci_95=_wilson(wins, decisive), binomial_p_value=_sign_test(wins, losses),
                          binomial_method="exact")
        results[method] = result
    return results


def _audit(ratings, min_seconds, min_attention_pass_rate, unblind_key):
    min_seconds = max(0.0, _number(min_seconds, 5.0))
    min_pass = min(1.0, max(0.0, _number(min_attention_pass_rate, 0.8)))
    raw_count, parsed = _ratings(ratings, _key_index(unblind_key))
    qc = _quality(parsed, min_seconds, min_pass)
    flagged = [rater for rater, info in qc.items() if info["flags"]]
    raw = [row for row in parsed if not row["is_attention_check"]]
    valid = [row for row in raw if not qc[row["rater_id"]]["flags"]]
    raw_irr, filtered_irr = _irr(raw), _irr(valid)
    raw_wins, qc_votes = _win_rates(raw), _win_rates(valid)
    item_outcomes, inconsistent_items = _item_outcomes(valid)
    qc_wins = _win_rates(item_outcomes, infer=True)
    reference = next((row["reference_method"] for row in valid if row["reference_method"] in qc_wins),
                     next(iter(qc_wins), None))
    p_value = qc_wins[reference]["binomial_p_value"] if reference is not None else None
    alpha = filtered_irr["krippendorff_alpha"]
    findings = [dict(code=flag, severity="warn", rater_id=rater,
                     message=f"评分者 {rater} 触发 {flag}。")
                for rater in flagged for flag in qc[rater]["flags"]]
    if raw_count > len(parsed):
        findings.append(dict(code="UNUSABLE_RATINGS", severity="warn",
                             message=f"{raw_count - len(parsed)} 条原始记录无效或重复。"))
    if inconsistent_items:
        findings.append(dict(code="INCONSISTENT_ITEM_MATCHUP", severity="warn",
                             message=f"{inconsistent_items} 道题的方法映射不一致，已从题目级统计中排除。"))
    if not valid:
        status = "fail"
        findings.append(dict(code="NO_VALID_RATINGS", severity="fail", message="质控后没有有效的非注意力评分。"))
    elif alpha is not None and alpha < 0.2:
        status = "fail"
        findings.append(dict(code="LOW_IRR", severity="fail", message="质控后名义 alpha 低于 0.2。"))
    elif flagged or inconsistent_items or (alpha is not None and alpha < 0.4) or len(valid) < 10:
        status = "warn"
        if alpha is not None and alpha < 0.4:
            findings.append(dict(code="LOW_IRR", severity="warn", message="质控后名义 alpha 低于 0.4。"))
        if len(valid) < 10:
            findings.append(dict(code="SMALL_SAMPLE", severity="warn", message="有效非注意力评分少于 10 条。"))
    else:
        status = "pass"

    lines = [f"**人工盲评审计 · {status}**", "",
             f"收到 {raw_count} 条记录，原始非注意力评分 {len(raw)} 条，质控后 {len(valid)} 条，"
             f"触发质控的评分者 {len(flagged)}/{len(qc)}。",
             "", "## 评分者一致性", ""]
    metrics = ("pairwise_agreement", "cohens_kappa", "fleiss_kappa", "krippendorff_alpha")
    lines.extend(table(["统计量", "原始", "质控后"],
                       ([name, *("—" if value is None else f"{value:.4f}"
                                 for value in (raw_irr[name], filtered_irr[name]))] for name in metrics)))
    lines.extend(["", "## 方法计数", "", "评分票数为描述性统计。题目级统计每题取严格多数，平局排除于符号检验。", ""])
    lines.extend(table(["范围", "方法", "胜", "平", "负"],
                       ([label, method, values["wins"], values["ties"], values["losses"]]
                        for label, rates in (("原始票数", raw_wins), ("质控后票数", qc_votes),
                                             ("质控后独立题目", qc_wins))
                        for method, values in rates.items())))
    lines.extend(f"- {finding['message']}" for finding in findings)
    return dict(status=status, mode="audit", raw_count=raw_count, valid_count=len(valid),
                rater_count=len(qc), flagged_raters=flagged, rater_qc=qc,
                irr=dict(filtered_irr, raw=raw_irr, qc_filtered=filtered_irr),
                raw_win_rates=raw_wins, vote_win_rates=dict(raw=raw_wins, qc_filtered=qc_votes),
                qc_win_rates=qc_wins, item_level_win_rates=qc_wins, binomial_p_value=p_value,
                binomial_method="exact",
                findings=findings, summary_markdown="\n".join(lines) + "\n")


def run(*, mode="generate", title=None, methods=None, items=None, n_items=20, criteria=None,
        seed=42, attention_checks=2, scale="pairwise", ratings=None, min_seconds=5.0,
        min_attention_pass_rate=0.8, unblind_key=None, pack_nonce=None, private_seed=None):
    """生成可分发的盲评 JSONL 或审计回收的评分。"""
    mode = text(mode).casefold() or "generate"
    if mode == "audit":
        return _audit(ratings, min_seconds, min_attention_pass_rate, unblind_key)
    if mode == "generate":
        nonce = _identifier(pack_nonce) or _identifier(private_seed) or None
        return _generate(title, methods, items, n_items, criteria, seed, attention_checks, scale, nonce)
    return {"status": "fail", "mode": mode, "error": "mode 须为 generate 或 audit。"}


METADATA = {
    "description": "生成一分钟人工盲评包，审计评分质量、一致性和胜率。",
    "version": SKILL_VERSION,
    "inputs": {
        key: {"type": kind, "required": False, "description": description}
        for key, kind, description in (
            ("mode", "str", "generate 或 audit"), ("title", "str", "盲评标题"),
            ("methods", "list", "方法名称，第一项为参照方法"), ("items", "list", "待评内容及私有素材引用"),
            ("n_items", "int", "未提供内容时的题数"), ("criteria", "list", "评审标准及评分锚点"),
            ("seed", "int", "随机分配的固定种子"), ("attention_checks", "int", "注意力题数"),
            ("pack_nonce", "str", "主持人保管的注意力题重放值，默认自动生成"),
            ("private_seed", "str", "pack_nonce 的别名"),
            ("scale", "str", "pairwise 或 likert5"), ("ratings", "list", "audit 模式的记录列表、JSON 或 JSONL"),
            ("min_seconds", "float", "每题最少观察秒数"),
            ("min_attention_pass_rate", "float", "最低注意力题通过率"),
            ("unblind_key", "dict", "主持人保管的解盲键"),
        )
    },
    "outputs": {"type": "dict", "description": "盲评任务与私有解盲键，或原始和质控后统计"},
    "notes": "保留 seed 和私有 pack_nonce 可重放注意力题。",
}


def _dispatch(**kwargs):
    return dispatch(SKILL_NAME, run, METADATA["inputs"], kwargs)


def register(router):
    router.register(SKILL_NAME, _dispatch, METADATA)
