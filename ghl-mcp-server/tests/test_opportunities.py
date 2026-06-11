"""Tests for opportunity read tools: pipelines, search, get."""

import os
import sys
import unittest.mock as mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

fastmcp_mock = mock.MagicMock()
fastmcp_mock.FastMCP.return_value.tool.return_value = lambda f: f
sys.modules["fastmcp"] = fastmcp_mock
sys.modules.pop("ghl_mcp", None)

import ghl_mcp
from ghl_client import LOC


def patch_api(monkeypatch, return_value):
    calls = []

    def fake_api(method, path, data=None, params=None):
        calls.append({"method": method, "path": path, "data": data, "params": params})
        if isinstance(return_value, Exception):
            raise return_value
        return return_value

    monkeypatch.setattr(ghl_mcp, "api", fake_api)
    return calls


class TestGetPipelines:
    def test_happy_path(self, monkeypatch):
        calls = patch_api(monkeypatch, {"pipelines": [{"id": "p1", "stages": []}]})
        ghl_mcp.ghl_get_pipelines()
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/opportunities/pipelines"
        assert calls[0]["params"] == {"locationId": LOC}  # camelCase here


class TestGetOpportunity:
    def test_happy_path(self, monkeypatch):
        calls = patch_api(monkeypatch, {"opportunity": {"id": "o1"}})
        ghl_mcp.ghl_get_opportunity("o1")
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/opportunities/o1"

    def test_bad_id_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="opportunity_id"):
            ghl_mcp.ghl_get_opportunity("../x")
        assert calls == []


class TestSearchOpportunities:
    def test_defaults_use_snake_case_location_id(self, monkeypatch):
        calls = patch_api(monkeypatch, {"opportunities": [], "meta": {}})
        ghl_mcp.ghl_search_opportunities()
        p = calls[0]["params"]
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/opportunities/search"
        assert p["location_id"] == LOC  # snake_case for this endpoint
        assert p["limit"] == 20

    def test_filters_mapped(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_search_opportunities(
            query="acme", pipeline_id="pipe1", stage_id="stage1",
            contact_id="c1", status="open", assigned_to="u1", limit=50,
        )
        p = calls[0]["params"]
        assert p["q"] == "acme"
        assert p["pipeline_id"] == "pipe1"
        assert p["pipeline_stage_id"] == "stage1"
        assert p["contact_id"] == "c1"
        assert p["status"] == "open"
        assert p["assigned_to"] == "u1"
        assert p["limit"] == 50

    def test_returns_full_envelope(self, monkeypatch):
        patch_api(monkeypatch, {"opportunities": [{"id": "o1"}], "meta": {"total": 1}})
        result = ghl_mcp.ghl_search_opportunities()
        assert result["meta"]["total"] == 1  # pagination metadata preserved

    def test_invalid_status_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="Invalid status"):
            ghl_mcp.ghl_search_opportunities(status="bogus")
        assert calls == []

    def test_all_status_allowed(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_search_opportunities(status="all")
        assert calls[0]["params"]["status"] == "all"

    def test_invalid_limit_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="limit"):
            ghl_mcp.ghl_search_opportunities(limit=0)
        assert calls == []

    def test_bad_pipeline_id_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="pipeline_id"):
            ghl_mcp.ghl_search_opportunities(pipeline_id="../x")
        assert calls == []
