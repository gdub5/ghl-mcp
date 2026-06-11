"""Tests for calendar / appointment tools."""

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


class TestListCalendars:
    def test_happy_path(self, monkeypatch):
        calls = patch_api(monkeypatch, {"calendars": []})
        ghl_mcp.ghl_list_calendars()
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/calendars/"
        assert calls[0]["params"] == {"locationId": LOC}

    def test_group_and_drafted(self, monkeypatch):
        calls = patch_api(monkeypatch, {"calendars": []})
        ghl_mcp.ghl_list_calendars(group_id="grp1", show_drafted=True)
        p = calls[0]["params"]
        assert p["groupId"] == "grp1"
        assert p["showDrafted"] == "true"

    def test_bad_group_id_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="group_id"):
            ghl_mcp.ghl_list_calendars(group_id="../x")
        assert calls == []


class TestListAppointments:
    def test_by_contact_uses_contact_endpoint(self, monkeypatch):
        calls = patch_api(monkeypatch, {"events": []})
        ghl_mcp.ghl_list_appointments(contact_id="c1")
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/contacts/c1/appointments"
        assert calls[0]["params"] is None

    def test_contact_takes_precedence(self, monkeypatch):
        calls = patch_api(monkeypatch, {"events": []})
        ghl_mcp.ghl_list_appointments(contact_id="c1", calendar_id="cal1")
        assert calls[0]["path"] == "/contacts/c1/appointments"

    def test_by_calendar_with_date_range(self, monkeypatch):
        calls = patch_api(monkeypatch, {"events": []})
        ghl_mcp.ghl_list_appointments(
            calendar_id="cal1",
            start_time="2026-06-01T00:00:00Z",
            end_time="2026-06-30T00:00:00Z",
        )
        c = calls[0]
        assert c["path"] == "/calendars/events"
        assert c["params"]["calendarId"] == "cal1"
        assert c["params"]["locationId"] == LOC
        # ISO is converted to epoch-millis strings.
        assert c["params"]["startTime"] == str(1780272000 * 1000)
        assert c["params"]["endTime"].isdigit()

    def test_bare_date_converted_as_utc(self, monkeypatch):
        calls = patch_api(monkeypatch, {"events": []})
        ghl_mcp.ghl_list_appointments(
            user_id="u1", start_time="2026-06-10", end_time="2026-06-11",
        )
        assert calls[0]["params"]["userId"] == "u1"
        assert calls[0]["params"]["startTime"] == str(1781049600 * 1000)

    def test_requires_exactly_one_scope(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="exactly one of"):
            ghl_mcp.ghl_list_appointments(
                calendar_id="cal1", user_id="u1",
                start_time="2026-06-01", end_time="2026-06-02",
            )
        assert calls == []

    def test_no_scope_no_contact_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="exactly one of"):
            ghl_mcp.ghl_list_appointments()
        assert calls == []

    def test_scope_without_date_range_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="start_time and end_time"):
            ghl_mcp.ghl_list_appointments(calendar_id="cal1")
        assert calls == []


class TestGetAppointment:
    def test_happy_path(self, monkeypatch):
        calls = patch_api(monkeypatch, {"appointment": {"id": "evt1"}})
        ghl_mcp.ghl_get_appointment("evt1")
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/calendars/events/appointments/evt1"

    def test_bad_id_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="appointment_id"):
            ghl_mcp.ghl_get_appointment("../x")
        assert calls == []


class TestCreateAppointment:
    def test_required_fields_in_payload(self, monkeypatch):
        calls = patch_api(monkeypatch, {"id": "evt1"})
        ghl_mcp.ghl_create_appointment(
            calendar_id="cal1", contact_id="c1",
            start_time="2026-06-10T09:00:00-04:00",
        )
        c = calls[0]
        assert c["method"] == "POST"
        assert c["path"] == "/calendars/events/appointments"
        assert c["data"]["calendarId"] == "cal1"
        assert c["data"]["contactId"] == "c1"
        assert c["data"]["locationId"] == LOC
        assert c["data"]["startTime"] == "2026-06-10T09:00:00-04:00"

    def test_optional_fields_mapped(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_create_appointment(
            calendar_id="cal1", contact_id="c1",
            start_time="2026-06-10T09:00:00-04:00",
            end_time="2026-06-10T09:30:00-04:00",
            title="Intro Call",
            appointment_status="confirmed",
            meeting_location_type="gmeet",
            ignore_free_slot_validation=True,
        )
        d = calls[0]["data"]
        assert d["endTime"] == "2026-06-10T09:30:00-04:00"
        assert d["title"] == "Intro Call"
        assert d["appointmentStatus"] == "confirmed"
        assert d["meetingLocationType"] == "gmeet"
        assert d["ignoreFreeSlotValidation"] is True

    def test_invalid_status_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="appointment_status"):
            ghl_mcp.ghl_create_appointment(
                calendar_id="cal1", contact_id="c1",
                start_time="2026-06-10T09:00:00-04:00",
                appointment_status="bogus",
            )
        assert calls == []

    def test_invalid_location_type_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="meeting_location_type"):
            ghl_mcp.ghl_create_appointment(
                calendar_id="cal1", contact_id="c1",
                start_time="2026-06-10T09:00:00-04:00",
                meeting_location_type="carrier_pigeon",
            )
        assert calls == []

    def test_bad_start_time_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="start_time"):
            ghl_mcp.ghl_create_appointment(
                calendar_id="cal1", contact_id="c1", start_time="not-a-date",
            )
        assert calls == []


class TestUpdateAppointment:
    def test_only_provided_fields(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_update_appointment("evt1", start_time="2026-06-11T10:00:00-04:00")
        c = calls[0]
        assert c["method"] == "PUT"
        assert c["path"] == "/calendars/events/appointments/evt1"
        assert c["data"] == {"startTime": "2026-06-11T10:00:00-04:00"}

    def test_empty_update_rejected(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="at least one field"):
            ghl_mcp.ghl_update_appointment("evt1")
        assert calls == []


class TestCancelAppointment:
    def test_soft_cancel_sets_status(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_cancel_appointment("evt1")
        c = calls[0]
        assert c["method"] == "PUT"
        assert c["path"] == "/calendars/events/appointments/evt1"
        assert c["data"] == {"appointmentStatus": "cancelled"}

    def test_to_notify_passthrough(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_cancel_appointment("evt1", to_notify=False)
        assert calls[0]["data"]["toNotify"] is False
