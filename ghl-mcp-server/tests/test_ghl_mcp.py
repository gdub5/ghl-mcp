"""Unit tests for ghl_mcp.py tools — all GHL API calls are mocked."""

import sys
import os
import unittest.mock as mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# Patch fastmcp before import so we don't need the package installed in tests.
# mcp.tool() must return an identity decorator, otherwise @mcp.tool() replaces
# the function with a MagicMock and the tool bodies never execute.
fastmcp_mock = mock.MagicMock()
fastmcp_mock.FastMCP.return_value.tool.return_value = lambda f: f
sys.modules["fastmcp"] = fastmcp_mock

# Remove any cached import so the mock is picked up fresh
sys.modules.pop("ghl_mcp", None)

import ghl_mcp
import field_ids


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def patch_api(monkeypatch, return_value: dict | list):
    calls = []

    def fake_api(method, path, data=None, params=None):
        calls.append({"method": method, "path": path, "data": data, "params": params})
        if isinstance(return_value, Exception):
            raise return_value
        return return_value

    monkeypatch.setattr(ghl_mcp, "api", fake_api)
    return calls


# ---------------------------------------------------------------------------
# _build_custom_fields
# ---------------------------------------------------------------------------

class TestBuildCustomFields:
    def test_omits_none_fields(self):
        result = ghl_mcp._build_custom_fields(
            person_id="pid-1",
            job_title=None,
            linkedin_url=None,
            bd_priority=None,
            relationship_flag=None,
            relationship_origin=None,
            relationship_started=None,
            source_community=None,
        )
        assert len(result) == 1
        assert result[0]["id"] == field_ids.FIELD_PERSON_ID
        assert result[0]["field_value"] == "pid-1"

    def test_uses_field_value_key_not_value(self):
        result = ghl_mcp._build_custom_fields(
            person_id="x",
            job_title="CEO",
            linkedin_url=None,
            bd_priority=None,
            relationship_flag=None,
            relationship_origin=None,
            relationship_started=None,
            source_community=None,
        )
        for item in result:
            assert "field_value" in item
            assert "value" not in item

    def test_returns_empty_list_when_all_none(self):
        result = ghl_mcp._build_custom_fields(
            None, None, None, None, None, None, None, None
        )
        assert result == []

    def test_all_fields_populated(self):
        result = ghl_mcp._build_custom_fields(
            person_id="pid",
            job_title="CTO",
            linkedin_url="https://linkedin.com/in/x",
            bd_priority="P1",
            relationship_flag="prospect",
            relationship_origin="event",
            relationship_started="2025-01-01",
            source_community="SaaStr",
        )
        assert len(result) == 8
        ids = [r["id"] for r in result]
        assert field_ids.FIELD_PERSON_ID in ids
        assert field_ids.FIELD_BD_PRIORITY in ids


# ---------------------------------------------------------------------------
# ghl_upsert_contact
# ---------------------------------------------------------------------------

class TestUpsertContact:
    def test_calls_post_contacts_upsert(self, monkeypatch):
        calls = patch_api(monkeypatch, {"contact": {"id": "abc"}})
        ghl_mcp.ghl_upsert_contact("Alice", "Smith", email="alice@example.com")
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/contacts/upsert"

    def test_includes_location_id(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_upsert_contact("Alice", "Smith")
        assert calls[0]["data"]["locationId"] == ghl_mcp.LOC

    def test_custom_fields_use_field_value(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_upsert_contact(
            "Alice", "Smith", person_id="pid-42", job_title="VP Sales"
        )
        custom_fields = calls[0]["data"]["customFields"]
        keys_used = {k for item in custom_fields for k in item.keys()}
        assert "field_value" in keys_used
        assert "value" not in keys_used

    def test_omits_customfields_when_none(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_upsert_contact("Alice", "Smith")
        assert "customFields" not in calls[0]["data"]

    def test_optional_fields_included_when_provided(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_upsert_contact(
            "Alice", "Smith",
            company="Acme",
            tags=["bd-target"],
            source="linkedin",
        )
        data = calls[0]["data"]
        assert data["companyName"] == "Acme"
        assert data["tags"] == ["bd-target"]
        assert data["source"] == "linkedin"


# ---------------------------------------------------------------------------
# ghl_update_contact
# ---------------------------------------------------------------------------

class TestUpdateContact:
    def test_calls_put_with_contact_id(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_contact("contact-123", first_name="Bob")
        assert calls[0]["method"] == "PUT"
        assert calls[0]["path"] == "/contacts/contact-123"

    def test_only_provided_fields_in_payload(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_contact("contact-123", first_name="Bob")
        data = calls[0]["data"]
        assert "firstName" in data
        assert "lastName" not in data
        assert "email" not in data

    def test_custom_fields_use_field_value(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_contact("contact-123", person_id="new-pid")
        custom_fields = calls[0]["data"]["customFields"]
        assert all("field_value" in cf for cf in custom_fields)


# ---------------------------------------------------------------------------
# ghl_get_contact
# ---------------------------------------------------------------------------

class TestGetContact:
    def test_calls_get_with_contact_id(self, monkeypatch):
        calls = patch_api(monkeypatch, {"contact": {"id": "abc"}})
        ghl_mcp.ghl_get_contact("abc")
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/contacts/abc"

    def test_returns_api_response(self, monkeypatch):
        expected = {"contact": {"id": "abc", "firstName": "Alice"}}
        patch_api(monkeypatch, expected)
        result = ghl_mcp.ghl_get_contact("abc")
        assert result == expected


# ---------------------------------------------------------------------------
# ghl_search_contacts
# ---------------------------------------------------------------------------

class TestSearchContacts:
    def test_text_search_uses_get(self, monkeypatch):
        calls = patch_api(monkeypatch, {"contacts": []})
        ghl_mcp.ghl_search_contacts(query="alice")
        assert calls[0]["method"] == "GET"
        assert calls[0]["params"]["query"] == "alice"

    def test_tag_search_uses_post(self, monkeypatch):
        calls = patch_api(monkeypatch, {"contacts": []})
        ghl_mcp.ghl_search_contacts(tags=["bd-target"])
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/contacts/search"

    def test_tag_search_filter_structure(self, monkeypatch):
        calls = patch_api(monkeypatch, {"contacts": []})
        ghl_mcp.ghl_search_contacts(tags=["P1", "partner"])
        filters = calls[0]["data"]["filters"]
        assert len(filters) == 2
        assert all(f["field"] == "tags" for f in filters)
        assert all(f["operator"] == "contains" for f in filters)

    def test_returns_contacts_list(self, monkeypatch):
        patch_api(monkeypatch, {"contacts": [{"id": "1"}, {"id": "2"}]})
        result = ghl_mcp.ghl_search_contacts(query="bob")
        assert result == [{"id": "1"}, {"id": "2"}]

    def test_limit_is_passed(self, monkeypatch):
        calls = patch_api(monkeypatch, {"contacts": []})
        ghl_mcp.ghl_search_contacts(query="x", limit=5)
        assert calls[0]["params"]["limit"] == 5


# ---------------------------------------------------------------------------
# ghl_create_note
# ---------------------------------------------------------------------------

class TestCreateNote:
    def test_posts_to_notes_endpoint(self, monkeypatch):
        calls = patch_api(monkeypatch, {"note": {"id": "n1"}})
        ghl_mcp.ghl_create_note("contact-abc", "Follow up next week")
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/contacts/contact-abc/notes"

    def test_payload_contains_body(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_create_note("contact-abc", "My note text")
        assert calls[0]["data"] == {"body": "My note text"}


# ---------------------------------------------------------------------------
# ghl_list_notes
# ---------------------------------------------------------------------------

class TestListNotes:
    def test_gets_notes_endpoint(self, monkeypatch):
        calls = patch_api(monkeypatch, {"notes": [{"id": "n1"}]})
        ghl_mcp.ghl_list_notes("contact-abc")
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/contacts/contact-abc/notes"

    def test_returns_notes_list(self, monkeypatch):
        patch_api(monkeypatch, {"notes": [{"id": "n1"}, {"id": "n2"}]})
        result = ghl_mcp.ghl_list_notes("contact-abc")
        assert result == [{"id": "n1"}, {"id": "n2"}]


# ---------------------------------------------------------------------------
# ghl_add_tags / ghl_remove_tags
# ---------------------------------------------------------------------------

class TestTagTools:
    def test_add_tags_posts(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_add_tags("contact-x", ["tag-a", "tag-b"])
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/contacts/contact-x/tags"
        assert calls[0]["data"] == {"tags": ["tag-a", "tag-b"]}

    def test_remove_tags_deletes(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_remove_tags("contact-x", ["tag-a"])
        assert calls[0]["method"] == "DELETE"
        assert calls[0]["path"] == "/contacts/contact-x/tags"
        assert calls[0]["data"] == {"tags": ["tag-a"]}


# ---------------------------------------------------------------------------
# ghl_update_opportunity
# ---------------------------------------------------------------------------

class TestUpdateOpportunity:
    def test_puts_to_opportunity_endpoint(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_opportunity("opp-1", status="won")
        assert calls[0]["method"] == "PUT"
        assert calls[0]["path"] == "/opportunities/opp-1"

    def test_only_provided_fields_in_payload(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_opportunity("opp-1", status="lost")
        data = calls[0]["data"]
        assert "status" in data
        assert "stageId" not in data
        assert "monetaryValue" not in data

    def test_stage_id_maps_to_pipeline_stage_id(self, monkeypatch):
        # GHL v2 rejects the bare v1 `stageId` with a 422; the wrapper must send
        # `pipelineStageId` instead.
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_opportunity("opp-1", stage_id="stage-9")
        data = calls[0]["data"]
        assert data["pipelineStageId"] == "stage-9"
        assert "stageId" not in data

    def test_raises_if_no_fields_provided(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="At least one field"):
            ghl_mcp.ghl_update_opportunity("opp-1")

    def test_monetary_value_passed_as_float(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_opportunity("opp-1", monetary_value=5000.0)
        assert calls[0]["data"]["monetaryValue"] == 5000.0
