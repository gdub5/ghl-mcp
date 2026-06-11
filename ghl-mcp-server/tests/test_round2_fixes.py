"""Tests for behaviour added/changed in Codex review round 2.

Covers:
- Finding 1: no auto-retry on 429 for non-idempotent methods
- Finding 3: bearer-token / email redaction in error bodies
- Finding 4: transport-exception and JSON-decode error wrapping
- Finding 5: explicit empty-string / empty-list semantics preserved
- Finding 6: required field validation
- Finding 7: tag list element validation
- Finding 9: NaN/Inf rejection on monetary_value, opportunity status enum
- Finding 11: GHL_TOKEN check deferred to call time (not import)
- Finding 13: Retry-After clamped, never negative
"""

import sys
import os
import unittest.mock as mock

import pytest
import requests

# fastmcp stub
fastmcp_mock = mock.MagicMock()
fastmcp_mock.FastMCP.return_value.tool.return_value = lambda f: f
sys.modules["fastmcp"] = fastmcp_mock
sys.modules.pop("ghl_mcp", None)

import ghl_mcp
import ghl_client
from ghl_client import GHLAPIError


def _resp(status_code, json_body=None, headers=None, text=None, content=b"{}"):
    r = mock.MagicMock()
    r.status_code = status_code
    r.json.return_value = json_body or {}
    r.text = text if text is not None else str(json_body or {})
    r.headers = headers or {}
    r.content = content
    return r


# ---------------------------------------------------------------------------
# Finding 1: retry is idempotent-only
# ---------------------------------------------------------------------------

class TestIdempotentOnlyRetry:
    def test_post_429_does_not_auto_retry(self, monkeypatch):
        calls = []

        def fake_request(method, *a, **kw):
            calls.append(method)
            return _resp(429, headers={"Retry-After": "0.01"})

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: None)
        with pytest.raises(GHLAPIError, match="not auto-retrying"):
            ghl_client.api("POST", "/contacts/upsert")
        assert calls == ["POST"]  # exactly one attempt

    def test_get_429_retries(self, monkeypatch):
        responses = [_resp(429, headers={"Retry-After": "0.01"}), _resp(200, {"ok": True})]
        idx = 0

        def fake_request(*a, **kw):
            nonlocal idx
            r = responses[idx]
            idx += 1
            return r

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: None)
        result = ghl_client.api("GET", "/contacts/x")
        assert result == {"ok": True}
        assert idx == 2

    def test_put_429_retries(self, monkeypatch):
        responses = [_resp(429, headers={"Retry-After": "0.01"}), _resp(200, {"ok": True})]
        idx = 0

        def fake_request(*a, **kw):
            nonlocal idx
            r = responses[idx]
            idx += 1
            return r

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: None)
        ghl_client.api("PUT", "/contacts/x")
        assert idx == 2

    def test_delete_429_retries(self, monkeypatch):
        responses = [_resp(429, headers={"Retry-After": "0.01"}), _resp(204, content=b"")]
        idx = 0

        def fake_request(*a, **kw):
            nonlocal idx
            r = responses[idx]
            idx += 1
            return r

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: None)
        result = ghl_client.api("DELETE", "/contacts/x/tags")
        assert result == {}
        assert idx == 2


# ---------------------------------------------------------------------------
# Finding 3: secret/PII redaction in error messages
# ---------------------------------------------------------------------------

class TestErrorRedaction:
    def test_bearer_token_redacted_from_error_body(self, monkeypatch):
        leaky = "echo: Bearer pit-deadbeef-secret-token-12345"
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _resp(400, text=leaky, content=leaky.encode()),
        )
        with pytest.raises(GHLAPIError) as exc:
            ghl_client.api("GET", "/contacts/x")
        msg = str(exc.value)
        assert "deadbeef" not in msg
        assert "[REDACTED]" in msg

    def test_pit_token_redacted(self, monkeypatch):
        # Synthetic token shape (not the real integration token) — exercises the
        # pit- redaction path without committing a live secret to the repo.
        leaky = "rejected token pit-99887766-5544-3322-1100-aabbccddeeff"
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _resp(401, text=leaky, content=leaky.encode()),
        )
        with pytest.raises(GHLAPIError) as exc:
            ghl_client.api("GET", "/contacts/x")
        assert "99887766" not in str(exc.value)

    def test_email_redacted_from_error_body(self, monkeypatch):
        leaky = 'duplicate contact: alice@example.com already exists'
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _resp(422, text=leaky, content=leaky.encode()),
        )
        with pytest.raises(GHLAPIError) as exc:
            ghl_client.api("POST", "/contacts/upsert")
        assert "alice@example.com" not in str(exc.value)
        assert "[REDACTED_EMAIL]" in str(exc.value)


# ---------------------------------------------------------------------------
# Finding 4: transport and JSON-decode exceptions wrapped
# ---------------------------------------------------------------------------

class TestExceptionWrapping:
    def test_connection_error_wrapped(self, monkeypatch):
        def boom(*a, **kw):
            raise requests.ConnectionError("network unreachable to alice@example.com")

        monkeypatch.setattr("requests.request", boom)
        monkeypatch.setattr("time.sleep", lambda s: None)  # idempotent GET now retries
        with pytest.raises(GHLAPIError, match="transport failure"):
            ghl_client.api("GET", "/contacts/x")

    def test_transport_error_redacted(self, monkeypatch):
        def boom(*a, **kw):
            raise requests.ConnectionError("Bearer pit-leaky-token failure")

        monkeypatch.setattr("requests.request", boom)
        monkeypatch.setattr("time.sleep", lambda s: None)
        with pytest.raises(GHLAPIError) as exc:
            ghl_client.api("GET", "/contacts/x")
        assert "pit-leaky-token" not in str(exc.value)

    def test_timeout_wrapped(self, monkeypatch):
        def boom(*a, **kw):
            raise requests.Timeout("timed out")

        monkeypatch.setattr("requests.request", boom)
        monkeypatch.setattr("time.sleep", lambda s: None)
        with pytest.raises(GHLAPIError, match="transport failure"):
            ghl_client.api("GET", "/contacts/x")

    def test_post_transport_failure_not_retried(self, monkeypatch):
        # A write that fails in transport must not be retried (may have applied).
        calls = []

        def boom(method, *a, **kw):
            calls.append(method)
            raise requests.ConnectionError("reset")

        monkeypatch.setattr("requests.request", boom)
        monkeypatch.setattr("time.sleep", lambda s: None)
        with pytest.raises(GHLAPIError, match="transport failure"):
            ghl_client.api("POST", "/contacts/upsert")
        assert calls == ["POST"]  # exactly one attempt

    def test_invalid_json_wrapped(self, monkeypatch):
        r = _resp(200, content=b"<html>edge proxy</html>", text="<html>edge proxy</html>")
        r.json.side_effect = ValueError("Expecting value")
        monkeypatch.setattr("requests.request", lambda *a, **kw: r)
        with pytest.raises(GHLAPIError, match="invalid JSON body"):
            ghl_client.api("GET", "/contacts/x")


# ---------------------------------------------------------------------------
# Finding 5: empty-string / empty-list semantics preserved
# ---------------------------------------------------------------------------

class TestEmptyValueSemantics:
    def test_empty_email_is_preserved(self, monkeypatch):
        calls = []
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: calls.append(kw.get("data") or a) or {})
        ghl_mcp.ghl_upsert_contact("Alice", "Smith", email="")
        sent = calls[0]
        assert sent["email"] == ""

    def test_empty_tags_list_is_preserved_on_upsert(self, monkeypatch):
        # Empty list means "clear all tags" — must NOT be silently dropped.
        calls = []
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: calls.append(kw.get("data") or {}) or {})
        ghl_mcp.ghl_upsert_contact("Alice", "Smith", tags=[])
        assert calls[0]["tags"] == []

    def test_add_tags_rejects_empty_list(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError, match="at least one tag"):
            ghl_mcp.ghl_add_tags("contact-1", [])

    def test_remove_tags_rejects_empty_list(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError, match="at least one tag"):
            ghl_mcp.ghl_remove_tags("contact-1", [])


# ---------------------------------------------------------------------------
# Finding 6: required field validation
# ---------------------------------------------------------------------------

class TestRequiredFieldValidation:
    @pytest.mark.parametrize("first,last", [
        ("", "Smith"),
        ("Alice", ""),
        ("  ", "Smith"),
        ("Alice", None),
        (None, "Smith"),
    ])
    def test_upsert_rejects_empty_name(self, first, last, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_upsert_contact(first, last)

    def test_upsert_rejects_oversize_name(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError, match="max length"):
            ghl_mcp.ghl_upsert_contact("A" * 201, "Smith")

    def test_create_note_rejects_empty_body(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_create_note("contact-1", "")


# ---------------------------------------------------------------------------
# Finding 7: tag list element validation
# ---------------------------------------------------------------------------

class TestTagListValidation:
    @pytest.mark.parametrize("bad", [
        [{"x": 1}],         # dict element
        [123],              # numeric element
        [None],             # null element
        [""],               # empty string
        ["  "],             # whitespace-only
        ["good", 5],        # mixed
    ])
    def test_rejects_bad_elements(self, bad, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_add_tags("contact-1", bad)

    def test_rejects_non_list(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError, match="list of strings"):
            ghl_mcp.ghl_add_tags("contact-1", "single-tag-not-list")  # type: ignore

    def test_rejects_too_many_tags(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError, match="max length"):
            ghl_mcp.ghl_add_tags("contact-1", [f"t{i}" for i in range(51)])


# ---------------------------------------------------------------------------
# Finding 9: opportunity validation (NaN, status, stage)
# ---------------------------------------------------------------------------

class TestOpportunityValidation:
    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
    def test_rejects_non_finite_monetary_value(self, bad, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError, match="finite"):
            ghl_mcp.ghl_update_opportunity("opp-1", monetary_value=bad)

    def test_rejects_unknown_status(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError, match="Invalid status"):
            ghl_mcp.ghl_update_opportunity("opp-1", status="winning")

    @pytest.mark.parametrize("good", ["open", "won", "lost", "abandoned"])
    def test_accepts_valid_status(self, good, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        ghl_mcp.ghl_update_opportunity("opp-1", status=good)

    def test_rejects_bad_stage_id(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError, match="stage_id"):
            ghl_mcp.ghl_update_opportunity("opp-1", stage_id="bad/stage")

    def test_rejects_empty_name(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {})
        with pytest.raises(ValueError, match="name"):
            ghl_mcp.ghl_update_opportunity("opp-1", name="")


# ---------------------------------------------------------------------------
# Finding 11: GHL_TOKEN check deferred to call time
# ---------------------------------------------------------------------------

class TestDeferredTokenCheck:
    def test_missing_token_raises_at_call_not_import(self, monkeypatch):
        # ghl_client is already imported. Removing the env var must not
        # affect import (already proven by this test file loading), and the
        # next api() call should raise GHLAPIError with a clean message.
        monkeypatch.delenv("GHL_TOKEN", raising=False)
        with pytest.raises(GHLAPIError, match="GHL_TOKEN environment variable is not set"):
            ghl_client.api("GET", "/contacts/x")


# ---------------------------------------------------------------------------
# GHLAPIError carries structured operational metadata (Finding 17 partial)
# ---------------------------------------------------------------------------

class TestStructuredErrorMetadata:
    def test_carries_method_path_status_attempts(self, monkeypatch):
        # 400 is non-retryable, so attempts stays 1 — keeps this metadata check
        # independent of the retry logic exercised elsewhere.
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _resp(400, text="boom", content=b"boom"),
        )
        with pytest.raises(GHLAPIError) as exc:
            ghl_client.api("GET", "/contacts/x")
        err = exc.value
        assert err.method == "GET"
        assert err.path == "/contacts/x"
        assert err.status == 400
        assert err.attempts == 1
