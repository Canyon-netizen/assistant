import json
import stat
from dataclasses import asdict
from io import BytesIO
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import assets_api, chat, session
from app.backend.session import SessionStore
from core.assets.archives import preview_skill_archive
from core.assets.schema import AssetPackage, AssetSecurityError, canonical_asset_hash
from core.assets.store import AssetStore


_PATH = "/api/assets/import/skill-archive"
_ASSET = "/api/assets/skill/lab-notes"
_HEADER = "---\nname: lab-notes\ndescription: 实验记录整理\n---\n"
_BODY = "用条件、结果和下一步三个栏目重新整理记录。"
_FILE = "references/layout.md"
_BINARY_FILE = "references/figure.png"
_BINARY = b"\x89PNG\x00\xff"


def package(*entries):
    out = BytesIO()
    with ZipFile(out, "w", compression=ZIP_DEFLATED) as archive:
        for path, content in entries:
            archive.writestr(path, content)
    return out.getvalue()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    store = AssetStore(tmp_path / "assets")
    sessions = SessionStore(tmp_path / "sessions")
    monkeypatch.setattr(assets_api, "_STORE", store)
    monkeypatch.setattr(chat, "get_store", lambda: sessions)
    app = FastAPI()
    assets_api.register_assets_routes(app, store=store)
    chat.register_chat_routes(app)
    return TestClient(app, base_url="http://127.0.0.1"), store, sessions


def test_archive_import_export_and_backwards_hash(setup):
    client, store, _ = setup
    incoming = package(("lab/SKILL.md", _HEADER + _BODY), ("lab/" + _FILE, "列出输入与输出"),
                       ("lab/" + _BINARY_FILE, _BINARY))
    summary = client.post(_PATH, content=incoming).json()["items"][0]
    assert summary["can_commit"] and summary["body"] == _BODY and summary["files"] == sorted([_FILE, _BINARY_FILE])
    assert store.list_assets() == []
    target = {"selection": summary["selection"], "expected_hash": summary["hash"]}
    assert client.post(_PATH, params={**target, "expected_hash": "changed"}, content=incoming).status_code == 409
    saved = client.post(_PATH, params=target, content=incoming).json()["asset"]
    assert saved["files"][_FILE] == "列出输入与输出" and "base64" in saved["files"][_BINARY_FILE]
    assert saved["lifecycle_state"] == "draft" and not saved["enabled"]
    downloaded = client.get(_ASSET + "/archive")
    assert downloaded.status_code == 200 and downloaded.headers["content-type"] == "application/zip"
    with ZipFile(BytesIO(downloaded.content)) as archive:
        assert archive.read("lab-notes/" + _BINARY_FILE) == _BINARY
    restored = next(iter(preview_skill_archive(downloaded.content).values())).asset
    assert restored.files == saved["files"] and restored.body == _BODY
    exported = client.post(_ASSET + "/export", json={"target":"codex_cli"}).json()["export"]["files"]
    assert len(exported) == 3 and any(file["relpath"] == ".codex/skills/lab-notes/" + _FILE for file in exported)
    old = asdict(AssetPackage("legacy", "skill", "legacy", body="一份旧技能"))
    del old["files"]
    old["content_sha256"] = canonical_asset_hash(old)
    store._path("skill", "legacy").write_text(json.dumps(old))
    assert store.get("skill", "legacy").body == old["body"]


def test_archive_rejects_unsafe_entries_and_flags_secrets(setup):
    client, _, _ = setup
    symlink = ZipInfo("bad/link.md")
    symlink.create_system = 3
    symlink.external_attr = (stat.S_IFLNK | 0o755) << 16
    for invalid in [("../other.md", "data"), (symlink, "some.md"), ("large.md", b"\x01" * 262145)]:
        with pytest.raises(AssetSecurityError):
            preview_skill_archive(package(("SKILL.md", _HEADER + _BODY), invalid))
    payload = package(("lab/SKILL.md", _HEADER + _BODY), ("lab/.env", "access_token = fixture-example"))
    item = client.post(_PATH, content=payload).json()["items"][0]
    assert not item["can_commit"] and item["secret_findings"] and not item["body"]


def test_authorized_skill_used_by_one_sse_turn(setup, monkeypatch):
    client, store, sessions = setup
    asset = next(iter(preview_skill_archive(package(("SKILL.md", _HEADER + _BODY))).values()))
    store.commit_preview(asset)
    session_id = sessions.create()["id"]
    model_messages = []

    def deltas(messages, **kwargs):
        model_messages.append(messages[-1]["content"])
        yield {"text":"本机模型测试回复"}

    monkeypatch.setattr(chat, "iter_reply_deltas", deltas)
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *args, **kwargs: ([], {}))
    payload = {"session_id":session_id, "message":"/skill lab-notes 对比本周数据\n保留数字",
               "web_search":False, "thinking":"off"}
    denied = client.post("/api/chat/stream", json=payload)
    assert "未授权" in denied.text and not model_messages
    for action, body in [("validate", {}), ("publish", {}),
                         ("activation", {"enabled":True,"authorized":True,"confirm_authorization":True})]:
        response = client.post(_ASSET + "/" + action, json=body)
        assert response.status_code == 200, response.text
    selected = client.post("/api/chat/stream", json=payload)
    assert "本机模型测试回复" in selected.text
    assert _BODY in model_messages[-1] and "对比本周数据\n保留数字" in model_messages[-1]
    assert sessions.load(session_id)["messages"][-2]["content"] == payload["message"]
    client.post("/api/chat/stream", json={**payload, "message":"直接说下一步"})
    assert model_messages[-1] == "直接说下一步"


def test_research_tools_exposes_verified_reference_inventory(setup):
    client, _, _ = setup
    items = client.get("/api/assets/research-tools").json()["items"]
    assert len({(row["kind"], row["id"]) for row in items}) == 624
    assert sum(row["kind"] == "software" for row in items) == 533
    assert {"id":"python", "kind":"software", "detected":True, "entry":"code"} in items


def test_extract_uses_saved_session(setup, monkeypatch):
    client, _, sessions = setup
    monkeypatch.setattr(session, "get_store", lambda: sessions)
    sid = sessions.create("实验整理")["id"]
    sessions.append_message(sid, "user", "把两次实验分别写入两个小节")
    sessions.append_message(sid, "assistant", "先记录条件和结果，再复核数据来源")
    response = client.post("/api/assets/extract/session", json={"session_id":sid,"name":"lab-summary"})
    assert response.status_code == 200, response.text
    assert "两次实验" in response.json()["preview"]["asset"]["body"]


def test_chat_skill_failure_returns_only_known_client_messages(setup, monkeypatch):
    from app.backend import skill_chat

    client, _, sessions = setup
    payload = {"session_id": sessions.create()["id"], "message": "/skill"}
    response = client.post("/api/chat/stream", json=payload)
    assert "请用 /skill 技能名称" in response.text

    def unreadable(*args):
        raise skill_chat.AssetError("INTERNAL_FIXTURE_DIAGNOSTIC")

    monkeypatch.setattr(skill_chat, "chat_skill", unreadable)
    payload["message"] = "/skill lab-notes Check the fixture"
    for path in ("/api/chat/stream", "/chat"):
        response = client.post(path, json=payload)
        body = response.text if path.endswith("stream") else response.json()["error"]
        assert "无法读取技能文件" in body
        assert "INTERNAL_FIXTURE_DIAGNOSTIC" not in body
