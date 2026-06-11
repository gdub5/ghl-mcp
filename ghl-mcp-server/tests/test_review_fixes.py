"""Tests for the Codex-review fixes: #2, #4, #6, #7, #9, #10.

(#3 lives in test_mcp_integration.py; #19 is a docs/secret-scan check below.)
All HTTP is mocked; no live GHL traffic.
"""

import os
import re
import sys
import unittest.mock as mock

import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# fastmcp stub so importing ghl_mcp doesn't require the package here.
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


def patch_api(monkeypatch, return_value):
    calls = []

    def fake_api(method, path, data=None, params=None):
        calls.append({"method": method, "path": path, "data": data, "params": params})
        if isinstance(return_value, Exception):
            raise return_value
        return return_value

    monkeypatch.setattr(ghl_mcp, "api", fake_api)
    return calls


# ---------------------------------------------------------------------------
# #2 — retry idempotent ops on transient transport / 5xx failures
# ---------------------------------------------------------------------------

class TestTransportRetry:
    def test_get_retries_connection_error_then_succeeds(self, monkeypatch):
        seq = [requests.ConnectionError("reset"), _resp(200, {"ok": True})]
        idx = 0

        def fake_request(*a, **kw):
            nonlocal idx
            item = seq[idx]
            idx += 1
            if isinstance(item, Exception):
                raise item
            return item

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: None)
        assert ghl_client.api("GET", "/contacts/x") == {"ok": True}
        assert idx == 2

    def test_get_retries_timeout_then_succeeds(self, monkeypatch):
        seq = [requests.Timeout("slow"), _resp(200, {"ok": 1})]
        idx = 0

        def fake_request(*a, **kw):
            nonlocal idx
            item = seq[idx]
            idx += 1
            if isinstance(item, Exception):
                raise item
            return item

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: None)
        assert ghl_client.api("GET", "/contacts/x") == {"ok": 1}
        assert idx == 2

    @pytest.mark.parametrize("status", [500, 502, 503, 504, 408, 425])
    def test_get_retries_transient_status_then_succeeds(self, monkeypatch, status):
        seq = [_resp(status, text="err"), _resp(200, {"ok": True})]
        idx = 0

        def fake_request(*a, **kw):
            nonlocal idx
            r = seq[idx]
            idx += 1
            return r

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: None)
        assert ghl_client.api("GET", "/contacts/x") == {"ok": True}
        assert idx == 2

    def test_get_503_raises_after_max_retries(self, monkeypatch):
        calls = []

        def fake_request(method, *a, **kw):
            calls.append(method)
            return _resp(503, text="unavailable")

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: None)
        with pytest.raises(GHLAPIError, match="GHL API error 503"):
            ghl_client.api("GET", "/contacts/x")
        assert len(calls) == ghl_client._MAX_RETRIES

    def test_post_5xx_not_retried(self, monkeypatch):
        calls = []

        def fake_request(method, *a, **kw):
            calls.append(method)
            return _resp(503, text="unavailable")

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: None)
        with pytest.raises(GHLAPIError, match="not auto-retrying"):
            ghl_client.api("POST", "/contacts/upsert")
        assert calls == ["POST"]

    def test_400_not_retried(self, monkeypatch):
        calls = []

        def fake_request(method, *a, **kw):
            calls.append(method)
            return _resp(400, text="bad")

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: None)
        with pytest.raises(GHLAPIError, match="GHL API error 400"):
            ghl_client.api("GET", "/contacts/x")
        assert calls == ["GET"]  # 400 is not transient

    def test_backoff_delay_is_capped_and_nonnegative(self, monkeypatch):
        monkeypatch.setattr(ghl_client.random, "uniform", lambda lo, hi: hi)  # worst case
        for attempt in range(1, 8):
            d = ghl_client._backoff_delay(attempt)
            assert 0.0 <= d <= ghl_client._RETRY_AFTER_MAX


# ---------------------------------------------------------------------------
# #4 — every custom field is type/length validated
# ---------------------------------------------------------------------------

class TestCustomFieldValidation:
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"person_id": {"x": 1}},
            {"job_title": ["a"]},
            {"linkedin_url": 123},
            {"relationship_flag": 3.14},
            {"relationship_origin": object()},
            {"source_community": b"bytes"},
        ],
    )
    def test_non_string_custom_field_rejected(self, monkeypatch, kwargs):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_upsert_contact("A", "B", **kwargs)
        assert calls == []  # never reached the network

    def test_oversized_custom_field_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="source_community exceeds max length"):
            ghl_mcp.ghl_upsert_contact("A", "B", source_community="x" * 10_001)
        assert calls == []

    def test_empty_string_custom_field_preserved(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_upsert_contact("A", "B", person_id="")
        cf = calls[0]["data"]["customFields"]
        assert any(item["field_value"] == "" for item in cf)

    def test_valid_custom_fields_pass(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_upsert_contact("A", "B", person_id="jane-doe", job_title="CCO")
        assert calls[0]["data"]["customFields"]


# ---------------------------------------------------------------------------
# #6 — per-message-type required content in ghl_send_message
# ---------------------------------------------------------------------------

class TestSendMessageContracts:
    def test_sms_requires_message(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="SMS messages require"):
            ghl_mcp.ghl_send_message(message_type="SMS", contact_id="c1")
        assert calls == []

    def test_email_requires_content(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="Email requires 'html' or 'message'"):
            ghl_mcp.ghl_send_message(message_type="Email", contact_id="c1", subject="Hi")
        assert calls == []

    def test_email_requires_subject(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="Email requires a 'subject'"):
            ghl_mcp.ghl_send_message(
                message_type="Email", contact_id="c1", html="<p>hi</p>"
            )
        assert calls == []

    def test_email_with_template_skips_content_requirement(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_send_message(
            message_type="Email", contact_id="c1", template_id="tmpl1"
        )
        assert calls[0]["data"]["templateId"] == "tmpl1"

    def test_whatsapp_requires_some_content(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="WhatsApp messages require"):
            ghl_mcp.ghl_send_message(message_type="WhatsApp", contact_id="c1")
        assert calls == []

    def test_whatsapp_attachment_only_ok(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_send_message(
            message_type="WhatsApp", contact_id="c1", attachments=["https://x/y.jpg"]
        )
        assert calls[0]["data"]["attachments"] == ["https://x/y.jpg"]

    def test_oversized_sms_message_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="message exceeds max length"):
            ghl_mcp.ghl_send_message(
                message_type="SMS", contact_id="c1", message="x" * 5_001
            )
        assert calls == []

    def test_too_many_attachments_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="attachments exceeds max count"):
            ghl_mcp.ghl_send_message(
                message_type="SMS", contact_id="c1", message="hi",
                attachments=[f"https://x/{i}" for i in range(26)],
            )
        assert calls == []


# ---------------------------------------------------------------------------
# #7 — _expect_list redacts PII/secrets from shape-mismatch errors
# ---------------------------------------------------------------------------

class TestExpectListRedaction:
    def test_email_in_malformed_response_redacted(self, monkeypatch):
        bad = {"contacts": {"email": "alice@example.com"}}  # dict, not list
        with pytest.raises(RuntimeError) as exc:
            ghl_mcp._expect_list(bad, "contacts", "contacts/")
        msg = str(exc.value)
        assert "alice@example.com" not in msg
        assert "[REDACTED_EMAIL]" in msg

    def test_token_in_malformed_response_redacted(self, monkeypatch):
        bad = {"contacts": "pit-deadbeef-1234-5678"}
        with pytest.raises(RuntimeError) as exc:
            ghl_mcp._expect_list(bad, "contacts", "contacts/")
        assert "deadbeef" not in str(exc.value)

    def test_propagates_through_search_contacts(self, monkeypatch):
        # The tool surfaces _expect_list errors; ensure redaction holds end-to-end.
        patch_api(monkeypatch, {"contacts": {"email": "bob@corp.io"}})
        with pytest.raises(RuntimeError) as exc:
            ghl_mcp.ghl_search_contacts(query="bob")
        assert "bob@corp.io" not in str(exc.value)


# ---------------------------------------------------------------------------
# #9 — empty tags filter no longer falls through to unfiltered GET
# ---------------------------------------------------------------------------

class TestEmptyTagsSearch:
    def test_empty_tags_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {"contacts": []})
        with pytest.raises(ValueError, match="tags filter cannot be an empty list"):
            ghl_mcp.ghl_search_contacts(tags=[])
        assert calls == []  # did NOT call /contacts/

    def test_none_tags_still_does_text_search(self, monkeypatch):
        calls = patch_api(monkeypatch, {"contacts": []})
        ghl_mcp.ghl_search_contacts(query="alice")
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/contacts/"

    def test_nonempty_tags_uses_search(self, monkeypatch):
        calls = patch_api(monkeypatch, {"contacts": []})
        ghl_mcp.ghl_search_contacts(tags=["vip"])
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/contacts/search"


# ---------------------------------------------------------------------------
# #10 — empty ghl_update_contact payload rejected
# ---------------------------------------------------------------------------

class TestEmptyUpdateContact:
    def test_no_fields_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="requires at least one field"):
            ghl_mcp.ghl_update_contact("contact-1")
        assert calls == []

    def test_single_field_ok(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_contact("contact-1", first_name="Alice")
        assert calls[0]["method"] == "PUT"
        assert calls[0]["data"] == {"firstName": "Alice"}

    def test_clear_tags_is_not_empty_payload(self, monkeypatch):
        # tags=[] means "clear all tags" — a meaningful write, not a no-op.
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_contact("contact-1", tags=[])
        assert calls[0]["data"] == {"tags": []}


# ---------------------------------------------------------------------------
# #19 — no realistic secrets in docs/source
# ---------------------------------------------------------------------------

class TestNoLeakedSecrets:
    # If a live GHL private-integration token is present in the environment
    # (e.g. when running tests on a configured machine), this guard fails if
    # any fragment of it appears in docs/source. Skipped under CI / fresh
    # clones where GHL_TOKEN is unset or a test placeholder, so the repo never
    # needs to embed any part of a real token.

    def test_live_token_absent_from_repo_text(self):
        token = os.environ.get("GHL_TOKEN", "")
        if not token.startswith("pit-") or len(token) < 12:
            pytest.skip("no live GHL token in the environment to scan for")
        needle = token[:12]

        root = os.path.dirname(os.path.dirname(__file__))
        offenders = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                d for d in dirnames
                if d not in {".venv", "__pycache__", ".pytest_cache", ".git"}
            ]
            for fn in filenames:
                if fn.endswith((".py", ".md", ".txt", ".json")):
                    p = os.path.join(dirpath, fn)
                    with open(p, encoding="utf-8", errors="ignore") as f:
                        if needle in f.read():
                            offenders.append(os.path.relpath(p, root))
        assert not offenders, f"live GHL token found in: {offenders}"
