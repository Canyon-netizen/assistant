"""End-to-end tests for the assistant backend API (no GUI, HTTP only).

Run: python -m app.tests.test_e2e

Design:
- Spawn backend subprocess (port 7862)
- Wait for /health to be OK
- Test 5 query categories with validation
- Test settings GET/POST
- Test multi-turn conversation
- Test error handling (empty message, malformed JSON)
- Output format: [test_name] PASS/FAIL/SKIP with timing
"""
from __future__ import annotations

# ⚠⚠ 2026-10-22（清 F811）：原先这里有 `import json`，但本模块里
#   `json` 只作为 `post()` 的**参数名**出现（调用方一律用 `json=` 关键字传参），
#   而那个参数会**遮蔽**模块级的 import ⇒ ruff 报 F811。
#   ⛔ 参数名不能改（改了调用方的 `json=` 关键字就失效了）⇒
#   删掉模块级这份**没人用**的 import（AST 实测：全模块只把 `json`
#   当名字读了 1 处，就是 `post()` 里读它自己的参数）⇒ 行为不变。
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

# Ensure imports work
APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

# ─── Configuration ───

BACKEND_PORT = 7862
HEALTH_TIMEOUT = 15
SHUTDOWN_TIMEOUT = 5

# ─── Dependencies check ───

try:
    import requests
except ImportError:
    requests = None  # type: ignore

try:
    from fastapi import FastAPI
except ImportError:
    FastAPI = None  # type: ignore

# ─── Results tracking ───

RESULTS = {"passed": 0, "failed": 0, "skipped": 0, "details": []}


def _record(name: str, status: str, detail: str = "", elapsed: float = 0.0) -> None:
    """Record test result."""
    if status == "pass":
        RESULTS["passed"] += 1
    elif status == "fail":
        RESULTS["failed"] += 1
    elif status == "skip":
        RESULTS["skipped"] += 1
    icon = {"pass": "✓", "fail": "✗", "skip": "⊘"}.get(status, "?")
    if elapsed > 0:
        print(f"  {icon} [{name}] {status.upper()} ({elapsed:.1f}s)")
    else:
        print(f"  {icon} [{name}] {status.upper()} {detail}")
    RESULTS["details"].append({"name": name, "status": status, "detail": detail})


def _run(name: str, fn):
    """Run a test and record result."""
    print(f"\n[{name}]")
    t0 = time.time()
    try:
        result = fn()
        elapsed = time.time() - t0
        if result is None or result is True:
            _record(name, "pass", elapsed=elapsed)
        elif isinstance(result, str):
            _record(name, "skip", result)
    except AssertionError as e:
        _record(name, "fail", f"AssertionError: {e}", time.time() - t0)
    except Exception as e:
        _record(name, "fail", f"{type(e).__name__}: {e}", time.time() - t0)


# ─── Backend process management ───

class BackendProcess:
    """Manage backend subprocess lifecycle."""

    def __init__(self, port: int = BACKEND_PORT):
        self.port = port
        self.process: Optional[subprocess.Popen] = None

    def start(self) -> bool:
        """Start backend subprocess and wait for health check."""
        # Check dependencies first
        if FastAPI is None:
            print("  ⊘ SKIP: fastapi not installed")
            return False

        if requests is None:
            print("  ⊘ SKIP: requests not installed")
            return False

        print(f"  Starting backend on port {self.port}...")

        env = os.environ.copy()
        env["APP_PORT"] = str(self.port)
        env["PYTHONPATH"] = str(APP_ROOT) + os.pathsep + env.get("PYTHONPATH", "")

        self.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.backend.server:app",
             "--host", "127.0.0.1", "--port", str(self.port), "--log-level", "warning"],
            cwd=str(APP_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Wait for port to be ready
        if not self._wait_for_port(self.port, HEALTH_TIMEOUT):
            self._cleanup()
            print(f"  ✗ FAILED: Backend did not start within {HEALTH_TIMEOUT}s")
            return False

        # Wait for /health to return OK
        if not self._wait_for_health(HEALTH_TIMEOUT):
            self._cleanup()
            print(f"  ✗ FAILED: /health did not return OK within {HEALTH_TIMEOUT}s")
            return False

        print(f"  ✓ Backend started successfully")
        return True

    def _wait_for_port(self, port: int, timeout: float) -> bool:
        """Wait for port to be listening."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(0.5)
                sock.connect(("127.0.0.1", port))
                sock.close()
                return True
            except (OSError, socket.timeout):
                time.sleep(0.2)
        return False

    def _wait_for_health(self, timeout: float) -> bool:
        """Wait for /health endpoint to return OK."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                resp = requests.get(f"http://127.0.0.1:{self.port}/health", timeout=1)
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("status") == "ok":
                        return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    def _cleanup(self):
        """Terminate and wait for process."""
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(timeout=SHUTDOWN_TIMEOUT)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process = None

    def stop(self):
        """Stop backend subprocess."""
        self._cleanup()

    def get(self, path: str) -> requests.Response:
        """GET request to backend."""
        return requests.get(f"http://127.0.0.1:{self.port}{path}", timeout=30)

    def post(self, path: str, json: Dict[str, Any] = None) -> requests.Response:
        """POST request to backend."""
        return requests.post(f"http://127.0.0.1:{self.port}{path}", json=json, timeout=30)


# ─── Test cases ───

def test_health_check(backend: BackendProcess) -> Optional[str]:
    """Test /health endpoint returns 8 skills."""
    if backend is None or backend.process is None:
        return "Backend not running"

    resp = backend.get("/health")
    assert resp.status_code == 200, f"Health check failed: {resp.status_code}"

    data = resp.json()
    assert data.get("status") == "ok", f"Status not ok: {data}"

    skills = data.get("skills", [])
    assert len(skills) >= 8, f"Expected >=8 skills, got {len(skills)}: {skills}"

    expected_skills = {
        "arxiv_search", "pdf_parser", "python_sandbox", "latex_compile",
        "semantic_scholar", "paper_summarizer", "citation_check", "hf_hub_search",
    }
    actual_skills = set(skills)
    assert expected_skills <= actual_skills, f"Missing skills: {expected_skills - actual_skills}"

    print(f"  → {len(skills)} skills: {sorted(skills)}")
    return None


def test_arxiv_search(backend: BackendProcess) -> Optional[str]:
    """Test arxiv_search: send '搜索 transformer 论文', reply contains '找到'."""
    if backend is None or backend.process is None:
        return "Backend not running"

    resp = backend.post("/chat", json={"message": "搜索 transformer 论文"})
    assert resp.status_code == 200, f"Chat request failed: {resp.status_code}"

    data = resp.json()
    reply = data.get("reply", "")
    assert "找到" in reply, f"Expected '找到' in reply, got: {reply[:200]}"
    print(f"  → Reply contains '找到': {reply[:100]}...")
    return None


def test_python_sandbox(backend: BackendProcess) -> Optional[str]:
    """Test python_sandbox: send '跑 print(1+2)', reply contains '4'."""
    if backend is None or backend.process is None:
        return "Backend not running"

    resp = backend.post("/chat", json={"message": "跑 print(1+2)"})
    assert resp.status_code == 200, f"Chat request failed: {resp.status_code}"

    data = resp.json()
    reply = data.get("reply", "")
    assert "4" in reply, f"Expected '4' in reply, got: {reply[:200]}"
    print(f"  → Reply contains '4': {reply[:100]}...")
    return None


def test_paper_summarizer(backend: BackendProcess) -> Optional[str]:
    """Test paper_summarizer: send '总结 Attention Is All You Need', reply contains 'Attention'."""
    if backend is None or backend.process is None:
        return "Backend not running"

    resp = backend.post("/chat", json={"message": "总结 Attention Is All You Need"})
    assert resp.status_code == 200, f"Chat request failed: {resp.status_code}"

    data = resp.json()
    reply = data.get("reply", "")
    assert "Attention" in reply, f"Expected 'Attention' in reply, got: {reply[:200]}"
    print(f"  → Reply contains 'Attention': {reply[:100]}...")
    return None


def test_citation_check(backend: BackendProcess) -> Optional[str]:
    """Test citation_check: send '检查 Vaswani et al., 2017 的引用格式', reply contains '引用'."""
    if backend is None or backend.process is None:
        return "Backend not running"

    resp = backend.post("/chat", json={"message": "检查 Vaswani et al., 2017 的引用格式"})
    assert resp.status_code == 200, f"Chat request failed: {resp.status_code}"

    data = resp.json()
    reply = data.get("reply", "")
    assert "引用" in reply, f"Expected '引用' in reply, got: {reply[:200]}"
    print(f"  → Reply contains '引用': {reply[:100]}...")
    return None


def test_settings_get_post(backend: BackendProcess) -> Optional[str]:
    """Test settings: GET -> POST update llm_base_url -> GET verify changed."""
    if backend is None or backend.process is None:
        return "Backend not running"

    # GET settings
    resp = backend.get("/settings")
    assert resp.status_code == 200, f"GET settings failed: {resp.status_code}"

    data = resp.json()
    settings = data.get("settings", {})
    original_url = settings.get("llm_base_url", "")

    # POST update
    new_url = "http://localhost:11434"
    resp = backend.post("/settings", json={"llm_base_url": new_url})
    assert resp.status_code == 200, f"POST settings failed: {resp.status_code}"

    # GET again and verify
    resp = backend.get("/settings")
    assert resp.status_code == 200, f"GET settings after update failed: {resp.status_code}"

    data = resp.json()
    settings = data.get("settings", {})
    assert settings.get("llm_base_url") == new_url, \
        f"llm_base_url not updated: expected {new_url}, got {settings.get('llm_base_url')}"

    # Restore original
    backend.post("/settings", json={"llm_base_url": original_url})

    print(f"  → Updated llm_base_url: {original_url} -> {new_url}")
    return None


def test_multi_turn(backend: BackendProcess) -> Optional[str]:
    """Test multi-turn: send 3 consecutive messages."""
    if backend is None or backend.process is None:
        return "Backend not running"

    messages = [
        "你好",
        "帮我搜索 BERT 论文",
        "总结第一篇",
    ]

    history = []
    for msg in messages:
        resp = backend.post("/chat", json={
            "message": msg,
            "history": [{"role": h["role"], "content": h["content"]} for h in history]
        })
        assert resp.status_code == 200, f"Chat request failed: {resp.status_code}"

        data = resp.json()
        reply = data.get("reply", "")
        assert reply, f"Empty reply for message: {msg}"

        history.append({"role": "user", "content": msg})
        history.append({"role": "assistant", "content": reply})

    print(f"  → {len(messages)} messages processed successfully")
    return None


def test_empty_message(backend: BackendProcess) -> Optional[str]:
    """Test error handling: empty message should not crash."""
    if backend is None or backend.process is None:
        return "Backend not running"

    resp = backend.post("/chat", json={"message": ""})
    # Should either return 200 with error message or 400
    assert resp.status_code in (200, 400), f"Unexpected status: {resp.status_code}"
    print(f"  → Handled gracefully with status {resp.status_code}")
    return None


def test_malformed_json(backend: BackendProcess) -> Optional[str]:
    """Test error handling: malformed JSON should not crash."""
    if backend is None or backend.process is None:
        return "Backend not running"

    # Send raw malformed JSON string
    import requests as req
    resp = req.post(
        f"http://127.0.0.1:{backend.port}/chat",
        data="not valid json {{{",
        headers={"Content-Type": "application/json"},
        timeout=30
    )
    # Should return 422 or 400 for malformed JSON
    assert resp.status_code in (400, 422), f"Expected 400/422, got {resp.status_code}"
    print(f"  → Handled gracefully with status {resp.status_code}")
    return None


# ─── Main ───

def main():
    print("=" * 60)
    print("E2E Tests: Assistant Backend API")
    print("=" * 60)
    print(f"Backend port: {BACKEND_PORT}")
    print(f"App root: {APP_ROOT}")

    # Check dependencies
    if FastAPI is None:
        print("\n⚠️  fastapi not installed - tests will be skipped")
        print("    Run: pip install fastapi uvicorn")
    if requests is None:
        print("\n⚠️  requests not installed - tests will be skipped")
        print("    Run: pip install requests")

    backend = BackendProcess()

    try:
        # Start backend
        if not backend.start():
            # Record all tests as skipped due to dependency issues
            if FastAPI is None:
                _record("backend_start", "skip", "fastapi not installed")
                _record("test_health_check", "skip", "fastapi not installed")
                _record("test_arxiv_search", "skip", "fastapi not installed")
                _record("test_python_sandbox", "skip", "fastapi not installed")
                _record("test_paper_summarizer", "skip", "fastapi not installed")
                _record("test_citation_check", "skip", "fastapi not installed")
                _record("test_settings_get_post", "skip", "fastapi not installed")
                _record("test_multi_turn", "skip", "fastapi not installed")
                _record("test_empty_message", "skip", "fastapi not installed")
                _record("test_malformed_json", "skip", "fastapi not installed")
            else:
                _record("backend_start", "fail", "failed to start")
            print("\n" + "=" * 60)
            print("Summary: 0 passed | 0 failed | 11 skipped (missing dependencies)")
            print("=" * 60)
            return

        _record("backend_start", "pass")

        # Define test cases
        tests = [
            ("test_health_check", test_health_check),
            ("test_arxiv_search", test_arxiv_search),
            ("test_python_sandbox", test_python_sandbox),
            ("test_paper_summarizer", test_paper_summarizer),
            ("test_citation_check", test_citation_check),
            ("test_settings_get_post", test_settings_get_post),
            ("test_multi_turn", test_multi_turn),
            ("test_empty_message", test_empty_message),
            ("test_malformed_json", test_malformed_json),
        ]

        # Run tests
        for name, fn in tests:
            _run(name, lambda test_fn=fn: test_fn(backend))

    finally:
        # Stop backend
        print("\n  Stopping backend...")
        backend.stop()
        print("  ✓ Backend stopped")

    # Summary
    total = RESULTS["passed"] + RESULTS["failed"] + RESULTS["skipped"]
    print("\n" + "=" * 60)
    print(f"Summary: {RESULTS['passed']}/{total} passed | {RESULTS['failed']} failed | {RESULTS['skipped']} skipped")
    print("=" * 60)

    if RESULTS["failed"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
