"""Tests for validation paths added after Codex round 1 review."""

import sys
import os
import unittest.mock as mock

import pytest

# fastmcp stub so @mcp.tool() is an identity decorator
fastmcp_mock = mock.MagicMock()
fastmcp_mock.FastMCP.return_value.tool.return_value = lambda f: f
sys.modules["fastmcp"] = fastmcp_mock
sys.modules.pop("ghl_mcp", None)

import ghl_mcp
import ghl_client


# ---------------------------------------------------------------------------
# ID validation (HIGH finding from round 1)
# ---------------------------------------------------------------------------

class TestIdValidation:
    @pytest.mark.parametrize("bad_id", [
        "",
        "contact/123",          # path delimiter
        "contact?id=1",          # query delimiter
        "contact#frag",          # fragment delimiter
        "has space",
        "has\nnewline",
        "a" * 65,                # too long
        "contact;rm -rf /",      # shell-ish junk
        "../../etc/passwd",      # traversal
    ])
    def test_validate_id_rejects_bad_inputs(self, bad_id):
        with pytest.raises(ValueError, match="Invalid"):
            ghl_mcp._validate_id(bad_id, "contact_id")

    @pytest.mark.parametrize("good_id", [
        "abc123",
        "contact-123",
        "contact_id_42",
        "ABC-def-123",
        "a",
        "a" * 64,
    ])
    def test_validate_id_accepts_valid_inputs(self, good_id):
        ghl_mcp._validate_id(good_id, "contact_id")  # should not raise

    def test_get_contact_rejects_bad_id(self):
        with pytest.raises(ValueError):
            ghl_mcp.ghl_get_contact("bad/id")

    def test_update_contact_rejects_bad_id(self):
        with pytest.raises(ValueError):
            ghl_mcp.ghl_update_contact("bad/id", first_name="x")

    def test_create_note_rejects_bad_id(self):
        with pytest.raises(ValueError):
            ghl_mcp.ghl_create_note("bad/id", "body")

    def test_add_tags_rejects_bad_id(self):
        with pytest.raises(ValueError):
            ghl_mcp.ghl_add_tags("bad/id", ["x"])

    def test_update_opportunity_rejects_bad_id(self):
        with pytest.raises(ValueError):
            ghl_mcp.ghl_update_opportunity("bad/id", status="won")


# ---------------------------------------------------------------------------
# bd_priority enum validation (MEDIUM finding from round 1)
# ---------------------------------------------------------------------------

class TestBdPriorityValidation:
    @pytest.mark.parametrize("good", ["P1", "P2", "P3", "WARM", "REVIEW", "REFERRAL", "SKIP", "DROPPED"])
    def test_accepts_valid(self, good):
        result = ghl_mcp._build_custom_fields(
            None, None, None, good, None, None, None, None,
        )
        assert len(result) == 1
        assert result[0]["field_value"] == good

    @pytest.mark.parametrize("bad", ["p1", "URGENT", "", "  P1  ", "high"])
    def test_rejects_invalid(self, bad):
        with pytest.raises(ValueError, match="bd_priority"):
            ghl_mcp._build_custom_fields(
                None, None, None, bad, None, None, None, None,
            )


# ---------------------------------------------------------------------------
# relationship_started date validation (MEDIUM finding from round 1)
# ---------------------------------------------------------------------------

class TestRelationshipStartedValidation:
    @pytest.mark.parametrize("good", ["2025-01-01", "2026-12-31", "1999-06-15"])
    def test_accepts_iso_dates(self, good):
        result = ghl_mcp._build_custom_fields(
            None, None, None, None, None, None, good, None,
        )
        assert len(result) == 1
        assert result[0]["field_value"] == good

    @pytest.mark.parametrize("bad", [
        "2025-13-01",        # invalid month
        "2025-02-30",        # invalid day for Feb
        "01-01-2025",        # wrong order
        "2025/01/01",        # wrong separator
        "Jan 1 2025",        # text
        "20250101",          # no separators
        "",
    ])
    def test_rejects_bad_dates(self, bad):
        with pytest.raises(ValueError, match="relationship_started"):
            ghl_mcp._build_custom_fields(
                None, None, None, None, None, None, bad, None,
            )


# ---------------------------------------------------------------------------
# limit range validation (MEDIUM finding from round 1)
# ---------------------------------------------------------------------------

class TestSearchLimitValidation:
    @pytest.mark.parametrize("bad", [0, -1, 101, 10_000])
    def test_rejects_out_of_range(self, bad, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {"contacts": []})
        with pytest.raises(ValueError, match="limit"):
            ghl_mcp.ghl_search_contacts(query="x", limit=bad)

    def test_accepts_boundaries(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {"contacts": []})
        ghl_mcp.ghl_search_contacts(query="x", limit=1)
        ghl_mcp.ghl_search_contacts(query="x", limit=100)


# ---------------------------------------------------------------------------
# _expect_list response-shape guard (LOW finding from round 1)
# ---------------------------------------------------------------------------

class TestExpectList:
    def test_rejects_top_level_list(self):
        # Tightened in round 2: only dict-with-named-key shape is accepted,
        # so a bare top-level list is rejected as unexpected (catches edge-proxy garbage).
        with pytest.raises(RuntimeError, match="Unexpected GHL API response shape"):
            ghl_mcp._expect_list([{"a": 1}], "contacts", "x")

    def test_rejects_non_dict_elements(self):
        with pytest.raises(RuntimeError, match="Unexpected GHL API response shape"):
            ghl_mcp._expect_list({"contacts": ["string-not-dict"]}, "contacts", "x")

    def test_extracts_named_list(self):
        assert ghl_mcp._expect_list({"contacts": [{"a": 1}]}, "contacts", "x") == [{"a": 1}]

    def test_raises_on_dict_without_key(self):
        with pytest.raises(RuntimeError, match="Unexpected GHL API response shape"):
            ghl_mcp._expect_list({"other": []}, "contacts", "ctx")

    def test_raises_when_key_value_not_list(self):
        with pytest.raises(RuntimeError, match="Unexpected GHL API response shape"):
            ghl_mcp._expect_list({"contacts": {"unexpected": "dict"}}, "contacts", "ctx")

    def test_raises_on_unexpected_type(self):
        with pytest.raises(RuntimeError, match="Unexpected GHL API response shape"):
            ghl_mcp._expect_list("a string", "contacts", "ctx")

    def test_search_propagates_shape_error(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {"unexpected": "shape"})
        with pytest.raises(RuntimeError, match="Unexpected GHL API response shape"):
            ghl_mcp.ghl_search_contacts(query="x")

    def test_list_notes_propagates_shape_error(self, monkeypatch):
        monkeypatch.setattr(ghl_mcp, "api", lambda *a, **kw: {"unexpected": "shape"})
        with pytest.raises(RuntimeError, match="Unexpected GHL API response shape"):
            ghl_mcp.ghl_list_notes("abc123")


# ---------------------------------------------------------------------------
# Retry-After parsing (MEDIUM finding from round 1)
# ---------------------------------------------------------------------------

class TestParseRetryAfter:
    def test_numeric_seconds(self):
        assert ghl_client._parse_retry_after("2.5") == 2.5

    def test_integer_seconds(self):
        assert ghl_client._parse_retry_after("5") == 5.0

    def test_empty_string_returns_default(self):
        assert ghl_client._parse_retry_after("") == ghl_client._RETRY_DEFAULT

    def test_garbage_returns_default(self):
        assert ghl_client._parse_retry_after("not a number") == ghl_client._RETRY_DEFAULT

    def test_http_date_returns_non_negative(self):
        # An HTTP-date should parse without raising; clamp to >= 0
        result = ghl_client._parse_retry_after("Wed, 21 Oct 2099 07:28:00 GMT")
        assert result >= 0.0

    def test_http_date_in_future_is_clamped_to_max(self):
        # Round-2 fix: clamp to _RETRY_AFTER_MAX so a server cannot pin us
        # for hours/days via Retry-After. Also confirms the naive/aware
        # subtraction bug is fixed (would silently return _RETRY_DEFAULT).
        result = ghl_client._parse_retry_after("Wed, 21 Oct 2099 07:28:00 GMT")
        assert result == ghl_client._RETRY_AFTER_MAX

    def test_http_date_in_past_clamps_to_zero(self):
        result = ghl_client._parse_retry_after("Wed, 21 Oct 1999 07:28:00 GMT")
        assert result == 0.0

    def test_numeric_clamped_to_max(self):
        assert ghl_client._parse_retry_after("99999") == ghl_client._RETRY_AFTER_MAX

    def test_negative_clamped_to_zero(self):
        assert ghl_client._parse_retry_after("-5") == 0.0


# ---------------------------------------------------------------------------
# 2xx range coverage (MEDIUM finding from round 1)
# ---------------------------------------------------------------------------

class TestSuccessRange:
    def _mock_response(self, status_code, json_body=None, headers=None, text=None, content=b"{}"):
        resp = mock.MagicMock()
        resp.status_code = status_code
        resp.json.return_value = json_body or {}
        resp.text = text if text is not None else str(json_body or {})
        resp.headers = headers or {}
        resp.content = content
        return resp

    def test_204_returns_empty_dict(self, monkeypatch):
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: self._mock_response(204, content=b""),
        )
        assert ghl_client.api("DELETE", "/contacts/x/tags") == {}

    def test_202_returns_json_body(self, monkeypatch):
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: self._mock_response(202, {"queued": True}, content=b'{"queued":true}'),
        )
        assert ghl_client.api("POST", "/contacts/upsert") == {"queued": True}

    def test_empty_body_returns_empty_dict(self, monkeypatch):
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: self._mock_response(200, content=b""),
        )
        assert ghl_client.api("GET", "/contacts/x") == {}

    def test_299_is_success(self, monkeypatch):
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: self._mock_response(299, {"ok": True}),
        )
        assert ghl_client.api("GET", "/x") == {"ok": True}

    def test_300_is_error(self, monkeypatch):
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: self._mock_response(300, text="redirect"),
        )
        with pytest.raises(RuntimeError, match="GHL API error 300"):
            ghl_client.api("GET", "/x")


# ---------------------------------------------------------------------------
# Generic custom_fields passthrough + unconfigured-field guard
# ---------------------------------------------------------------------------

def _patch_api(monkeypatch):
    calls = []

    def fake_api(method, path, data=None, params=None):
        calls.append({"method": method, "path": path, "data": data, "params": params})
        return {}

    monkeypatch.setattr(ghl_mcp, "api", fake_api)
    return calls


class TestCustomFieldsParam:
    def test_string_and_list_values_pass_through(self, monkeypatch):
        calls = _patch_api(monkeypatch)
        ghl_mcp.ghl_upsert_contact(
            "A", "B",
            custom_fields={"fld1": "hello", "fld2": ["Yes"]},
        )
        cf = calls[0]["data"]["customFields"]
        assert {"id": "fld1", "field_value": "hello"} in cf
        assert {"id": "fld2", "field_value": ["Yes"]} in cf

    def test_merges_with_named_params(self, monkeypatch):
        calls = _patch_api(monkeypatch)
        ghl_mcp.ghl_upsert_contact(
            "A", "B", person_id="jane-doe",
            custom_fields={"fld1": "x"},
        )
        ids = [item["id"] for item in calls[0]["data"]["customFields"]]
        assert ghl_mcp.FIELD_PERSON_ID in ids
        assert "fld1" in ids

    def test_update_contact_accepts_custom_fields(self, monkeypatch):
        calls = _patch_api(monkeypatch)
        ghl_mcp.ghl_update_contact("contact-1", custom_fields={"fld1": "x"})
        assert calls[0]["data"]["customFields"] == [
            {"id": "fld1", "field_value": "x"}
        ]

    def test_rejects_non_dict(self, monkeypatch):
        _patch_api(monkeypatch)
        with pytest.raises(ValueError, match="must be a dict"):
            ghl_mcp.ghl_upsert_contact("A", "B", custom_fields=[("fld1", "x")])

    def test_rejects_bad_field_id_key(self, monkeypatch):
        _patch_api(monkeypatch)
        with pytest.raises(ValueError, match="Invalid"):
            ghl_mcp.ghl_upsert_contact("A", "B", custom_fields={"bad/id": "x"})

    @pytest.mark.parametrize("bad_value", [42, None, {"nested": "dict"}, [], ["ok", 7], [""]])
    def test_rejects_bad_values(self, monkeypatch, bad_value):
        _patch_api(monkeypatch)
        with pytest.raises(ValueError):
            ghl_mcp.ghl_upsert_contact("A", "B", custom_fields={"fld1": bad_value})


class TestUnconfiguredNamedFieldGuard:
    def test_named_param_with_unset_field_id_raises(self, monkeypatch):
        _patch_api(monkeypatch)
        monkeypatch.setattr(ghl_mcp, "FIELD_PERSON_ID", "")
        with pytest.raises(ValueError, match="ghl_get_custom_fields"):
            ghl_mcp.ghl_upsert_contact("A", "B", person_id="jane-doe")

    def test_unset_field_id_is_fine_when_param_not_used(self, monkeypatch):
        calls = _patch_api(monkeypatch)
        monkeypatch.setattr(ghl_mcp, "FIELD_PERSON_ID", "")
        ghl_mcp.ghl_upsert_contact("A", "B", job_title="Engineer")
        ids = [item["id"] for item in calls[0]["data"]["customFields"]]
        assert ghl_mcp.FIELD_JOB_TITLE in ids
