"""个人科研插件的工作流入口、统计口径及离线降级。"""
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from skills.research import human_eval_kit, metric_freeze, scoop_audit, workspace_handoff
from skills.router_registry import CATEGORY_MAP, SkillRouterRegistry


def _canonical_hash(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _findings(result):
    return {finding["code"]: finding for finding in result["findings"]}


@pytest.fixture(autouse=True)
def isolate_user_data(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("PAPERS_DB", raising=False)


def test_metric_freeze_golden():
    arguments = dict(
        title="场景布局", primary_metrics=[{"name": "Layout IoU", "unit": "%", "script": "eval_iou.py"},
                                           {"name": "Task accuracy", "direction": "higher"}],
        diagnostic_metrics="Latency ↓; PSNR ↑",
        rejected_metrics='[{"name":"MSE","rationale":"布局对齐误差会放大像素差异"}]',
        seeds=3, significance_test="Bootstrap 95% CI", notes="Zero-Oracle-Leakage。禁止在测试集调参。",
        freeze_timestamp="2026-11-30T00:00:00Z",
    )
    result = metric_freeze.run(**arguments)
    spec = result["normalized_spec"]
    assert result == metric_freeze.run(**arguments)
    assert result["status"] == "pass" and result["findings"] == []
    assert result["version"] == "v1.0-LEAN-FROZEN"
    assert result["spec_hash"] == _canonical_hash(spec)
    assert spec["primary_metrics"][0] == {
        "name": "Layout IoU", "direction": "higher", "category": "structural",
        "unit": "%", "formula_or_script": "eval_iou.py", "notes": "",
    }
    assert [metric["direction"] for metric in spec["diagnostic_metrics"]] == ["lower", "higher"]
    assert spec["rejected_metrics"][0]["notes"].startswith("布局")
    markdown = result["frozen_spec_markdown"]
    for content in ("Primary Metrics", "Diagnostic Metrics", "Rejected/Challenged Metrics",
                    "Reporting Invariants", "Audit Findings", result["spec_hash"], arguments["freeze_timestamp"]):
        assert content in markdown
    assert metric_freeze.run(**dict(arguments, seeds=4))["spec_hash"] != result["spec_hash"]


def test_metric_freeze_text_json_and_aliases():
    draft = ("标题: 场景评估\n主指标: IoU ↑, Accuracy\n诊断指标: FID\n"
             "拒绝指标: MSE\n种子: 3\n统计方案: Wilcoxon\n备注: no oracle")
    from_text = metric_freeze.run(text=draft)
    from_json = metric_freeze.run(text=json.dumps({
        "title": "场景评估", "metrics": ["IoU ↑", "Accuracy"], "diagnostic_metrics": ["FID"],
        "rejected_metrics": ["MSE"], "seeds": 3, "significance_test": "Wilcoxon", "notes": "no oracle",
    }))
    assert from_text["spec_hash"] == from_json["spec_hash"]
    assert from_text["status"] == from_json["status"] == "pass"
    assert metric_freeze.run(metrics={"name": "pass@1"}, significance_test="CI")["status"] == "pass"
    keyed = metric_freeze.run(metrics='{"accuracy":{"unit":"%"},"latency":"lower"}', significance_test="CI")
    assert keyed["status"] == "pass" and keyed["normalized_spec"]["primary_metrics"][0]["unit"] == "%"
    assert metric_freeze.run(primary_metrics=[], text="Accuracy")["status"] == "fail"
    assert _findings(metric_freeze.run(text="备注：no oracle"))["EMPTY_PRIMARY"]["severity"] == "fail"


@pytest.mark.parametrize(("metrics", "severity"), [("像素一致性 ↑", "fail"), ("PSNR; SSIM; MSE", "warn")])
def test_metric_freeze_pixel_proxy_trap(metrics, severity):
    result = metric_freeze.run(primary_metrics=metrics, significance_test="CI")
    finding = _findings(result)["SINGLE_PIXEL_PROXY_TRAP"]
    assert result["status"] == finding["severity"] == severity
    assert "语义漂移" in finding["message"] and "盲评" in finding["fix"]


def test_metric_freeze_bloat_and_unknown_direction():
    result = metric_freeze.run(metrics="accuracy; F1; BLEU; recall; novel score", seeds=1)
    assert _findings(result)["METRIC_BLOAT"]["severity"] == "warn"
    assert _findings(result)["MISSING_DIRECTION"]["metric"] == "novel score"
    assert _findings(result)["LOW_SEED_COUNT"]["severity"] == "fail"
    assert result["status"] == "fail"
    assert _findings(metric_freeze.run(metrics="accuracy", seeds=2))["LOW_SEED_COUNT"]["severity"] == "warn"
    assert metric_freeze.run(metrics="accuracy", seeds=1, notes="确定性推理")["status"] == "pass"
    assert _findings(metric_freeze.run(metrics="accuracy"))["MISSING_SIGNIFICANCE_PLAN"]["severity"] == "warn"
    assert _findings(metric_freeze.run())["EMPTY_PRIMARY"]["severity"] == "fail"


@pytest.mark.parametrize("notes", [
    "use an oracle", "使用oracle", "tune on test", "test set tuning", "在测试集上调参", "ground truth at inference",
    "推理阶段使用真值", "dataset leakage", "no oracle, but use an oracle for the held-out set",
    "Zero-Oracle-Leakage. However, tune on the test set.",
    "not zero oracle leakage", "tune hyperparameters on the test set",
    "tuning hyper-parameters on test split",
])
def test_metric_freeze_leakage_in_notes_and_metric_notes(notes):
    result = metric_freeze.run(primary_metrics=[{"name": "accuracy", "notes": notes}], significance_test="CI")
    assert _findings(result)["LEAKAGE_OR_ORACLE_RISK"]["severity"] == "fail"
    assert result["status"] == "fail"


@pytest.mark.parametrize("notes", [
    "Zero-Oracle-Leakage", "no oracle; no leakage", "非oracle；防泄漏",
    "non-oracle", "without oracle",
    "禁止在测试集调参；禁止在测试集上调参；不得在推理阶段使用真值",
    "Do not tune on the test set; no ground truth at inference",
])
def test_metric_freeze_protective_notes(notes):
    result = metric_freeze.run(text=f"Primary: accuracy\nNotes: {notes}", significance_test="CI")
    assert result["status"] == "pass"
    assert "LEAKAGE_OR_ORACLE_RISK" not in _findings(result)


@pytest.mark.parametrize("field", ["title", "notes", "text", "metric_name", "metric_notes"])
def test_metric_freeze_audits_the_same_canonical_fields_from_dict_or_json(field):
    risk = "tune hyperparameters on the test set"
    draft = {"primary_metrics": [{"name": "accuracy"}], "significance_test": "CI"}
    if field.startswith("metric_"):
        draft["primary_metrics"][0][field.removeprefix("metric_")] = f"accuracy {risk}"
    else:
        draft[field] = risk
    result = metric_freeze.run(text=draft)
    assert result == metric_freeze.run(text=json.dumps(draft))
    assert result == metric_freeze.run(**draft)
    assert result["status"] == "fail"
    assert result["hint"] == _findings(result)["LEAKAGE_OR_ORACLE_RISK"]["message"]
    assert result["spec_hash"] == _canonical_hash(result["normalized_spec"])
    assert risk in json.dumps(result["normalized_spec"])
    safe = metric_freeze.run(text={"title": "non-oracle", "primary_metrics": ["accuracy"],
                                   "significance_test": "CI"})
    assert safe["status"] == "pass" and result["spec_hash"] != safe["spec_hash"]


def test_metric_freeze_deduplicates_before_checking_proxy_and_keeps_duplicate_evidence():
    result = metric_freeze.run(primary_metrics=["PSNR", "psnr", "ＰＳＮＲ", " PSNR ", "PSNR ↑"],
                               significance_test="CI")
    findings = _findings(result)
    assert findings["DUPLICATE_METRIC"]["severity"] == "warn"
    assert findings["SINGLE_PIXEL_PROXY_TRAP"]["severity"] == "fail"
    assert "METRIC_BLOAT" not in findings
    assert len(result["normalized_spec"]["primary_metrics"]) == 1
    assert result == metric_freeze.run(text=result["normalized_spec"])
    assert result["hint"] == findings["SINGLE_PIXEL_PROXY_TRAP"]["message"]
    unsafe = metric_freeze.run(primary_metrics=["accuracy", {"name": "Accuracy", "notes": "use an oracle"}],
                               significance_test="CI")
    assert _findings(unsafe)["LEAKAGE_OR_ORACLE_RISK"]["severity"] == "fail"


@pytest.mark.parametrize("direction", ["sideways", "higherish", "accuracy", None])
def test_metric_freeze_rejects_invalid_explicit_direction(direction):
    result = metric_freeze.run(primary_metrics=[{"name": "accuracy", "direction": direction}],
                               significance_test="CI")
    assert result["status"] == "fail"
    assert result["normalized_spec"]["primary_metrics"][0]["direction"] == "unknown"
    assert result["hint"] == _findings(result)["INVALID_DIRECTION"]["message"]


@pytest.mark.parametrize("notes", ["non-deterministic", "not deterministic", "非确定性"])
def test_metric_freeze_requires_affirmative_determinism_for_one_seed(notes):
    result = metric_freeze.run(primary_metrics=["accuracy"], seeds=1, notes=notes)
    assert result["status"] == "fail" and _findings(result)["LOW_SEED_COUNT"]["severity"] == "fail"
    assert metric_freeze.run(primary_metrics=["accuracy"], seeds=1, notes="deterministic inference")["status"] == "pass"
    warning = metric_freeze.run(primary_metrics=["accuracy"], seeds=2)
    assert warning["hint"] == _findings(warning)["LOW_SEED_COUNT"]["message"]


_BLIND_FIELDS = {
    "task_id", "item_id", "display_order", "option_a_ref", "option_b_ref", "criteria",
    "prompt", "choice", "scores", "elapsed_sec", "comment",
}


@pytest.mark.parametrize("n_items", [20, 21])
def test_human_eval_generate_balance_and_no_leaks(n_items):
    args = dict(
        title="ModelSecret-X vs Private-Baseline",
        methods='["ModelSecret-X", "Private-Baseline"]', seed=73, attention_checks=5,
        pack_nonce="fixed-review-pack",
        n_items=n_items,
        items=[{"item_id": f"ModelSecret-X-{index}", "prompt": "Compare ModelSecret-X_output and Private-Baseline.",
                "refs": {"ModelSecret-X": f"ModelSecret-X/{index}.png",
                         "Private-Baseline": f"Private-Baseline/{index}.png"},
                "expected_choice": "A"} for index in range(n_items)],
        criteria=[{"name": "ModelSecret-X accuracy", "description": "Quality of Private-Baseline out"}],
    )
    result = human_eval_kit.run(**args)
    assert result["status"] == "pass"
    assert result == human_eval_kit.run(**args)
    assert result["unblind_key_hash"] == _canonical_hash(result["unblind_key"])
    assert result["unblind_key_hash"] != human_eval_kit.run(**dict(args, seed=18))["unblind_key_hash"]
    blind = result["blind_tasks_jsonl"]
    for private in ["ModelSecret-X", "Private-Baseline", "expected_choice", "is_attention_check", "source_refs"]:
        assert private.casefold() not in blind.casefold()
    assert "一分钟极简人工盲评操作手册" in result["manual_markdown"]
    assert "ModelSecret-X" not in result["manual_markdown"]
    tasks = [json.loads(line) for line in blind.splitlines()]
    assert tasks == result["tasks"]
    assert len(tasks) == result["n_tasks"] == n_items + 5
    assert len({task["task_id"] for task in tasks}) == len(tasks)
    assert all(set(task) == _BLIND_FIELDS for task in tasks)
    key = result["unblind_key"]
    regular = [key[task["task_id"]] for task in tasks if not key[task["task_id"]]["is_attention_check"]]
    assert sum(row["A"] == "ModelSecret-X" for row in regular) == (n_items + 1) // 2
    assert result["balance_counts"]["ModelSecret-X"] == {"A": (n_items + 1) // 2, "B": n_items // 2}
    assert {row["source_item_id"] for row in regular} == {f"ModelSecret-X-{index}" for index in range(n_items)}
    assert all(row["source_refs"]["A"] == f"{row['A']}/{row['source_item_id'].split('-')[-1]}.png"
               for row in regular)
    sentinels = [(index, key[task["task_id"]]) for index, task in enumerate(tasks)
                 if key[task["task_id"]]["is_attention_check"]]
    assert len(sentinels) == result["n_attention"] == 5
    assert all(row["source_refs"][row["expected_choice"]]["control"] == "intact" for _, row in sentinels)


@pytest.mark.parametrize("methods", ["Ours, Baseline", "Ours，Baseline", "Ours; Baseline",
                                     "Ours；Baseline", "Ours\nBaseline"])
def test_human_eval_parses_delimited_method_names(methods):
    result = human_eval_kit.run(methods=methods, n_items=2, attention_checks=0)
    assert result["status"] == "pass"
    assert result["balance_counts"] == {"Ours": {"A": 1, "B": 1}, "Baseline": {"A": 1, "B": 1}}
    json_result = human_eval_kit.run(methods='["Method, v2", "Control"]', n_items=2, attention_checks=0)
    assert set(json_result["balance_counts"]) == {"Method, v2", "Control"}


def test_human_eval_redacts_identifiers_and_answer_markers_in_visible_fields():
    result = human_eval_kit.run(
        methods="M1, Ours, Baseline", attention_checks=1,
        title="m1_output attention_check",
        items=[{"item_id": "M1_output", "prompt": "Compare M1_output, Ours_render, BASELINE-v2. expected_choice=A",
                "answer": "A", "refs": {"M1": "M1_output.png"}},
               {"prompt": 'Compare m1-side and ours. answer="private answer"; is_attention_check=true'}],
        criteria=[{"name": "M1_output rating", "anchor": "Ours_render / attention_check / answer=B"}],
    )
    for visible in (result["blind_tasks_jsonl"], result["manual_markdown"]):
        visible = visible.casefold()
        for private in ("m1", "ours", "baseline", "expected_choice", "answer", "attention_check",
                        "private answer", "pack_nonce"):
            assert private not in visible
    assert "Compare" in result["blind_tasks_jsonl"]
    assert "M1_output.png" in json.dumps(result["unblind_key"])


def test_human_eval_private_nonce_randomizes_and_replays_sentinels(monkeypatch):
    nonces = iter(["0000000000000001", "0000000000000002", "0000000000000003"])

    def token_hex(size):
        assert size == 8
        return next(nonces)

    monkeypatch.setattr(human_eval_kit.secrets, "token_hex", token_hex)
    args = dict(n_items=20, attention_checks=5)
    sentinel_sets = set()
    for _ in range(3):
        pack = human_eval_kit.run(**args)
        key = pack["unblind_key"]
        nonce = key["pack_nonce"]
        assert pack["seed"] == 42 and "pack_nonce" not in pack
        assert nonce not in pack["blind_tasks_jsonl"] and "pack_nonce" not in pack["blind_tasks_jsonl"]
        assert nonce not in pack["manual_markdown"]
        assert pack == human_eval_kit.run(**args, pack_nonce=nonce, seed=42)
        assert pack == human_eval_kit.run(**args, private_seed=nonce, seed=42)
        sentinel_sets.add(tuple(task["task_id"] for task in pack["tasks"]
                                if key[task["task_id"]]["is_attention_check"]))
    assert len(sentinel_sets) == 3


def test_human_eval_balances_each_matchup_in_both_slots():
    result = human_eval_kit.run(methods=["Ours", "First", "Second", "Third"], n_items=8,
                                attention_checks=2, pack_nonce="balance-test")
    counts = result["balance_counts"]
    for method in ("First", "Second", "Third"):
        assert min(counts[method].values()) >= 1
        assert abs(counts[method]["A"] - counts[method]["B"]) <= 1
    assert counts["Ours"] == {"A": 4, "B": 4}


def test_human_eval_likert_and_input_clamps():
    short = human_eval_kit.run(n_items=0, scale="likert5", attention_checks=-1)
    long = human_eval_kit.run(n_items=999, attention_checks=40)
    assert short["n_tasks"] == 2 and short["n_attention"] == 0 and short["scale"] == "likert5"
    assert "1–5 分" in short["manual_markdown"]
    assert len(short["tasks"][0]["criteria"]) == 3
    assert long["n_tasks"] == 210 and long["n_attention"] == 10


def _rating(item_id, rater_id, choice, **kwargs):
    return dict(item_id=item_id, rater_id=rater_id, choice=choice, elapsed_sec=15, **kwargs)


def test_human_eval_audit_golden_perfect_agreement():
    rows = [_rating(item, rater, "AB"[item % 2])
            for item in range(10) for rater in ("one", "two")]
    result = human_eval_kit.run(mode="audit", ratings="\n".join(map(json.dumps, rows)))
    assert result["status"] == "pass"
    assert result["raw_count"] == result["valid_count"] == 20
    assert result["rater_count"] == 2
    assert result["flagged_raters"] == []
    assert result["irr"]["raw"] == result["irr"]["qc_filtered"]
    for field in ("pairwise_agreement", "cohens_kappa", "fleiss_kappa", "krippendorff_alpha"):
        assert result["irr"][field] == 1.0
    assert result["raw_win_rates"] == result["vote_win_rates"]["qc_filtered"]
    assert result["raw_win_rates"]["A"]["wins"] == 10
    assert result["qc_win_rates"]["A"]["wins"] == 5
    assert result["binomial_p_value"] == 1.0


def test_human_eval_audit_flags_attention_speed_and_straight_lining():
    rows = [_rating(item, "careful", "AB"[item % 2]) for item in range(10)]
    rows.extend(dict(_rating(item, "careless", "A"), elapsed_sec=1) for item in range(10))
    rows.extend([_rating("check", "careful", "B", is_attention_check=True, expected_choice="B"),
                 _rating("check", "careless", "A", is_attention_check=True, expected_choice="B")])
    result = human_eval_kit.run(mode="audit", ratings=rows)
    assert result["status"] == "warn"
    assert result["raw_count"] == 22 and result["valid_count"] == 10
    assert result["flagged_raters"] == ["careless"]
    bad = result["rater_qc"]["careless"]
    assert bad["flags"] == ["ATTENTION_CHECK_FAIL", "SPEED_TRAP", "STRAIGHT_LINING"]
    assert bad["attention_pass_rate"] == 0 and bad["speed_trap_rate"] == pytest.approx(10 / 11)
    assert result["rater_qc"]["careful"]["attention_pass_rate"] == 1
    assert result["irr"]["raw"]["pairwise_agreement"] == 0.5
    assert result["irr"]["qc_filtered"]["pairwise_agreement"] is None
    assert result["raw_win_rates"]["A"]["wins"] == 15
    assert result["qc_win_rates"]["A"]["wins"] == 5


def test_human_eval_chance_agreement_and_sparse_alpha():
    pairs = [("A", "A"), ("A", "B"), ("B", "A"), ("B", "B")] * 10
    chance = human_eval_kit.run(mode="audit", ratings=[
        _rating(item, rater, choice) for item, pair in enumerate(pairs) for rater, choice in zip(("x", "y"), pair)
    ])
    assert chance["status"] == "fail"
    assert chance["irr"]["pairwise_agreement"] == 0.5
    assert chance["irr"]["cohens_kappa"] == chance["irr"]["fleiss_kappa"] == 0
    assert chance["irr"]["krippendorff_alpha"] == pytest.approx(1 / 80)

    matrix = {"1": {"x": "A", "y": "A", "z": "A"}, "2": {"x": "A", "z": "B"},
              "3": {"x": "B", "y": "B"}, "singleton": {"other": "TIE"}}
    sparse = human_eval_kit.run(mode="audit", ratings=[
        _rating(item, rater, choice) for item, scores in matrix.items() for rater, choice in scores.items()
    ])
    assert sparse["irr"]["pairwise_agreement"] == pytest.approx(4 / 5)
    assert sparse["irr"]["cohens_kappa"] is None
    assert sparse["irr"]["fleiss_kappa"] == pytest.approx(23 / 72)
    assert sparse["irr"]["krippendorff_alpha"] == pytest.approx(0.5)


def test_human_eval_cohens_kappa_uses_only_raters_overlapping_on_shared_items():
    rows = [_rating(item, rater, choice)
            for item, choice in enumerate(("A", "B")) for rater in ("one", "two")]
    rows.append(_rating("singleton", "third", "TIE"))
    result = human_eval_kit.run(mode="audit", ratings=rows)
    assert result["rater_count"] == 3
    assert result["irr"]["shared_items"] == 2
    assert result["irr"]["cohens_kappa"] == result["irr"]["raw"]["cohens_kappa"] == 1.0


def test_human_eval_inference_counts_items_instead_of_repeated_votes():
    rows = [_rating(item, rater, "A") for item in range(2) for rater in range(10)]
    result = human_eval_kit.run(mode="audit", ratings=rows)
    for scope in ("raw", "qc_filtered"):
        votes = result["vote_win_rates"][scope]["A"]
        assert votes["wins"] == votes["total"] == 20
        assert "binomial_p_value" not in votes and "wilson_ci_95" not in votes
    assert result["raw_win_rates"] == result["vote_win_rates"]["raw"]
    assert result["item_level_win_rates"] == result["qc_win_rates"]
    items = result["qc_win_rates"]["A"]
    assert items["wins"] == items["total"] == 2
    assert items["wilson_ci_95"] == pytest.approx([0.34238023, 1.0])
    assert result["binomial_p_value"] == items["binomial_p_value"] == 0.5
    assert result["binomial_method"] == items["binomial_method"] == "exact"


def test_human_eval_item_ties_use_all_qc_passing_votes_and_normalize_slots():
    rows = [_rating("tied", "x", "A"), _rating("tied", "y", "TIE"),
            _rating("won", "x", "A"), _rating("won", "y", "B", true_a="B", true_b="A"),
            dict(_rating("tied", "fast", "A"), elapsed_sec=1)]
    result = human_eval_kit.run(mode="audit", ratings=rows)
    assert result["flagged_raters"] == ["fast"]
    vote_counts = result["vote_win_rates"]
    assert vote_counts["raw"]["A"]["wins"] == 4 and vote_counts["qc_filtered"]["A"]["wins"] == 3
    items = result["qc_win_rates"]["A"]
    assert (items["wins"], items["ties"], items["losses"]) == (1, 1, 0)
    assert items["win_rate_excluding_ties"] == 1 and items["win_rate_including_ties"] == 0.5
    assert items["binomial_p_value"] == 1.0


def test_human_eval_wilson_binomial_ties_and_unblinding():
    pairs = [("Method", "Control")] * 4 + [("Control", "Method")] * 4
    choices = ["A", "A", "A", "TIE", "B", "B", "B", "A"]
    rows = [_rating(item, "rater", choice) for item, choice in enumerate(choices)]
    key = {str(item): {"A": a, "B": b} for item, (a, b) in enumerate(pairs)}
    out = human_eval_kit.run(mode="audit", ratings=json.dumps(rows), unblind_key=json.dumps(key))
    ours = out["qc_win_rates"]["Method"]
    assert (ours["wins"], ours["ties"], ours["losses"]) == (6, 1, 1)
    assert ours["win_rate_excluding_ties"] == pytest.approx(6 / 7)
    assert ours["win_rate_including_ties"] == 0.75
    assert ours["wilson_ci_95"] == pytest.approx([0.48687217, 0.97432038])
    assert ours["binomial_p_value"] == out["binomial_p_value"] == 0.125
    assert human_eval_kit._sign_test(1000, 0) == 2**-999
    assert human_eval_kit._sign_test(1001, 0) == 2**-1000
    assert human_eval_kit._sign_test(1000, 1000) == 1.0

    row = _rating("same", "rater", "B", true_a="Control", true_b="Method")
    result = human_eval_kit.run(mode="audit", ratings=[row])
    assert result["raw_win_rates"]["Method"]["wins"] == 1


def test_human_eval_private_key_is_used_for_exported_attention_rows():
    pack = human_eval_kit.run(n_items=3, attention_checks=2)
    rows = []
    for row in pack["tasks"]:
        key = pack["unblind_key"][row["task_id"]]
        choice = key.get("expected_choice", "A")
        rows.append(dict(row, rater_id="rater", choice=choice, elapsed_sec=10))
    audited = human_eval_kit.run(mode="audit", ratings=rows, unblind_key=pack["unblind_key"])
    assert audited["rater_qc"]["rater"]["attention_pass_rate"] == 1
    assert audited["valid_count"] == 3
    assert set(audited["raw_win_rates"]) == {"Ours", "Baseline"}


def test_human_eval_audits_returned_likert_task_fields():
    pack = human_eval_kit.run(n_items=2, attention_checks=0, scale="likert5")
    first, second = pack["tasks"]
    assert first["scores"] == {"A": {}, "B": {}}
    scores = {"A": {"quality": 5, "fidelity": 1}, "B": {"quality": 3}}
    rows = [dict(first, rater_id="one", scores=scores),
            dict(second, rater_id="one", scores={"A": 4, "B": 4})]
    result = human_eval_kit.run(mode="audit", ratings=rows)
    assert result["valid_count"] == 2
    assert result["raw_win_rates"]["A"]["wins"] == result["raw_win_rates"]["A"]["ties"] == 1


@pytest.mark.parametrize("ratings", [None, [], "[]", "", "garbage\n{}", [None, {"choice": "A"}]])
def test_human_eval_missing_ratings(ratings):
    result = human_eval_kit.run(mode="audit", ratings=ratings)
    assert result["status"] == "fail" and result["valid_count"] == result["rater_count"] == 0
    assert result["irr"]["krippendorff_alpha"] is None
    assert result["binomial_p_value"] is None


def test_human_eval_degenerate_score_and_all_raters_flagged():
    rows = [dict(item_id=str(index), rater_id="x", score=5, elapsed_sec=10) for index in range(6)]
    result = human_eval_kit.run(mode="audit", ratings=rows)
    assert result["status"] == "fail"
    assert result["flagged_raters"] == ["x"]
    assert result["rater_qc"]["x"]["straight_lining"]
    assert result["valid_count"] == 0 and result["raw_count"] == 6


def test_scoop_audit_overlap_stale_and_deduplication():
    idea = "diffusion world model for urban city scene layout"
    old_title = "Diffusion world model for urban city scene layout"
    archive_result = json.dumps([
        dict(arxiv_id="2209.12345v2", title=old_title, abstract=idea, published="2022-09-08T12:30:18Z"),
        dict(title="DIFFUSION WORLD MODEL FOR URBAN CITY SCENE LAYOUT!", year=2022),
        dict(title="Marine mammals and oceanic surface temperature", year=2020),
    ])
    arguments = dict(our_idea=idea, competitors=[dict(title=old_title, arxiv_id="https://arxiv.org/abs/2209.12345v1")],
                     extra_papers=archive_result, search_local=False, current_year=2026)
    result = scoop_audit.run(**arguments)
    assert result == scoop_audit.run(**arguments)
    assert result["total_analyzed"] == 2 and result["red_count"] == result["green_count"] == 1
    assert result["status"] == "fail" and result["stale_warning"] is True
    assert _findings(result)["STALE_COVERAGE"]["severity"] == "warn"
    row = result["matrix_rows"][0]
    assert row["level"] == "RED_COLLISION" and row["overlap"] >= 0.32
    assert row["arxiv_id"] == "2209.12345" and row["year"] == 2022
    assert "diffusion" in row["overlap_keywords"]
    assert old_title in result["differentiation_questions"][0]
    assert "必须划清的边界" in result["matrix_markdown"]


def test_scoop_audit_yellow_bilingual_and_explicit_marker():
    warn = scoop_audit.run(
        idea="Diffusion urban city layout benchmark", current_year=2026, search_local=False,
        extra_papers={"result": {"papers": [{"title": "Diffusion sampling for layout textures", "year": 2025}]}},
    )
    assert warn["status"] == "warn" and warn["yellow_count"] == 1 and not warn["stale_warning"]
    assert "预算" in warn["differentiation_questions"][0]
    out = scoop_audit.run(
        text="构建面向三维城市场景的世界模型布局基准",
        competitors=[{"title": "三维城市场景世界模型布局基准", "year": 2026},
                     {"title": "Wide angle synthesis", "notes": "high-overlap", "year": 2026}],
        search_local="false", current_year=2026,
    )
    assert out["red_count"] == 2
    assert "城市" in out["matrix_rows"][0]["overlap_keywords"]


@pytest.mark.parametrize("use_fts", [False, True])
def test_scoop_audit_local_db_and_no_creation(monkeypatch, tmp_path, use_fts):
    db = tmp_path / "papers odd name.db"
    monkeypatch.setenv("PAPERS_DB", str(db))
    payload = {"our_idea": "retrieval augmented generation memory benchmark", "current_year": 2026}
    missing = scoop_audit.run(**payload)
    assert not db.exists()
    assert missing["status"] == "warn"
    assert "NO_COMPETITORS_FOUND" in _findings(missing)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE papers (id TEXT, title TEXT, abstract TEXT, year INTEGER, venue TEXT)")
        conn.execute("INSERT INTO papers VALUES (?, ?, ?, ?, ?)",
                     ("2601.12345", "Memory retrieval augmented generation benchmark", "", 2026, "ICLR"))
        if use_fts:
            conn.execute("CREATE VIRTUAL TABLE papers_fts USING fts5(title, abstract, paper_id UNINDEXED)")
            conn.execute("INSERT INTO papers VALUES (?, ?, ?, ?, ?)",
                         ("2602.12345", "Off-index memory retrieval", "", 2026, "ICLR"))
            conn.execute("INSERT INTO papers_fts SELECT title, abstract, id FROM papers WHERE id = '2601.12345'")
        conn.commit()
    found = scoop_audit.run(**payload)
    assert found["total_analyzed"] == 1
    assert found["matrix_rows"][0]["source"] == "ICLR"
    assert not found["stale_warning"]
    assert scoop_audit.run(search_local=False)["status"] == "fail"


def test_scoop_audit_reads_arxiv_ids_in_plain_notes():
    result = scoop_audit.run(idea="Layout generation", current_year=2020, search_local=False,
                             competitors="A layout work arXiv:2001.12345v1; arXiv:2001.12345v2")
    assert result["total_analyzed"] == 1
    assert result["matrix_rows"][0]["arxiv_id"] == "2001.12345"
    assert result["matrix_rows"][0]["year"] == 2020 and not result["stale_warning"]


def test_scoop_ignores_workflow_placeholders_without_losing_valid_papers():
    from workflows.engine import _resolve

    skipped = _resolve("${steps.arxiv_search.result}", {"steps": {"arxiv_search": {"skipped": True}}})
    placeholders = [
        "<missing>", " 未解析 ", "${steps.arxiv_search.result}", skipped, "None", "null", "[]", "{}",
        {"error": "network unavailable", "title": "Fake paper", "results": [{"title": "Also fake"}]},
        {"skipped": True, "title": "Skipped search"}, {"title": "<missing>"}, {"results": "<missing>"},
    ]
    no_papers = scoop_audit.run(idea="scene layout", competitors=placeholders, extra_papers=skipped,
                                search_local=False)
    assert no_papers["status"] == "warn" and no_papers["total_analyzed"] == 0
    assert no_papers["hint"] == _findings(no_papers)["NO_COMPETITORS_FOUND"]["message"]
    valid = {"title": "City hydrology", "year": 2026}
    result = scoop_audit.run(idea="scene layout", competitors="<missing>\n未解析",
                             extra_papers={"results": [*placeholders, valid]}, search_local=False, current_year=2026)
    assert [row["title"] for row in result["matrix_rows"]] == [valid["title"]]
    failure = scoop_audit.run(search_local=False)
    assert failure["hint"] == _findings(failure)["MISSING_IDEA"]["message"]


def test_scoop_searches_spaced_chinese_fts_even_with_english_hits(monkeypatch, tmp_path):
    from indexer.search import cjk_segment

    db = tmp_path / "bilingual.db"
    monkeypatch.setenv("PAPERS_DB", str(db))
    chinese = "城市场景几何布局生成"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, year INTEGER)")
        conn.execute("CREATE VIRTUAL TABLE papers_fts USING fts5(title, abstract, paper_id UNINDEXED)")
        indexed = [("2601.12345", chinese, "", 2026), ("2602.12345", "Benchmark for sound perception", "", 2026)]
        conn.executemany("INSERT INTO papers VALUES (?, ?, ?, ?)",
                         [*indexed, ("2603.12345", f"复述{chinese}", "", 2026)])
        conn.executemany("INSERT INTO papers_fts VALUES (?, ?, ?)",
                         [(cjk_segment(title), cjk_segment(abstract), pid) for pid, title, abstract, _ in indexed])
        conn.commit()
    result = scoop_audit.run(idea=f"{chinese} benchmark", max_competitors=2, current_year=2026)
    assert [row["arxiv_id"] for row in result["matrix_rows"]] == ["2601.12345", "2602.12345"]
    assert result["status"] == "fail" and result["hint"] == _findings(result)["RED_COLLISION"]["message"]


_HANDOFF = dict(
    project_title="城市场景", objective="在固定预算下比较场景布局误差",
    target_workspace="/lab/worktrees/city", compute_target="lab-gpu",
    frozen_specs='["design-v1.md", "metric_freeze.md"]',
    split_boundary="第一篇仅评估布局；生成质量留到第二篇",
    next_steps="固定测试切分; 运行三种子基线; 导出带置信区间的结果表; 归档运行日志",
    notes="已录入arXiv:2501.12345，并保留论文的数据设定。",
)


def test_workspace_handoff_golden():
    out = workspace_handoff.run(**_HANDOFF)
    assert out == workspace_handoff.run(**_HANDOFF)
    assert out["status"] == "pass" and out["readiness_score"] == 100
    assert not out["blockers"] and not out["warnings"]
    assert all(gate["passed"] for gate in out["checklist"].values())
    assert len(out["checklist"]) == 6
    assert out["handoff_manifest"]["filename"] == "HANDOFF.md"
    assert out["handoff_manifest"]["compute_target"] == "lab-gpu"
    markdown = out["handoff_markdown"]
    assert markdown.startswith("# 工作区交接文档（Handoff Pack）\n")
    for heading in ["课题定位与越界红线", "文献底座与前期分析快照", "冻结规格与已批计划",
                    "完备性体检与未闭环提醒", "目标工作区与算力环境", "下一工作区立刻执行的 3 步验收动作"]:
        assert heading in markdown
    assert "3. 导出带置信区间的结果表" in markdown and "归档运行日志" in markdown


def test_workspace_handoff_missing_workspace_specs_and_project():
    out = workspace_handoff.run(**dict(_HANDOFF, target_workspace=None, frozen_specs=[],
                                       notes="arXiv:2501.12345；指标冻结契约参见存档。"))
    assert out["status"] == "warn" and out["readiness_score"] == 67
    assert not out["blockers"]
    assert not out["checklist"]["approved_plan_or_spec"]["passed"]
    assert not out["checklist"]["workspace_and_compute_target"]["passed"]
    assert len(out["warnings"]) == 2
    assert out["hint"] == out["warnings"][0]
    incomplete = workspace_handoff.run()
    assert incomplete["status"] == "fail" and incomplete["hint"] == incomplete["blockers"][0]

    unavailable = workspace_handoff.run(project_id="f" * 32, **_HANDOFF)
    assert unavailable["status"] == "warn" and unavailable["readiness_score"] == 100
    assert unavailable["project_snapshot"]["state"] in {"missing", "unavailable"}
    assert unavailable["handoff_manifest"]["project_title"] == _HANDOFF["project_title"]


def test_workspace_notes_do_not_count_unfinished_metric_freeze_or_todo():
    result = workspace_handoff.run(**dict(_HANDOFF, frozen_specs="design.md", next_steps="TODO;待定",
                                          notes="arXiv:2501.12345；指标尚未冻结。"))
    assert not result["checklist"]["metric_freeze_declared"]["passed"]
    assert not result["checklist"]["next_actionable_steps"]["passed"]
    assert "建议验收" in result["handoff_markdown"]


def test_project_backed_handoff_and_scoop(monkeypatch):
    from app.backend.project_papers import PaperShelfStore
    from app.backend.research_plans import PlanStore, encode, goal
    from app.backend.research_projects import ProjectStore
    from core.paths import data_path
    from reading.idea_validator import HISTORY
    from reading.matrix import save_matrix

    pid, plan_id = "a" * 32, "b" * 32
    project = ProjectStore().create({"title": "Memory benchmark", "objective": "Measure memory retrieval",
                                     "request_id": pid})
    with PaperShelfStore().connection() as conn:
        conn.execute("INSERT INTO project_tasks VALUES (?,?,?,?)", (pid, "e" * 32, "Saved task", 1.0))
        conn.execute("INSERT INTO project_papers VALUES (?,?,?,?,?,?,?,?)",
                     (pid, "2609.12345", "Memory retrieval benchmark", "", "read", "active", 1.0, 1.0))
        conn.execute("INSERT INTO project_papers VALUES (?,?,?,?,?,?,?,?)",
                     (pid, "2609.54321", "Removed candidate", "", "unread", "removed", 2.0, 2.0))
    plans = PlanStore()
    body = {"rationale": "固定对照口径，见 metric_freeze.md", "steps": [
        {"title": "Run baseline", "instructions": "Evaluate the frozen split", "output": "baseline.json",
         "acceptance": "Report the agreed metrics", "workflow": "manual"},
    ]}
    with plans.projects.connection() as conn:
        plans._prepare(conn)
        conn.execute("INSERT INTO research_plans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            plan_id, pid, "approved", 1, encode(goal(project)), encode(body),
            encode(dict(mode="manual", provider="", model="", edited=False)), "1" * 64, "2" * 64,
            encode(["c" * 32]), 1.0, 1.0, "",
        ))
    with closing(sqlite3.connect(data_path("assistant_state.db"))) as conn:
        save_matrix(conn, dict(matrix_id="matrix-1", project_id=pid, title="Prior-art matrix", paper_ids=[],
                               dimensions=[], model="", created_at="2026-01-01"))
        for index, linked in enumerate((pid, "d" * 32)):
            HISTORY.save(conn, dict(validation_id=f"validation-{index}", project_id=linked, title="Check",
                                    verdict="go", mode="rules", prior_art_count=1, kill_test={"goal": "fail fast"}))

    connect = sqlite3.connect

    def read_only_connect(path, **kwargs):
        assert kwargs.get("uri") is True and path.endswith("?mode=ro")
        conn = connect(path, **kwargs)
        conn.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in {
            sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
        } else sqlite3.SQLITE_DENY)
        return conn

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", read_only_connect)
        out = workspace_handoff.run(project_id=pid, target_workspace="/lab/workspace")
    assert out["status"] == "pass"
    assert out["project_snapshot"]["project"]["tasks"][0]["title_at_link"] == "Saved task"
    assert not data_path("tasks.db").exists() and not data_path("workflow_history.db").exists()
    assert out["project_snapshot"]["unavailable_sources"] == []
    manifest = out["handoff_manifest"]
    assert manifest["project_title"] == project["title"]
    assert manifest["shelf_paper_ids"] == ["2609.12345"] and manifest["approved_plan_ids"] == [plan_id]
    assert manifest["matrix_ids"] == ["matrix-1"] and manifest["validation_ids"] == ["validation-0"]
    assert "验收 Report the agreed metrics" in manifest["next_steps"][0]
    scoop = scoop_audit.run(project_id=pid, our_idea="Memory retrieval benchmark", search_local=False,
                            current_year=2026)
    assert scoop["red_count"] == scoop["total_analyzed"] == 1
    assert scoop["matrix_rows"][0]["title"] == "Memory retrieval benchmark"
    assert not scoop["stale_warning"]
    absent = workspace_handoff.run(project_id="f" * 32, **_HANDOFF)
    assert absent["project_snapshot"]["state"] == "missing"


@pytest.mark.parametrize("summary", [{}, {"title": "Missing ID"}, [], {"validation_id": "other"}])
def test_workspace_handoff_degrades_corrupt_validation_rows(summary):
    from app.backend.research_projects import ProjectStore
    from core.paths import data_path
    from reading.idea_validator import HISTORY

    pid = "a" * 32
    ProjectStore().create({"title": "Research", "objective": "Evaluate methods", "request_id": pid})
    with closing(sqlite3.connect(data_path("assistant_state.db"))) as conn:
        HISTORY.save(conn, dict(validation_id="validation-1", project_id=pid, title="Valid before corruption",
                                verdict="go", mode="rules", prior_art_count=1))
        conn.execute("UPDATE idea_validations SET summary = ?", (json.dumps(summary),))
        conn.commit()
    out = workspace_handoff.run(project_id=pid, **_HANDOFF)
    assert out["status"] == "warn" and out["readiness_score"] == 100
    assert out["project_snapshot"]["state"] == "available"
    assert "latest_validations" in out["project_snapshot"]["unavailable_sources"]
    assert out["handoff_manifest"]["validation_ids"] == []
    assert "Idea 验证" in out["hint"]


def test_registration_smoke_and_slash_to_workflow_calls():
    from app.backend.chat import _build_slash_payload, run_slash_command
    from skills.registry import SkillRegistry
    from workflows.engine import _resolve

    skills_dir = Path(__file__).resolve().parents[1]
    registry = SkillRouterRegistry()
    assert registry.scan() > 0
    definitions = SkillRegistry.from_dir(skills_dir)
    payloads = {
        "metric_freeze": {"metrics": "IoU; accuracy", "significance_test": "paired t-test"},
        "human_eval_kit": {"n_items": 2, "attention_checks": 0, "pack_nonce": "registry-replay"},
        "scoop_audit": {"idea": "city layout", "search_local": False, "current_year": 2026},
        "workspace_handoff": _HANDOFF,
    }
    for name, payload in payloads.items():
        assert name in registry.list_skills()
        assert registry.category_for(name) == CATEGORY_MAP[name] == "research"
        assert set(definitions.get(name).inputs["properties"]) == set(registry.get_metadata(name)["inputs"])
        result = registry.dispatch(name, dict(payload, unrelated="ignore"))
        assert result["result"]["status"] in {"pass", "warn"}
        assert result["result"] == registry.call(name, **payload)
    slash = _build_slash_payload(registry, "metric_freeze", "PSNR ↑; Layout IoU ↑")
    assert slash == {"text": "PSNR ↑; Layout IoU ↑"}
    result = registry.dispatch("metric_freeze", slash)["result"]
    assert [metric["name"] for metric in result["normalized_spec"]["primary_metrics"]] == ["PSNR", "Layout IoU"]
    chat = run_slash_command("metric_freeze", "PSNR ↑; Layout IoU ↑", reg=registry)
    assert chat["ok"] and result["spec_hash"] in chat["markdown"]
    workflow_context = {"steps": {"draft": {"result": ["IoU", "Accuracy"]},
                                  "radar": {"result": [{"title": "New geometry benchmark", "year": 2026}]}}}
    metrics = _resolve("${steps.draft.result}", workflow_context)
    papers = _resolve("${steps.radar.result}", workflow_context)
    assert registry.call("metric_freeze", metrics=metrics, significance_test="CI")["status"] == "pass"
    assert registry.call("scoop_audit", our_idea="geometry benchmark", extra_papers=papers,
                         current_year=2026, search_local=False)["total_analyzed"] == 1
