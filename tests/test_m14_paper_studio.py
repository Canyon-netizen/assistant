import io
import json
import os
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import paper_studio_api as studio

API = "/api/paper-studio/manuscripts"
BIB = """@inproceedings{bench.2026, title={A geometric benchmark}, author={Lee, Mei}, year={2026}}
@article{dupe, title={First}}
@article{dupe, title={Second}} @misc{unused, title={Unused}}
@string{venue = "CVPR"}
"""
SEED = {
    "abstract": r"We reach SOTA. Height MAE: 0.24 and O-IoU = 70%. \citep{bench.2026, missing}",
    "introduction": "First to report this, see Fig. 3. First to test this\n" + r"\citet{bench.2026}.",
    "method": "We compare methods.\nTODO, [待实测], " + r"\placeholder{TBD}" + " and XXX.",
    "experiments": r"Height  MAE ≈ 0.20, o-iou: 0.7. R@1: 40% and R@10: 85\%.",
    "limitations": "R@1: 35%. R@10: 85.0%. 本文完全解决这一问题。详见表 1。",
}


@pytest.fixture
def client_factory(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))

    def make(llm_factory=None, **kwargs):
        app = FastAPI()
        studio.register_paper_studio_routes(app, llm_factory=llm_factory)
        return TestClient(app, **kwargs)

    return make


@pytest.fixture
def client(client_factory):
    return client_factory()


def create(client, **body):
    response = client.post(API, json=body)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    row = response.json()["manuscript"]
    return API + "/" + row["id"], row


def apply(client, url, **changes):
    payload = {"section": "abstract", "target_excerpt": "old", "proposed_replacement": "new",
               "reason": "核对后更新", "expected_revision": 1}
    return client.post(url + "/apply-diff", json={**payload, **changes})


def test_crud_project_scope_lf_and_optimistic_revision(client, client_factory, tmp_path):
    url, row = create(client, title="ArchContract", venue="CVPR", project_id="pr-01",
                      sections={"method": "a\r\nb\rc"}, bibtex="@misc{a,\r\ntitle={A}}")
    _, unbound = create(client)
    assert re.fullmatch(r"ms_[A-Za-z0-9_-]+", row["id"])
    assert tuple(row["sections"]) == studio.SECTIONS
    assert row["sections"]["method"] == "a\nb\nc"
    assert row["revision"] == 1 and row["undo_stack"] == []
    assert client.get(API, params={"project_id": "pr-01"}).json()["manuscripts"] == [row]
    assert client.get(API, params={"project_id": ""}).json()["manuscripts"] == [unbound]
    assert len(client.get(API).json()["manuscripts"]) == 2

    receipt = client.put(url, json={"expected_revision": 1, "venue": "NeurIPS",
                                    "sections": {"abstract": "Text", "experiments": "Results"}})
    saved = receipt.json()["manuscript"]
    assert saved["revision"] == 2 and saved["updated_at"] >= row["updated_at"]
    assert saved["project_id"] == "pr-01" and saved["sections"]["method"] == "a\nb\nc"
    stale = client.put(url, json={"expected_revision": 1, "title": "stale"})
    assert stale.status_code == 409 and stale.headers["cache-control"] == "no-store"
    with client_factory() as second:
        assert second.get(url).json()["manuscript"] == saved
    contents = (tmp_path / "paper_studio" / "manuscripts.json").read_bytes()
    assert b"\r" not in contents and json.loads(contents)[row["id"]] == saved
    assert client.delete(url).status_code == 422
    assert client.delete(url, params={"expected_revision": 1}).status_code == 409
    assert client.get(url).json()["manuscript"] == saved
    assert client.delete(url, params={"expected_revision": 2}).json() == {"status": "ok", "deleted": row["id"]}
    assert client.get(url).status_code == 404
    assert client.delete(url, params={"expected_revision": 2}).status_code == 404


@pytest.mark.parametrize("headers", [
    {"origin": "https://external.invalid"},
    {"host": "external.invalid"},
    {"sec-fetch-site": "same-site"},
    {"sec-fetch-site": "cross-site"},
    {"forwarded": "for=127.0.0.1"},
    {"x-forwarded-for": "127.0.0.1"},
])
def test_local_guard_precedes_body_and_disables_caching(client, headers):
    response = client.post(API, content="invalid-json", headers={**headers, "content-type": "application/json"})
    assert response.status_code == 403 and response.headers["cache-control"] == "no-store"


def test_real_loopback_peer_host_and_origin(client_factory):
    with client_factory(base_url="http://127.0.0.1:7860", client=("127.0.0.1", 20000)) as client:
        result = client.get(API, headers={"origin": "http://127.0.0.1:7860", "sec-fetch-site": "same-origin"})
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert client.get(API, headers={"origin": "http://127.0.0.1:7861"}).status_code == 403
        wrong_method = client.patch(API)
        assert wrong_method.status_code == 405 and wrong_method.headers["cache-control"] == "no-store"
    with client_factory(base_url="http://localhost", client=("192.0.2.2", 20000)) as remote:
        assert remote.get(API).status_code == 403


def test_validation_does_not_echo_private_text_keys_or_nonfinite_input(client):
    url, _ = create(client)
    for response in [
        client.put(url, content='{"expected_revision":1e999,"title":"private sentence"}',
                   headers={"Content-Type": "application/json"}),
        client.post(API, json={"private sentence": "text"}),
        client.post(API, json={"sections": {"private sentence": ["private sentence"]}}),
        client.post(url + "/redteam", json={"section": "private sentence"}),
        client.get(url + "/export", params={"format": "private sentence"}),
        client.get(API + "/invalid!"),
        client.get(API, params={"project_id": "../private sentence"}),
    ]:
        assert response.status_code == 422, response.text
        assert response.headers["cache-control"] == "no-store"
        assert "private sentence" not in response.text and '"input":' not in response.text


def test_deterministic_audit_locations_conflicts_and_draft_overrides(client):
    url, original = create(client, sections=SEED, bibtex=BIB)
    outcome = client.post(url + "/audit")
    assert outcome.headers["cache-control"] == "no-store"
    assert outcome.json() == client.post(url + "/audit", json={}).json()
    audit = outcome.json()["audit"]
    citations = audit["citations"]
    assert citations["defined_keys"] == ["bench.2026", "dupe", "unused"]
    assert citations["used_keys"] == ["bench.2026", "missing"]
    assert citations["missing_keys"] == ["missing"]
    assert citations["unused_keys"] == ["dupe", "unused"]
    assert citations["duplicate_keys"] == ["dupe"]
    assert citations["missing_occurrences"][0]["section"] == "abstract"
    assert [item["marker"] for item in audit["placeholders"]] == [
        "TODO", "[待实测]", r"\placeholder{TBD}", "XXX",
    ]
    assert all(item["section"] == "method" and item["line"] == 2 and item["marker"] in item["snippet"]
               for item in audit["placeholders"])
    conflicts = {conflict["metric"]: conflict["occurrences"] for conflict in audit["numerical_consistency"]}
    assert set(conflicts) == {"Height MAE", "R@1"}
    assert [(item["section"], item["value"]) for item in conflicts["Height MAE"]] == [
        ("abstract", "0.24"), ("experiments", "0.20"),
    ]
    assert [(item["section"], item["phrase"]) for item in audit["unsupported_claims"]] == [
        ("abstract", "SOTA"), ("limitations", "完全解决"),
    ]
    assert audit["section_summary"]["abstract"]["issue_count"] == 3
    assert audit["section_summary"]["method"]["issue_count"] == 4
    assert audit["section_summary"]["bibtex"]["issue_count"] == 1
    assert all(audit["section_summary"][key]["word_count"] > 0 for key in ("abstract", "method", "limitations"))

    overridden = client.post(url + "/audit", json={"sections": {"abstract": "SOTA, see Table 2. Height MAE: 0.20"},
                                                  "bibtex": ""}).json()["audit"]
    assert overridden["citations"]["missing_keys"] == ["bench.2026"]
    assert not overridden["citations"]["duplicate_keys"]
    assert [item["metric"] for item in overridden["numerical_consistency"]] == ["R@1"]
    assert overridden["section_summary"]["abstract"]["issue_count"] == 0
    assert client.get(url).json()["manuscript"] == original


def test_review_fallback_has_applicable_diffs_and_apply_undo_audit(client_factory):
    def forbidden_factory():
        pytest.fail("use_llm=false 调用了模型工厂")

    client = client_factory(forbidden_factory)
    url, row = create(client, sections=SEED, bibtex=BIB)
    result = client.post(url + "/redteam", json={"section": "abstract"}).json()
    assert result["mode"] == "deterministic_fallback" and result["revision"] == 1
    assert len(result["critiques"]) == 3
    for critique in result["critiques"]:
        assert row["sections"]["abstract"].count(critique["target_excerpt"]) == 1
        assert critique["target_excerpt"] != critique["proposed_replacement"]
        assert "--- a/abstract.tex\n+++ b/abstract.tex\n@@" in critique["diff_text"]
        assert "\n-" in critique["diff_text"] and "\n+" in critique["diff_text"]
    citation = next(item for item in result["critiques"] if item["target_excerpt"].startswith(r"\citep"))
    assert r"\citep{bench.2026}" in citation["proposed_replacement"]
    payload = {key: value for key, value in citation.items() if key != "diff_text"}
    response = apply(client, url, **payload)
    assert response.status_code == 200, response.text
    patched = response.json()
    assert patched["manuscript"]["revision"] == 2
    assert patched["manuscript"]["undo_stack"][0]["previous_text"] == row["sections"]["abstract"]
    assert not patched["audit"]["citations"]["missing_keys"]
    assert apply(client, url, **payload).status_code == 409

    assert client.post(url + "/undo", json={"expected_revision": 1}).status_code == 409
    undone = client.post(url + "/undo", json={"expected_revision": 2}).json()
    assert undone["manuscript"]["sections"] == row["sections"]
    assert undone["manuscript"]["revision"] == 3 and not undone["manuscript"]["undo_stack"]
    assert undone["audit"]["citations"]["missing_keys"] == ["missing"]
    assert client.post(url + "/undo").status_code == 422
    assert client.post(url + "/undo", json={}).status_code == 422
    assert client.post(url + "/undo", json={"expected_revision": 2}).status_code == 409
    assert client.post(url + "/undo", json={"expected_revision": 3}).status_code == 409


class Reviewer:
    def __init__(self, content):
        self.content = content
        self.calls = []

    def chat(self, system, user):
        self.calls.append((system, json.loads(user)))
        return self.content


def test_governed_model_path_uses_section_exact_grounding(client_factory, monkeypatch):
    from app.backend import chat
    from app.backend.llm_runtime import LLMTarget

    critique = {"target_excerpt": "The notation is given.", "proposed_replacement": "We define the notation here.",
                "reason": "明确术语出处"}
    reviewer = Reviewer(json.dumps({"critiques": [critique]}))
    target = LLMTarget("ollama", "test-model", "http://localhost:11434/v1", "ollama")
    monkeypatch.setattr(LLMTarget, "from_settings", lambda _: target)
    monkeypatch.setattr(LLMTarget, "build_client", lambda *_: (reviewer, ""))

    def governed(*, _base_client):
        assert _base_client is reviewer
        return reviewer, ""

    monkeypatch.setattr(chat, "build_governed_llm_client", governed)
    client = client_factory()
    text = "The notation is given.\nIt describes a box."
    url, _ = create(client, sections={"method": text})
    result = client.post(url + "/redteam", json={"section": "method", "reviewer_persona": "strict_geometry",
                                                "use_llm": True}).json()
    assert result["mode"] == "llm"
    assert result["critiques"][0] == {**critique, "diff_text": (
        "--- a/method.tex\n+++ b/method.tex\n@@ -1,2 +1,2 @@\n-The notation is given.\n"
        "+We define the notation here.\n It describes a box.\n\\ No newline at end of file\n"
    )}
    assert "几何" in reviewer.calls[0][0] and reviewer.calls[0][1] == {"section": "method", "text": text}


@pytest.mark.parametrize("content", [
    "not JSON",
    json.dumps({"critiques": [{"target_excerpt": "invented", "proposed_replacement": "new", "reason": "reason"}]}),
    json.dumps({"critiques": [{"target_excerpt": "TODO", "proposed_replacement": {"nested": 1}, "reason": "reason"}]}),
    json.dumps({"critiques": [{"target_excerpt": "TODO", "proposed_replacement": "x", "reason": "ambiguous"}]}),
])
def test_invalid_or_ambiguous_model_output_falls_back(client_factory, content):
    client = client_factory(lambda: Reviewer(content))
    url, _ = create(client, sections={"abstract": "We reach SOTA.\nTODO one.\nTODO two."})
    result = client.post(url + "/redteam", json={"section": "abstract", "use_llm": True,
                                                "allow_remote_llm": True}).json()
    assert result["mode"] == "deterministic_fallback"
    assert len(result["critiques"]) == 3


def test_unavailable_model_falls_back_and_empty_model_review_is_success(client_factory):
    unavailable = client_factory(lambda: (None, "模型不可用"))
    url, _ = create(unavailable, sections={"abstract": "We reach SOTA."})
    assert unavailable.post(url + "/redteam", json={"section": "abstract",
                                                     "use_llm": True}).json()["mode"] == "deterministic_fallback"
    empty = client_factory(lambda: Reviewer('{"critiques":[]}'))
    result = empty.post(url + "/redteam", json={"section": "abstract", "use_llm": True,
                                               "allow_remote_llm": True}).json()
    assert result["mode"] == "llm" and result["critiques"] == []


def test_repeated_missing_citations_get_distinct_grounded_context(client):
    url, _ = create(client, sections={"abstract": "A " + r"\cite{key}" + "\nB " + r"\cite{key}"})
    result = client.post(url + "/redteam", json={"section": "abstract", "use_llm": False}).json()
    assert [item["target_excerpt"] for item in result["critiques"]] == [r"A \cite{key}", r"B \cite{key}"]


def test_apply_rejects_absent_exact_and_overlapping_ambiguous_targets(client):
    url, row = create(client, sections={"abstract": "old old aaa"})
    for target in ("old", "missing", "aa"):
        refusal = apply(client, url, target_excerpt=target)
        assert refusal.status_code == 409 and refusal.headers["cache-control"] == "no-store"
    assert client.get(url).json()["manuscript"] == row


def test_concurrent_revision_and_failed_atomic_write_preserve_existing_snapshot(client, monkeypatch):
    url, _ = create(client, sections={"abstract": "old"})
    gate = Barrier(2)

    def submit(new_text):
        gate.wait(timeout=5)
        return apply(client, url, proposed_replacement=new_text)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, ("first", "second")))
    assert sorted(result.status_code for result in results) == [200, 409]
    saved = client.get(url).json()["manuscript"]
    assert saved["revision"] == 2 and len(saved["undo_stack"]) == 1

    def fail(*args):
        raise OSError("private manuscript path")

    monkeypatch.setattr(studio, "atomic_json_write", fail)
    response = client.post(url + "/undo", json={"expected_revision": 2})
    assert response.status_code == 503 and response.headers["cache-control"] == "no-store"
    assert "private manuscript" not in response.text
    assert client.get(url).json()["manuscript"] == saved


def test_undo_is_bounded_and_does_not_overwrite_manual_section_edits(client):
    url, _ = create(client, sections={"abstract": "v0", "method": "old method"})
    for index in range(22):
        result = apply(client, url, expected_revision=index + 1, target_excerpt=f"v{index}",
                       proposed_replacement=f"v{index + 1}").json()
        assert len(result["manuscript"]["undo_stack"]) == min(index + 1, 20)
    assert result["manuscript"]["undo_stack"][0]["previous_text"] == "v2"
    changed = client.put(url, json={"expected_revision": 23, "sections": {"method": "new method"}}).json()
    assert len(changed["manuscript"]["undo_stack"]) == 20
    reverted = client.post(url + "/undo", json={"expected_revision": 24}).json()["manuscript"]
    assert reverted["sections"]["abstract"] == "v21" and reverted["sections"]["method"] == "new method"
    manual = client.put(url, json={"expected_revision": reverted["revision"], "sections": {"abstract": "manual"}})
    assert manual.json()["manuscript"]["undo_stack"] == []
    assert client.post(url + "/undo", json={"expected_revision": 26}).status_code == 409
    assert client.get(url).json()["manuscript"]["sections"]["abstract"] == "manual"


def test_export_json_and_zip_preserve_tex_and_bibliography(client):
    bib = "@article{source,title={Geometric methods},author={Lee, Meilin},year={2026}}\n"
    url, _ = create(client, title="A & B_1", sections={
        "abstract": r"Accuracy: 98% using $x_1 = 2$ \citep{source}.",
        "method": "### Protocol\n**Baseline:** " + r"\placeholder{TBD}. Use **LaTeX**.",
    }, bibtex=bib)
    text = client.get(url + "/export?format=json").json()
    assert text["filename_stem"] == "A-B_1"
    assert text["mode"] == "safe" and text["revision"] == 1
    tex = text["main_tex"]
    for fragment in (r"\documentclass[11pt]{article}", r"\title{A \& B\_1}", r"\begin{abstract}",
                     r"98\% using $x_1 = 2$ \citep{source}.", r"\section{Method}", r"\paragraph{Protocol}",
                     r"\textbf{Baseline:}", r"\placeholder{TBD}", r"\bibliography{references}", r"\end{document}"):
        assert fragment in tex
    assert r"\section{Experiments}" not in tex
    zipped = client.get(url + "/export?format=zip&mode=safe&expected_revision=1")
    assert zipped.headers["content-type"] == "application/zip"
    assert zipped.headers["content-disposition"] == 'attachment; filename="A-B_1.zip"'
    assert zipped.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(zipped.content)) as archive:
        assert archive.namelist() == ["main.tex", "references.bib"]
        assert archive.read("main.tex") == tex.encode()
        assert archive.read("references.bib") == text["references_bib"].encode() == bib.encode()


def test_injected_unknown_remote_model_requires_strict_consent_and_matching_disclosure(client_factory):
    reviewer = Reviewer('{"critiques":[]}')
    reviewer.provider = "remote-provider"
    reviewer.model = "reviewer-v1"
    reviewer.api_key = "independent-test-secret"
    reviewer.base_url = "https://example.invalid/private-token"
    client = client_factory(lambda: reviewer)
    url, _ = create(client, sections={"abstract": "Unpublished draft", "method": "Unselected draft"})
    disclosure_url = "/api/paper-studio/llm-disclosure"
    response = client.get(disclosure_url)
    assert response.headers["cache-control"] == "no-store"
    assert client.get(disclosure_url, headers={"origin": "https://outside.invalid"}).status_code == 403
    info = response.json()["llm_disclosure"]
    assert info["provider"] == "remote-provider" and info["model"] == "reviewer-v1"
    assert info["is_remote"] is True and info["relay_may_escalate_remote"] is False
    assert reviewer.api_key not in response.text and reviewer.base_url not in response.text
    model = {"section": "abstract", "use_llm": True, "disclosure_id": info["disclosure_id"]}
    assert client.post(url + "/redteam", json=model).status_code == 403
    assert client.post(url + "/redteam", json={**model, "allow_remote_llm": "true"}).status_code == 422
    assert client.post(url + "/redteam", json={**model, "allow_remote_relay": True}).status_code == 403
    assert client.post(url + "/redteam", json={**model, "allow_remote_llm": True,
                                               "expected_revision": 2}).status_code == 409
    assert not reviewer.calls

    reviewer.model = "reviewer-v2"
    assert client.post(url + "/redteam", json={**model, "allow_remote_llm": True}).status_code == 412
    assert not reviewer.calls
    model["disclosure_id"] = client.get(disclosure_url).json()["llm_disclosure"]["disclosure_id"]
    result = client.post(url + "/redteam", json={**model, "allow_remote_llm": True, "expected_revision": 1})
    assert result.status_code == 200 and result.json()["mode"] == "llm"
    assert len(reviewer.calls) == 1
    assert reviewer.calls[0][1] == {"section": "abstract", "text": "Unpublished draft"}


@pytest.mark.parametrize("provider, base_url, model, remote", [
    ("ollama", "http://localhost:11434/v1", "local-model", False),
    ("llama_cpp", "http://[::1]:8080/v1", "local-model", False),
    ("local", "http://127.0.0.2:8080/v1", "local-model", False),
    ("ollama", "https://example.invalid/v1", "local-model", True),
    ("ollama", "http://127.0.0.1:11434/v1", "model:cloud", True),
    ("openai", "http://127.0.0.1:8080/v1", "some-model", True),
])
def test_configured_disclosure_checks_provider_and_url(client, monkeypatch, provider, base_url, model, remote):
    from app.backend import chat
    from app.backend.llm_runtime import LLMTarget

    reviewer = Reviewer('{"critiques":[]}')
    target = LLMTarget(provider, model, base_url, "private-key")
    monkeypatch.setattr(LLMTarget, "from_settings", lambda _: target)
    monkeypatch.setattr(LLMTarget, "build_client", lambda *_: (reviewer, ""))
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (reviewer, ""))
    url, _ = create(client, sections={"abstract": "Draft"})
    disclosure = client.get("/api/paper-studio/llm-disclosure").json()["llm_disclosure"]
    assert disclosure["provider"] == provider and disclosure["is_remote"] is remote
    result = client.post(url + "/redteam", json={"section": "abstract", "use_llm": True})
    assert result.status_code == (403 if remote else 200)
    assert len(reviewer.calls) == (0 if remote else 1)


def test_remote_relay_consent_is_separate_and_candidate_snapshot_cannot_expand(client, monkeypatch):
    from app.backend import chat
    from app.backend.llm_runtime import LLMTarget
    from core.budget_governor import BudgetGovernor
    from core.model_relay import ModelRelayRouter
    from core.runtime_relay_client import RelayBudgetLLMClient

    target = LLMTarget("ollama", "local-model", "http://localhost:11434/v1", "ollama")
    governor = BudgetGovernor()
    remote = {"provider": "remote", "model": "remote-model"}
    router = ModelRelayRouter([remote], governor=governor)
    calls = []

    class Local:
        def chat(self, system, user):
            calls.append("local")
            router.replace_chain([remote])
            raise TimeoutError("local request timed out")

    class Remote:
        def chat(self, system, user):
            calls.append("remote")
            return '{"critiques":[]}'

    primary = Local()
    monkeypatch.setattr(LLMTarget, "from_settings", lambda _: target)
    monkeypatch.setattr(LLMTarget, "build_client", lambda *_: (primary, ""))
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (
        RelayBudgetLLMClient(primary, target.provider, target.model, router, governor,
                             client_factory=lambda *_: Remote()), "",
    ))
    url, _ = create(client, sections={"abstract": "Draft"})
    model = {"section": "abstract", "use_llm": True}
    info = client.get("/api/paper-studio/llm-disclosure").json()["llm_disclosure"]
    assert info["relay_may_escalate_remote"] and info["relay_providers"] == ["remote"]
    blocked = client.post(url + "/redteam", json={**model, "allow_remote_llm": True})
    assert blocked.status_code == 403 and "接力" in blocked.json()["detail"]
    assert calls == []
    allowed = client.post(url + "/redteam", json={**model, "allow_remote_relay": True})
    assert allowed.status_code == 200 and allowed.json()["mode"] == "llm"
    assert calls == ["local", "remote"]

    calls.clear()
    router.replace_chain([])
    local_info = client.get("/api/paper-studio/llm-disclosure").json()["llm_disclosure"]
    assert local_info["relay_may_escalate_remote"] is False
    protected = client.post(url + "/redteam", json={**model, "disclosure_id": local_info["disclosure_id"]})
    assert protected.status_code == 200 and protected.json()["mode"] == "deterministic_fallback"
    assert calls == ["local"]


def test_windows_lock_uses_fixed_byte_and_releases_after_failed_transaction(client, monkeypatch, tmp_path):
    calls = []

    def locking(fd, mode, count):
        assert os.lseek(fd, 0, os.SEEK_CUR) == 0
        assert os.fstat(fd).st_size >= 1
        calls.append((mode, count))

    from core import io_utils
    monkeypatch.setattr(io_utils, "fcntl", None)
    monkeypatch.setattr(io_utils, "msvcrt", SimpleNamespace(LK_LOCK=1, LK_UNLCK=2, locking=locking))
    url, row = create(client)
    assert (tmp_path / "paper_studio" / "manuscripts.lock").read_bytes() == b"\0"
    assert client.delete(url, params={"expected_revision": 2}).status_code == 409
    assert calls == [(1, 1), (2, 1), (1, 1), (2, 1)]
    assert client.get(url).json()["manuscript"] == row


def test_fallback_offsets_only_replace_the_regex_occurrences(client):
    abstract = "  First test TODOs then TODO.\n   SOTA_reference achieves SOTA.  "
    url, _ = create(client, sections={"abstract": abstract})
    audit = client.post(url + "/audit").json()["audit"]
    for key, marker in [("placeholders", "TODO"), ("unsupported_claims", "SOTA")]:
        found, = audit[key]
        assert found["snippet"][found["start"]:found["end"]] == marker
        assert found["start"] == found["snippet"].rindex(marker)
    result = client.post(url + "/redteam", json={"section": "abstract"}).json()
    assert {item["proposed_replacement"].lstrip() for item in result["critiques"]} == {
        r"First test TODOs then \placeholder{核对数据来源并补齐本处证据}.",
        "SOTA_reference achieves potentially competitive performance.",
    }


def test_unicode_metric_and_claim_variants_pass_each_review_and_write_path(client):
    url, row = create(client, sections={"abstract": "İoU = 0.85. Fırst to test this. TODO.", "method": "IoU = 0.2."})
    audit = client.post(url + "/audit")
    assert audit.status_code == 200
    assert audit.json()["audit"]["numerical_consistency"] == []
    assert audit.json()["audit"]["unsupported_claims"] == []
    result = client.post(url + "/redteam", json={"section": "abstract"})
    assert result.status_code == 200
    critique, = result.json()["critiques"]
    patch = {key: val for key, val in critique.items() if key != "diff_text"}
    applied = apply(client, url, **patch)
    assert applied.status_code == 200
    assert not applied.json()["audit"]["numerical_consistency"]
    undone = client.post(url + "/undo", json={"expected_revision": 2})
    assert undone.status_code == 200 and undone.json()["manuscript"]["sections"] == row["sections"]


def test_audit_failure_cannot_commit_apply_or_undo(client, monkeypatch):
    url, initial = create(client, sections={"abstract": "old"})
    audited = []

    def fail(sections, bibtex):
        audited.append(sections["abstract"])
        raise RuntimeError("audit error")

    with monkeypatch.context() as failing:
        failing.setattr(studio, "_audit", fail)
        assert apply(client, url).status_code == 500
    assert client.get(url).json()["manuscript"] == initial
    saved = apply(client, url).json()["manuscript"]
    with monkeypatch.context() as failing:
        failing.setattr(studio, "_audit", fail)
        assert client.post(url + "/undo", json={"expected_revision": 2}).status_code == 500
    assert client.get(url).json()["manuscript"] == saved
    assert audited == ["new", "old"]


@pytest.mark.parametrize("method, suffix, values", [
    ("POST", None, {"title": "private-\ud800"}),
    ("PUT", "", {"expected_revision": 1, "sections": {"abstract": "private-\ud800"}}),
    ("POST", "/audit", {"bibtex": "private-\ud800"}),
    ("POST", "/apply-diff", {"expected_revision": 1, "section": "abstract", "target_excerpt": "old",
                             "proposed_replacement": "private-\ud800", "reason": "test"}),
])
def test_surrogate_input_returns_sanitized_422(client, method, suffix, values):
    url, row = create(client, sections={"abstract": "old"})
    path = API if suffix is None else url + suffix
    result = client.request(method, path, content=json.dumps(values), headers={"Content-Type": "application/json"})
    assert result.status_code == 422, result.text
    assert result.headers["cache-control"] == "no-store"
    assert "private-" not in result.text and "ud800" not in result.text
    assert client.get(url).json()["manuscript"] == row


def test_safe_export_neutralizes_active_tex_in_body_math_and_bibliography(client):
    payload = r"\write18 \input{/etc/passwd} \begin{verbatim}text\end{verbatim}"
    bibtex = '\n'.join((
        r'@preamble{"\input{/etc/passwd}"}',
        r'@PREAMBLE("\write18")',
        r'@string{event = "Safe venue"}',
        r'@article{benchmark, title={A title \input{/etc/passwd}}, journal=event, note="See {Section} 2"}',
    ))
    url, _ = create(client, bibtex=bibtex, sections={
        "abstract": payload + "\n" + r"$\write18$ $$\input{/etc/passwd}$$ \(\openin\) \[\directlua\]",
        "method": r"\placeholder{Evidence \input{/etc/passwd}} \citep{unsafe\input} \citep{benchmark}",
    })
    safe = client.get(url + "/export").json()
    raw = client.get(url + "/export?mode=raw").json()
    assert safe["mode"] == "safe" and raw["mode"] == "raw"
    assert payload in raw["main_tex"] and raw["references_bib"] == bibtex
    for command in (r"\write", r"\input", r"\openin", r"\directlua", r"\begin{verbatim}"):
        assert command not in safe["main_tex"] and command not in safe["references_bib"]
    assert "@preamble" not in safe["references_bib"].lower()
    assert "@article{benchmark" in safe["references_bib"] and '@string{event = "Safe venue"}' in safe["references_bib"]
    assert r"\placeholder{Evidence \textbackslash{}input\{/etc/passwd\}}" in safe["main_tex"]
    assert r"\citep{benchmark}" in safe["main_tex"] and r"\citep{unsafe" not in safe["main_tex"]


@pytest.mark.parametrize("mode", ["safe", "raw"])
def test_export_emphasis_preserves_inline_math_and_citations(client, mode):
    url, _ = create(client, sections={"abstract": (
        r"**Compare \citep{benchmark} with $x_1$.** *Compare \citet*{benchmark} with $x*y$.*"
        + " " + chr(96) + r"$x_1$ \citep{benchmark}" + chr(96)
    )})
    result = client.get(url + "/export", params={"mode": mode}).json()
    assert r"\textbf{Compare \citep{benchmark} with $x_1$.}" in result["main_tex"]
    assert r"\emph{Compare \citet*{benchmark} with $x*y$.}" in result["main_tex"]
    assert r"\texttt{\$x\_1\$ \textbackslash{}citep\{benchmark\}}" in result["main_tex"]


def test_zip_is_bound_to_preview_revision_and_export_mode(client):
    url, _ = create(client, sections={"abstract": r"Old \textbf{draft}."})
    preview = client.get(url + "/export", params={"mode": "raw"}).json()
    bound = {"format": "zip", "mode": preview["mode"], "expected_revision": preview["revision"]}
    receipt = client.get(url + "/export", params=bound)
    with zipfile.ZipFile(io.BytesIO(receipt.content)) as package:
        assert package.read("main.tex").decode() == preview["main_tex"]
    assert client.put(url, json={"expected_revision": 1, "sections": {"abstract": "New draft."}}).status_code == 200
    stale = client.get(url + "/export", params=bound)
    assert stale.status_code == 409 and stale.headers["cache-control"] == "no-store"
    assert client.get(url + "/export", params={"mode": "invalid"}).status_code == 422
    assert client.get(url + "/export", params={"expected_revision": 0}).status_code == 422
