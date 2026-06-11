"""Unit tests for ghl_client.api()."""

import sys
import os
import unittest.mock as mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import ghl_client


def _mock_response(status_code=200, json_body=None, headers=None, text=None):
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_body or {}
    resp.text = text if text is not None else str(json_body or {})
    resp.headers = headers or {}
    return resp


class TestApiSuccess:
    def test_returns_json_on_200(self, monkeypatch):
        expected = {"contact": {"id": "abc"}}
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _mock_response(200, expected),
        )
        result = ghl_client.api("GET", "/contacts/abc")
        assert result == expected

    def test_returns_json_on_201(self, monkeypatch):
        expected = {"id": "new-note"}
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _mock_response(201, expected),
        )
        result = ghl_client.api("POST", "/contacts/abc/notes", data={"body": "hi"})
        assert result == expected

    def test_passes_params(self, monkeypatch):
        calls = []

        def fake_request(*args, **kwargs):
            calls.append(kwargs)
            return _mock_response(200, {})

        monkeypatch.setattr("requests.request", fake_request)
        ghl_client.api("GET", "/contacts/", params={"query": "alice"})
        assert calls[0]["params"] == {"query": "alice"}

    def test_passes_json_body(self, monkeypatch):
        calls = []

        def fake_request(*args, **kwargs):
            calls.append(kwargs)
            return _mock_response(200, {})

        monkeypatch.setattr("requests.request", fake_request)
        ghl_client.api("POST", "/contacts/upsert", data={"firstName": "Alice"})
        assert calls[0]["json"] == {"firstName": "Alice"}


class TestApiErrors:
    def test_raises_on_400(self, monkeypatch):
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _mock_response(400, text="Bad Request"),
        )
        with pytest.raises(RuntimeError, match="GHL API error 400"):
            ghl_client.api("GET", "/contacts/bad")

    def test_raises_on_401(self, monkeypatch):
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _mock_response(401, text="Unauthorized"),
        )
        with pytest.raises(RuntimeError, match="GHL API error 401"):
            ghl_client.api("GET", "/contacts/x")

    def test_raises_on_404(self, monkeypatch):
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _mock_response(404, text="Not Found"),
        )
        with pytest.raises(RuntimeError, match="GHL API error 404"):
            ghl_client.api("GET", "/contacts/missing")

    def test_raises_on_500(self, monkeypatch):
        # 500 is retryable for idempotent GET; it raises only after max retries.
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _mock_response(500, text="Server Error"),
        )
        monkeypatch.setattr("time.sleep", lambda s: None)
        with pytest.raises(RuntimeError, match="GHL API error 500"):
            ghl_client.api("GET", "/contacts/x")

    def test_error_message_includes_path_and_body(self, monkeypatch):
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _mock_response(422, text="invalid field"),
        )
        with pytest.raises(RuntimeError) as exc_info:
            ghl_client.api("POST", "/contacts/upsert")
        msg = str(exc_info.value)
        assert "/contacts/upsert" in msg
        assert "422" in msg


class TestApiRetry:
    def test_retries_on_429_then_succeeds(self, monkeypatch):
        responses = [
            _mock_response(429, headers={"Retry-After": "0.01"}),
            _mock_response(200, {"ok": True}),
        ]
        call_count = 0

        def fake_request(*args, **kwargs):
            nonlocal call_count
            resp = responses[call_count]
            call_count += 1
            return resp

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: None)
        result = ghl_client.api("GET", "/contacts/")
        assert result == {"ok": True}
        assert call_count == 2

    def test_raises_after_max_retries_on_429(self, monkeypatch):
        monkeypatch.setattr(
            "requests.request",
            lambda *a, **kw: _mock_response(429, headers={"Retry-After": "0.01"}),
        )
        monkeypatch.setattr("time.sleep", lambda s: None)
        with pytest.raises(RuntimeError, match="GHL API error 429"):
            ghl_client.api("GET", "/contacts/")

    def test_respects_retry_after_header(self, monkeypatch):
        sleep_calls = []
        responses = [
            _mock_response(429, headers={"Retry-After": "2.5"}),
            _mock_response(200, {}),
        ]
        idx = 0

        def fake_request(*args, **kwargs):
            nonlocal idx
            resp = responses[idx]
            idx += 1
            return resp

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: sleep_calls.append(s))
        ghl_client.api("GET", "/contacts/")
        assert sleep_calls == [2.5]

    def test_defaults_retry_after_to_1_second(self, monkeypatch):
        sleep_calls = []
        responses = [
            _mock_response(429, headers={}),
            _mock_response(200, {}),
        ]
        idx = 0

        def fake_request(*args, **kwargs):
            nonlocal idx
            resp = responses[idx]
            idx += 1
            return resp

        monkeypatch.setattr("requests.request", fake_request)
        monkeypatch.setattr("time.sleep", lambda s: sleep_calls.append(s))
        ghl_client.api("GET", "/contacts/")
        assert sleep_calls == [1.0]
