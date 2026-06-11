"""Unit tests for the 12 tools added in the field-discovery / deals / tasks /
workflow / logging expansion. All GHL API calls are mocked."""

import sys
import os
import unittest.mock as mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# Patch fastmcp before import so mcp.tool() is an identity decorator.
fastmcp_mock = mock.MagicMock()
fastmcp_mock.FastMCP.return_value.tool.return_value = lambda f: f
sys.modules["fastmcp"] = fastmcp_mock
sys.modules.pop("ghl_mcp", None)

import ghl_mcp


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
# Validation helpers
# ---------------------------------------------------------------------------

class TestValidateDatetime:
    @pytest.mark.parametrize("value", [
        "2026-05-27",
        "2026-05-27T10:00:00",
        "2026-05-27T10:00:00Z",
        "2026-05-27T10:00:00+00:00",
        "2026-05-27T10:00:00.123Z",
    ])
    def test_accepts_valid(self, value):
        assert ghl_mcp._validate_datetime(value, "d") == value

    @pytest.mark.parametrize("value", [
        "not-a-date", "2026/05/27", "27-05-2026", "", "   ", 20260527,
    ])
    def test_rejects_invalid(self, value):
        with pytest.raises(ValueError):
            ghl_mcp._validate_datetime(value, "d")


class TestValidateObjectKey:
    @pytest.mark.parametrize("value", ["contact", "opportunity", "custom_objects.pet"])
    def test_accepts_valid(self, value):
        assert ghl_mcp._validate_object_key(value) == value

    @pytest.mark.parametrize("value", [
        "contact/../etc", "contact?x=1", "", "a" * 101, ".leading", "trailing.",
        "custom_objects..pet",
    ])
    def test_rejects_invalid(self, value):
        with pytest.raises(ValueError):
            ghl_mcp._validate_object_key(value)


class TestBuildInteractionNote:
    def test_includes_type_header_and_summary(self):
        body = ghl_mcp._build_interaction_note("meeting", "Talked pricing", None, None, None)
        assert body.startswith("[MEETING]")
        assert "Talked pricing" in body

    def test_includes_date_and_link(self):
        body = ghl_mcp._build_interaction_note(
            "meeting", "Synced", "2026-05-27", "https://granola.ai/x", "Q2 sync"
        )
        assert "[MEETING - 2026-05-27]" in body
        assert "Q2 sync" in body
        assert "Link: https://granola.ai/x" in body


# ---------------------------------------------------------------------------
# ghl_get_custom_fields
# ---------------------------------------------------------------------------

class TestGetCustomFields:
    def test_default_object_key_contact(self, monkeypatch):
        calls = patch_api(monkeypatch, {"customFields": []})
        ghl_mcp.ghl_get_custom_fields()
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/custom-fields/object-key/contact"
        assert calls[0]["params"]["locationId"] == ghl_mcp.LOC

    def test_custom_object_key(self, monkeypatch):
        calls = patch_api(monkeypatch, {"customFields": []})
        ghl_mcp.ghl_get_custom_fields("custom_objects.pet")
        assert calls[0]["path"] == "/custom-fields/object-key/custom_objects.pet"

    def test_rejects_path_traversal_key(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_get_custom_fields("../locations")


# ---------------------------------------------------------------------------
# Notes update / delete
# ---------------------------------------------------------------------------

class TestUpdateDeleteNote:
    def test_update_note_puts_body(self, monkeypatch):
        calls = patch_api(monkeypatch, {"note": {"id": "n1"}})
        ghl_mcp.ghl_update_note("c1", "n1", "revised text")
        assert calls[0]["method"] == "PUT"
        assert calls[0]["path"] == "/contacts/c1/notes/n1"
        assert calls[0]["data"] == {"body": "revised text"}

    def test_update_note_rejects_empty_body(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_update_note("c1", "n1", "   ")

    def test_delete_note(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_delete_note("c1", "n1")
        assert calls[0]["method"] == "DELETE"
        assert calls[0]["path"] == "/contacts/c1/notes/n1"

    def test_delete_note_rejects_bad_id(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_delete_note("c1", "n1/../x")


# ---------------------------------------------------------------------------
# ghl_log_interaction
# ---------------------------------------------------------------------------

class TestLogInteraction:
    def test_posts_note_with_structured_body(self, monkeypatch):
        calls = patch_api(monkeypatch, {"note": {"id": "n1"}})
        ghl_mcp.ghl_log_interaction(
            "c1", "meeting", "Discussed Q3 roadmap",
            occurred_at="2026-05-27", link="https://granola.ai/abc", title="Roadmap call",
        )
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/contacts/c1/notes"
        body = calls[0]["data"]["body"]
        assert "[MEETING - 2026-05-27]" in body
        assert "Roadmap call" in body
        assert "Discussed Q3 roadmap" in body
        assert "Link: https://granola.ai/abc" in body

    def test_minimal_call(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_log_interaction("c1", "call", "Left voicemail")
        assert calls[0]["data"]["body"].startswith("[CALL]")

    def test_rejects_bad_type(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="interaction_type"):
            ghl_mcp.ghl_log_interaction("c1", "carrier-pigeon", "hi")

    def test_rejects_non_http_link(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="http"):
            ghl_mcp.ghl_log_interaction("c1", "meeting", "x", link="javascript:alert(1)")

    def test_rejects_bad_date(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_log_interaction("c1", "meeting", "x", occurred_at="yesterday")


# ---------------------------------------------------------------------------
# Opportunity create / upsert
# ---------------------------------------------------------------------------

class TestCreateOpportunity:
    def test_posts_required_payload(self, monkeypatch):
        calls = patch_api(monkeypatch, {"opportunity": {"id": "o1"}})
        ghl_mcp.ghl_create_opportunity("pipe1", "Acme deal", "c1")
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/opportunities/"
        data = calls[0]["data"]
        assert data["pipelineId"] == "pipe1"
        assert data["locationId"] == ghl_mcp.LOC
        assert data["name"] == "Acme deal"
        assert data["contactId"] == "c1"
        assert data["status"] == "open"

    def test_optional_fields(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_create_opportunity(
            "pipe1", "Big deal", "c1",
            stage_id="stage1", status="won", monetary_value=12000.0, assigned_to="u1",
        )
        data = calls[0]["data"]
        assert data["pipelineStageId"] == "stage1"
        assert data["status"] == "won"
        assert data["monetaryValue"] == 12000.0
        assert data["assignedTo"] == "u1"

    def test_rejects_bad_status(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="status"):
            ghl_mcp.ghl_create_opportunity("pipe1", "x", "c1", status="all")

    def test_rejects_empty_name(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_create_opportunity("pipe1", "  ", "c1")


class TestUpsertOpportunity:
    def test_posts_with_noop_follower_defaults(self, monkeypatch):
        calls = patch_api(monkeypatch, {"opportunity": {"id": "o1"}})
        ghl_mcp.ghl_upsert_opportunity("pipe1", "c1", name="Acme")
        assert calls[0]["path"] == "/opportunities/upsert"
        data = calls[0]["data"]
        assert data["pipelineId"] == "pipe1"
        assert data["contactId"] == "c1"
        assert data["followers"] == []
        assert data["isRemoveAllFollowers"] is False
        assert data["followersActionType"] == "add"
        assert data["name"] == "Acme"

    def test_omits_unset_optionals(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_upsert_opportunity("pipe1", "c1")
        data = calls[0]["data"]
        assert "name" not in data
        assert "status" not in data
        assert "monetaryValue" not in data

    def test_rejects_bad_status(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="status"):
            ghl_mcp.ghl_upsert_opportunity("pipe1", "c1", status="all")


# ---------------------------------------------------------------------------
# Task tools
# ---------------------------------------------------------------------------

class TestTaskTools:
    def test_create_task_payload(self, monkeypatch):
        calls = patch_api(monkeypatch, {"task": {"id": "t1"}})
        ghl_mcp.ghl_create_task("c1", "Follow up", "2026-06-01")
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/contacts/c1/tasks"
        data = calls[0]["data"]
        assert data["title"] == "Follow up"
        assert data["dueDate"] == "2026-06-01"
        assert data["completed"] is False

    def test_create_task_rejects_bad_due_date(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_create_task("c1", "x", "soon")

    def test_create_task_optional_fields(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_create_task("c1", "x", "2026-06-01", body="notes", assigned_to="u1", completed=True)
        data = calls[0]["data"]
        assert data["body"] == "notes"
        assert data["assignedTo"] == "u1"
        assert data["completed"] is True

    def test_list_tasks_dict_envelope(self, monkeypatch):
        patch_api(monkeypatch, {"tasks": [{"id": "t1"}]})
        assert ghl_mcp.ghl_list_tasks("c1") == [{"id": "t1"}]

    def test_list_tasks_bare_list(self, monkeypatch):
        patch_api(monkeypatch, [{"id": "t1"}, {"id": "t2"}])
        assert ghl_mcp.ghl_list_tasks("c1") == [{"id": "t1"}, {"id": "t2"}]

    def test_list_tasks_rejects_scalar_items(self, monkeypatch):
        patch_api(monkeypatch, {"tasks": ["t1", "t2"]})
        with pytest.raises(RuntimeError):
            ghl_mcp.ghl_list_tasks("c1")

    def test_list_tasks_rejects_bare_scalar_list(self, monkeypatch):
        patch_api(monkeypatch, ["t1", "t2"])
        with pytest.raises(RuntimeError):
            ghl_mcp.ghl_list_tasks("c1")

    def test_update_task_reopen_with_completed_false(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_task("c1", "t1", completed=False)
        assert calls[0]["data"] == {"completed": False}

    def test_update_task_completed(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_task("c1", "t1", completed=True)
        assert calls[0]["method"] == "PUT"
        assert calls[0]["path"] == "/contacts/c1/tasks/t1"
        assert calls[0]["data"] == {"completed": True}

    def test_update_task_requires_a_field(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="at least one field"):
            ghl_mcp.ghl_update_task("c1", "t1")


# ---------------------------------------------------------------------------
# Workflow tools
# ---------------------------------------------------------------------------

class TestWorkflowTools:
    def test_add_to_workflow_empty_body(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_add_to_workflow("c1", "wf1")
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/contacts/c1/workflow/wf1"
        assert calls[0]["data"] == {}

    def test_add_to_workflow_with_event_time(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_add_to_workflow("c1", "wf1", event_start_time="2026-06-01T09:00:00Z")
        assert calls[0]["data"]["eventStartTime"] == "2026-06-01T09:00:00Z"

    def test_add_to_workflow_rejects_bad_time(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_add_to_workflow("c1", "wf1", event_start_time="whenever")

    def test_remove_from_workflow(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_remove_from_workflow("c1", "wf1")
        assert calls[0]["method"] == "DELETE"
        assert calls[0]["path"] == "/contacts/c1/workflow/wf1"


# ---------------------------------------------------------------------------
# ghl_delete_social_post
# ---------------------------------------------------------------------------

class TestDeleteSocialPost:
    def test_deletes_post(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_delete_social_post("post1")
        assert calls[0]["method"] == "DELETE"
        assert calls[0]["path"] == f"/social-media-posting/{ghl_mcp.LOC}/posts/post1"

    def test_rejects_bad_id(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError):
            ghl_mcp.ghl_delete_social_post("post1/../x")
