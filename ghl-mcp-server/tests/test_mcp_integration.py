"""Fix #3 — real MCP-boundary integration tests.

Unlike the other test modules, these exercise the *actual* fastmcp server
object: real tool registration, real JSON Schema generation, real call_tool
dispatch, and real error mapping. The unit-test modules replace fastmcp with a
MagicMock identity decorator; here we deliberately re-import ghl_mcp against the
genuine fastmcp package so schema/dispatch defects can't hide behind the mock.

fastmcp 0.4.1 exposes async `list_tools()` and `call_tool()` directly on the
FastMCP instance, so no subprocess/stdio plumbing is required. Tool exceptions
surface as fastmcp.exceptions.ToolError.
"""

import asyncio
import importlib
import os
import sys
import unittest.mock as mock

import pytest

_SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ALL_TOOLS = {
    # custom field discovery
    "ghl_get_custom_fields",
    # contacts / notes / tags
    "ghl_upsert_contact", "ghl_update_contact", "ghl_get_contact",
    "ghl_search_contacts", "ghl_create_note", "ghl_list_notes",
    "ghl_update_note", "ghl_delete_note",
    "ghl_add_tags", "ghl_remove_tags",
    # interaction logging
    "ghl_log_interaction",
    # tasks
    "ghl_create_task", "ghl_list_tasks", "ghl_update_task",
    # workflow enrollment
    "ghl_add_to_workflow", "ghl_remove_from_workflow",
    # opportunities
    "ghl_update_opportunity", "ghl_get_pipelines", "ghl_get_opportunity",
    "ghl_search_opportunities", "ghl_create_opportunity", "ghl_upsert_opportunity",
    # conversations
    "ghl_search_conversations", "ghl_get_messages", "ghl_send_message",
    # emails
    "ghl_create_email_template", "ghl_list_email_templates",
    # social posting
    "ghl_get_social_accounts", "ghl_get_social_post", "ghl_list_social_posts",
    "ghl_create_social_post", "ghl_edit_social_post", "ghl_delete_social_post",
    "ghl_get_social_statistics",
    # calendars / appointments — DISABLED (registrations commented out in
    # ghl_mcp.py to save tokens; the tool code + tests/test_calendar.py remain).
}


@pytest.fixture(scope="module")
def real_ghl():
    """Re-import ghl_mcp against the real fastmcp, then restore prior modules."""
    if _SERVER_DIR not in sys.path:
        sys.path.insert(0, _SERVER_DIR)

    # Stash and remove any mock-based fastmcp / ghl_mcp left by other modules.
    saved = {}
    for name in list(sys.modules):
        if name == "fastmcp" or name.startswith("fastmcp.") or name == "ghl_mcp":
            saved[name] = sys.modules.pop(name)

    try:
        import fastmcp  # the genuine package
        if isinstance(fastmcp, mock.MagicMock) or not hasattr(fastmcp.FastMCP, "list_tools"):
            pytest.skip("real fastmcp not importable in this environment")
        import ghl_mcp as real_mod
        real_mod = importlib.reload(real_mod)
        yield real_mod
    finally:
        for name in list(sys.modules):
            if name == "fastmcp" or name.startswith("fastmcp.") or name == "ghl_mcp":
                del sys.modules[name]
        sys.modules.update(saved)


# ---------------------------------------------------------------------------
# tools/list — registration + schema generation
# ---------------------------------------------------------------------------

class TestToolDiscovery:
    def test_all_tools_registered(self, real_ghl):
        tools = asyncio.run(real_ghl.mcp.list_tools())
        names = {t.name for t in tools}
        missing = ALL_TOOLS - names
        assert not missing, f"tools missing from MCP surface: {missing}"

    def test_every_tool_has_object_schema_and_description(self, real_ghl):
        tools = asyncio.run(real_ghl.mcp.list_tools())
        for t in tools:
            assert t.description and t.description.strip(), f"{t.name} has no description"
            schema = t.inputSchema
            assert isinstance(schema, dict), f"{t.name} schema not a dict"
            assert schema.get("type") == "object", f"{t.name} schema type != object"
            assert "properties" in schema, f"{t.name} schema missing properties"

    def test_required_params_surface_in_schema(self, real_ghl):
        tools = {t.name: t for t in asyncio.run(real_ghl.mcp.list_tools())}
        # ghl_send_message requires message_type + contact_id
        req = set(tools["ghl_send_message"].inputSchema.get("required", []))
        assert {"message_type", "contact_id"} <= req
        # ghl_get_contact requires contact_id
        assert "contact_id" in tools["ghl_get_contact"].inputSchema.get("required", [])


# ---------------------------------------------------------------------------
# tools/call — dispatch + error mapping across the real boundary
# ---------------------------------------------------------------------------

class TestToolInvocation:
    def test_valid_call_dispatches_and_returns_content(self, real_ghl, monkeypatch):
        # Mock the network layer the tool calls; assert dispatch + result marshalling.
        monkeypatch.setattr(real_ghl, "api", lambda *a, **kw: {"contact": {"id": "abc"}})
        result = asyncio.run(real_ghl.mcp.call_tool("ghl_get_contact", {"contact_id": "abc"}))
        # fastmcp wraps return values as a sequence of content parts
        assert result, "expected non-empty content"
        text = getattr(result[0], "text", "")
        assert "abc" in text

    def test_invalid_argument_maps_to_tool_error(self, real_ghl):
        from fastmcp.exceptions import ToolError
        # contact_id with a path-traversal payload must be rejected by validation,
        # surfacing as an MCP ToolError rather than reaching the network.
        with pytest.raises(ToolError):
            asyncio.run(real_ghl.mcp.call_tool("ghl_get_contact", {"contact_id": "../etc"}))

    def test_missing_required_argument_maps_to_tool_error(self, real_ghl):
        from fastmcp.exceptions import ToolError
        with pytest.raises(ToolError):
            asyncio.run(real_ghl.mcp.call_tool("ghl_send_message", {"message_type": "SMS"}))

    def test_unknown_tool_raises(self, real_ghl):
        from fastmcp.exceptions import ToolError
        with pytest.raises(ToolError):
            asyncio.run(real_ghl.mcp.call_tool("ghl_does_not_exist", {}))

    def test_send_message_contract_enforced_over_boundary(self, real_ghl, monkeypatch):
        # Even with valid arg types, the per-type content contract (#6) must fire
        # before any network call when dispatched through the real MCP boundary.
        from fastmcp.exceptions import ToolError
        called = {"n": 0}
        monkeypatch.setattr(real_ghl, "api", lambda *a, **kw: called.__setitem__("n", called["n"] + 1) or {})
        with pytest.raises(ToolError):
            asyncio.run(real_ghl.mcp.call_tool(
                "ghl_send_message", {"message_type": "SMS", "contact_id": "c1"}
            ))
        assert called["n"] == 0
