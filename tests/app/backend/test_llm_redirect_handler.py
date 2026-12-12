"""Unit tests for `_SameOriginAuthRedirectHandler` in `app/backend/llm.py`.

Covers:
1. HTTP 308 Permanent Redirect handling for `GET`, `HEAD`, and `POST`
   (method/body/content-header preservation, URL resolution, non-HTTP(S)
   rejection, and Python 3.10 stdlib compatibility).
2. Same-origin vs cross-origin security boundaries for `Authorization` and
   `X-API-Key` headers (including implicit/explicit default ports, case
   variants, and both `headers` and `unredirected_hdrs`).
"""
from __future__ import annotations

import io
import sys
import urllib.error
import urllib.request
import urllib.response
from email.message import Message
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backend.llm import _SameOriginAuthRedirectHandler  # noqa: E402


def _lower_headers(req: urllib.request.Request) -> dict[str, str]:
    return {name.lower(): value for name, value in req.header_items()}


def _make_request(
    url: str,
    method: str,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
) -> urllib.request.Request:
    return urllib.request.Request(
        url,
        data=data,
        headers=headers or {},
        method=method,
    )


def _install_python310_redirect_guard(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Simulate Python 3.10's `HTTPRedirectHandler.redirect_request` 308 rejection."""
    original = urllib.request.HTTPRedirectHandler.redirect_request
    seen_codes: list[int] = []

    def py310_redirect_request(self, req, fp, code, msg, headers, newurl):
        seen_codes.append(code)
        method = req.get_method()
        if not (
            (code in (301, 302, 303, 307) and method in ("GET", "HEAD"))
            or (code in (301, 302, 303) and method == "POST")
        ):
            raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)
        return original(self, req, fp, code, msg, headers, newurl)

    monkeypatch.setattr(
        urllib.request.HTTPRedirectHandler,
        "redirect_request",
        py310_redirect_request,
    )
    return seen_codes


def _mock_308_transport(
    monkeypatch: pytest.MonkeyPatch,
    location: str,
    final_body: bytes = b'{"ok": true}',
) -> list[urllib.request.Request]:
    requests: list[urllib.request.Request] = []

    def transport(_handler, _connection_type, req, **_kwargs):
        requests.append(req)
        first = len(requests) == 1
        hdrs = Message()
        if first:
            hdrs["Location"] = location
        response = urllib.response.addinfourl(
            io.BytesIO(b"" if first else final_body),
            hdrs,
            req.full_url,
            308 if first else 200,
        )
        response.msg = "Permanent Redirect" if first else "OK"
        return response

    monkeypatch.setattr(urllib.request.AbstractHTTPHandler, "do_open", transport)
    return requests


class TestHttp308MethodAndBodyHandling:
    def test_registers_http_error_308_directly_for_python_310(self):
        assert "http_error_308" in _SameOriginAuthRedirectHandler.__dict__
        assert (
            _SameOriginAuthRedirectHandler.http_error_308
            is urllib.request.HTTPRedirectHandler.http_error_307
        )

    @pytest.mark.parametrize(
        ("method", "expected_method"),
        [
            ("GET", "GET"),
            # Stdlib HTTPRedirectHandler.redirect_request omits `method=` when building
            # the redirected Request, so both 307 and 308 delegate HEAD to GET.
            ("HEAD", "GET"),
        ],
    )
    def test_308_get_and_head_delegate_to_stdlib_307_for_python_310(
        self, monkeypatch: pytest.MonkeyPatch, method: str, expected_method: str
    ):
        seen_codes = _install_python310_redirect_guard(monkeypatch)
        handler = _SameOriginAuthRedirectHandler()
        req = _make_request(
            "https://api.example.com/v1/models",
            method,
            headers={
                "Authorization": "Bearer synthetic-bearer-token",
                "X-API-Key": "synthetic-api-key",
                "Accept": "application/json",
                "X-Trace-Id": "trace-308",
            },
        )

        redirected = handler.redirect_request(
            req,
            io.BytesIO(b""),
            308,
            "Permanent Redirect",
            Message(),
            "https://api.example.com/v2/models",
        )

        assert redirected is not None
        assert seen_codes == [307]
        assert redirected.get_method() == expected_method
        assert redirected.full_url == "https://api.example.com/v2/models"
        assert redirected.data is None
        assert redirected.unverifiable is True
        hdrs = _lower_headers(redirected)
        assert hdrs["accept"] == "application/json"
        assert hdrs["x-trace-id"] == "trace-308"
        assert hdrs["authorization"] == "Bearer synthetic-bearer-token"
        assert hdrs["x-api-key"] == "synthetic-api-key"

    def test_308_post_preserves_method_body_and_content_type_without_hop_headers(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        seen_codes = _install_python310_redirect_guard(monkeypatch)
        handler = _SameOriginAuthRedirectHandler()
        payload = b'{"model":"demo","messages":[{"role":"user","content":"ping"}]}'
        req = _make_request(
            "https://api.example.com/v1/messages",
            "POST",
            data=payload,
            headers={
                "Authorization": "Bearer synthetic-bearer-token",
                "X-API-Key": "synthetic-api-key",
                "Content-Type": "application/json",
                "Anthropic-Version": "2023-06-01",
                "Host": "stale.example.com",
                "Content-Length": "999",
            },
        )
        req.origin_req_host = "api.example.com"

        redirected = handler.redirect_request(
            req,
            io.BytesIO(b""),
            308,
            "Permanent Redirect",
            Message(),
            "https://api.example.com/v2/messages",
        )

        assert redirected is not None
        assert seen_codes == []
        assert redirected.get_method() == "POST"
        assert redirected.full_url == "https://api.example.com/v2/messages"
        assert redirected.data == payload
        assert redirected.origin_req_host == "api.example.com"
        assert redirected.unverifiable is True

        hdrs = _lower_headers(redirected)
        assert hdrs["content-type"] == "application/json"
        assert hdrs["anthropic-version"] == "2023-06-01"
        assert hdrs["authorization"] == "Bearer synthetic-bearer-token"
        assert hdrs["x-api-key"] == "synthetic-api-key"
        assert "host" not in hdrs
        assert "content-length" not in hdrs

    @pytest.mark.parametrize(
        ("method", "expected_method"),
        [("GET", "GET"), ("HEAD", "GET"), ("POST", "POST")],
    )
    @pytest.mark.parametrize("location", ["/v2/probe", "https://api.example.com/v2/probe"])
    def test_308_opener_end_to_end_resolves_url_and_preserves_request(
        self,
        monkeypatch: pytest.MonkeyPatch,
        method: str,
        expected_method: str,
        location: str,
    ):
        _install_python310_redirect_guard(monkeypatch)
        requests = _mock_308_transport(monkeypatch, location)
        opener = urllib.request.build_opener(_SameOriginAuthRedirectHandler)
        payload = b'{"probe":true}' if method == "POST" else None
        headers = {
            "Authorization": "Bearer synthetic-bearer-token",
            "X-API-Key": "synthetic-api-key",
            "X-Request-Id": "req-e2e-308",
        }
        if method == "POST":
            headers["Content-Type"] = "application/json"
        req = _make_request("https://api.example.com/v1/probe", method, headers=headers, data=payload)

        with opener.open(req, timeout=5) as resp:
            assert resp.status == 200
            assert resp.read() == b'{"ok": true}'

        assert len(requests) == 2
        redirected = requests[1]
        assert redirected.full_url == "https://api.example.com/v2/probe"
        assert redirected.get_method() == expected_method
        assert redirected.data == payload
        hdrs = _lower_headers(redirected)
        assert hdrs["authorization"] == "Bearer synthetic-bearer-token"
        assert hdrs["x-api-key"] == "synthetic-api-key"
        assert hdrs["x-request-id"] == "req-e2e-308"
        if method == "POST":
            assert hdrs["content-type"] == "application/json"

    @pytest.mark.parametrize(
        "target_url",
        [
            "ftp://api.example.com/v2/models",
            "file:///etc/passwd",
            "gopher://api.example.com/v2/models",
        ],
    )
    def test_308_rejects_non_http_redirect_schemes(self, target_url: str):
        handler = _SameOriginAuthRedirectHandler()
        req = _make_request("https://api.example.com/v1/models", "GET")

        with pytest.raises(urllib.error.HTTPError) as exc_info:
            handler.redirect_request(
                req,
                io.BytesIO(b""),
                308,
                "Permanent Redirect",
                Message(),
                target_url,
            )

        assert exc_info.value.code == 308
        assert "HTTP(S)" in str(exc_info.value.reason)

    def test_308_rejects_unsupported_http_method(self):
        handler = _SameOriginAuthRedirectHandler()
        req = _make_request("https://api.example.com/v1/resource", "PUT", data=b"{}")

        with pytest.raises(urllib.error.HTTPError) as exc_info:
            handler.redirect_request(
                req,
                io.BytesIO(b""),
                308,
                "Permanent Redirect",
                Message(),
                "https://api.example.com/v2/resource",
            )

        assert exc_info.value.code == 308


class TestAuthHeaderSecurityBoundary:
    @pytest.mark.parametrize("method", ["GET", "HEAD", "POST"])
    @pytest.mark.parametrize(
        ("source_url", "target_url"),
        [
            ("https://api.example.com/v1/models", "https://api.example.com/v2/models"),
            ("https://api.example.com/v1/models", "HTTPS://API.EXAMPLE.COM:443/v2/models"),
            ("https://api.example.com:443/v1/models", "https://api.example.com/v2/models"),
            ("http://api.example.com/v1/models", "http://api.example.com:80/v2/models"),
            ("http://api.example.com:80/v1/models", "http://API.EXAMPLE.COM/v2/models"),
            ("https://api.example.com:8443/v1/models", "https://API.EXAMPLE.COM:8443/v2/models"),
        ],
    )
    def test_same_origin_redirect_preserves_auth_and_safe_headers(
        self, method: str, source_url: str, target_url: str
    ):
        handler = _SameOriginAuthRedirectHandler()
        payload = b'{"ok":1}' if method == "POST" else None
        headers = {
            "Authorization": "Bearer synthetic-bearer-token",
            "X-API-Key": "synthetic-api-key",
            "X-Request-Id": "req-same-origin",
        }
        if method == "POST":
            headers["Content-Type"] = "application/json"
        req = _make_request(source_url, method, headers=headers, data=payload)

        redirected = handler.redirect_request(
            req,
            io.BytesIO(b""),
            308,
            "Permanent Redirect",
            Message(),
            target_url,
        )

        assert redirected is not None
        hdrs = _lower_headers(redirected)
        assert hdrs["authorization"] == "Bearer synthetic-bearer-token"
        assert hdrs["x-api-key"] == "synthetic-api-key"
        assert hdrs["x-request-id"] == "req-same-origin"
        if method == "POST":
            assert hdrs["content-type"] == "application/json"

    @pytest.mark.parametrize("method", ["GET", "HEAD", "POST"])
    @pytest.mark.parametrize(
        ("auth_key", "api_key_name"),
        [
            ("authorization", "x-api-key"),
            ("AUTHORIZATION", "X-API-KEY"),
            ("Authorization", "X-Api-Key"),
        ],
    )
    def test_same_origin_preserves_case_insensitive_auth_header_keys(
        self, method: str, auth_key: str, api_key_name: str
    ):
        handler = _SameOriginAuthRedirectHandler()
        payload = b'{"ok":1}' if method == "POST" else None
        req = _make_request("https://api.example.com/v1/models", method, data=payload)
        # Mutate req.headers directly to preserve exact raw casing before redirect.
        req.headers[auth_key] = "Bearer synthetic-bearer-token"
        req.headers[api_key_name] = "synthetic-api-key"
        req.headers["X-Safe-Header"] = "keep-me"

        redirected = handler.redirect_request(
            req,
            io.BytesIO(b""),
            308,
            "Permanent Redirect",
            Message(),
            "https://api.example.com:443/v2/models",
        )

        assert redirected is not None
        hdrs = _lower_headers(redirected)
        assert hdrs["authorization"] == "Bearer synthetic-bearer-token"
        assert hdrs["x-api-key"] == "synthetic-api-key"
        assert hdrs["x-safe-header"] == "keep-me"

    @pytest.mark.parametrize("method", ["GET", "HEAD", "POST"])
    @pytest.mark.parametrize(
        ("source_url", "target_url"),
        [
            ("https://api.example.com/v1", "http://api.example.com/v2"),
            ("https://api.example.com/v1", "http://api.example.com:443/v2"),
            ("http://api.example.com/v1", "https://api.example.com/v2"),
            ("https://api.example.com/v1", "https://other.example.com/v2"),
            ("https://api.example.com/v1", "https://sub.api.example.com/v2"),
            ("https://api.example.com/v1", "https://api.example.com:8443/v2"),
            ("http://api.example.com:8080/v1", "http://api.example.com:8081/v2"),
        ],
    )
    def test_cross_origin_redirect_strips_auth_headers_and_preserves_safe_headers(
        self, method: str, source_url: str, target_url: str
    ):
        handler = _SameOriginAuthRedirectHandler()
        payload = b'{"prompt":"hi"}' if method == "POST" else None
        headers = {
            "Authorization": "Bearer synthetic-bearer-token",
            "X-API-Key": "synthetic-api-key",
            "Accept": "application/json",
            "X-Request-Id": "req-cross-origin",
        }
        if method == "POST":
            headers["Content-Type"] = "application/json"
        req = _make_request(source_url, method, headers=headers, data=payload)

        redirected = handler.redirect_request(
            req,
            io.BytesIO(b""),
            308,
            "Permanent Redirect",
            Message(),
            target_url,
        )

        assert redirected is not None
        assert redirected.get_method() == ("POST" if method == "POST" else "GET")
        assert redirected.data == payload
        hdrs = _lower_headers(redirected)
        assert "authorization" not in hdrs
        assert "x-api-key" not in hdrs
        assert hdrs["accept"] == "application/json"
        assert hdrs["x-request-id"] == "req-cross-origin"
        if method == "POST":
            assert hdrs["content-type"] == "application/json"

    def test_cross_origin_strips_mixed_case_auth_from_headers_and_unredirected_hdrs(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        handler = _SameOriginAuthRedirectHandler()
        req = _make_request("https://api.example.com/v1/models", "GET")

        def fake_super_redirect(self, _req, _fp, _code, _msg, _headers, newurl):
            out = urllib.request.Request(newurl, method="GET")
            out.headers["authorization"] = "Bearer synthetic-lower"
            out.headers["X-API-Key"] = "synthetic-mixed"
            out.headers["X-Safe-Redirected"] = "keep-1"
            out.unredirected_hdrs["AUTHORIZATION"] = "Bearer synthetic-unredirected"
            out.unredirected_hdrs["x-api-key"] = "synthetic-unredirected-key"
            out.unredirected_hdrs["X-Safe-Unredirected"] = "keep-2"
            return out

        monkeypatch.setattr(
            urllib.request.HTTPRedirectHandler,
            "redirect_request",
            fake_super_redirect,
        )

        redirected = handler.redirect_request(
            req,
            io.BytesIO(b""),
            308,
            "Permanent Redirect",
            Message(),
            "https://other.example.com/v2/models",
        )

        assert redirected is not None
        assert all(k.lower() not in {"authorization", "x-api-key"} for k in redirected.headers)
        assert all(
            k.lower() not in {"authorization", "x-api-key"}
            for k in redirected.unredirected_hdrs
        )
        assert redirected.headers["X-Safe-Redirected"] == "keep-1"
        assert redirected.unredirected_hdrs["X-Safe-Unredirected"] == "keep-2"

    @pytest.mark.parametrize("method", ["GET", "HEAD", "POST"])
    def test_cross_origin_308_opener_end_to_end_strips_auth_headers(
        self, monkeypatch: pytest.MonkeyPatch, method: str
    ):
        _install_python310_redirect_guard(monkeypatch)
        requests = _mock_308_transport(monkeypatch, "https://other.example.com/v2/probe")
        opener = urllib.request.build_opener(_SameOriginAuthRedirectHandler)
        payload = b'{"probe":true}' if method == "POST" else None
        headers = {
            "authorization": "Bearer synthetic-bearer-token",
            "x-api-key": "synthetic-api-key",
            "X-Request-Id": "req-cross-e2e",
        }
        if method == "POST":
            headers["Content-Type"] = "application/json"
        req = _make_request("https://api.example.com/v1/probe", method, headers=headers, data=payload)

        with opener.open(req, timeout=5) as resp:
            assert resp.status == 200
            assert resp.read() == b'{"ok": true}'

        assert len(requests) == 2
        original, redirected = requests
        orig_hdrs = _lower_headers(original)
        assert orig_hdrs["authorization"] == "Bearer synthetic-bearer-token"
        assert orig_hdrs["x-api-key"] == "synthetic-api-key"

        redir_hdrs = _lower_headers(redirected)
        assert "authorization" not in redir_hdrs
        assert "x-api-key" not in redir_hdrs
        assert redir_hdrs["x-request-id"] == "req-cross-e2e"
        assert redirected.full_url == "https://other.example.com/v2/probe"
        assert redirected.get_method() == ("POST" if method == "POST" else "GET")
        assert redirected.data == payload
        if method == "POST":
            assert redir_hdrs["content-type"] == "application/json"
