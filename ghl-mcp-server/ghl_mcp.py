"""GHL FastMCP server — drop-in replacement for the broken official ghl-mcp.

Design notes:
- Empty string / empty list arguments are PRESERVED, not silently dropped, so
  callers can explicitly clear a field (e.g. tags=[] removes all tags).
  Required fields reject empty/None/whitespace-only values with ValueError.
- All custom field writes use `field_value` (the GHL v2 write-side key), which
  is the bug that broke the official MCP.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone

import fastmcp
from ghl_client import LOC, api, redact
from field_ids import (
    FIELD_BD_PRIORITY,
    FIELD_JOB_TITLE,
    FIELD_LINKEDIN_URL,
    FIELD_PERSON_ID,
    FIELD_RELATIONSHIP_FLAG,
    FIELD_RELATIONSHIP_ORIGIN,
    FIELD_RELATIONSHIP_STARTED,
    FIELD_SOURCE_COMMUNITY,
)

mcp = fastmcp.FastMCP("ghl")

_VALID_BD_PRIORITIES = {"P1", "P2", "P3", "WARM", "REVIEW", "REFERRAL", "SKIP", "DROPPED"}
_VALID_OPP_STATUSES  = {"open", "won", "lost", "abandoned"}
_VALID_OPP_SEARCH_STATUSES = _VALID_OPP_STATUSES | {"all"}
_VALID_MESSAGE_TYPES        = {"SMS", "Email", "WhatsApp", "IG", "FB", "Custom", "Live_Chat"}
_VALID_CONVERSATION_STATUS  = {"all", "read", "unread", "starred", "recents"}
_VALID_SORT                 = {"asc", "desc"}
_VALID_TEMPLATE_TYPES       = {"html", "folder", "import", "builder", "blank"}
_VALID_IMPORT_PROVIDERS     = {"mailchimp", "active_campaign", "kajabi"}
_VALID_BUILDER_VERSIONS     = {"1", "2"}
_VALID_POST_TYPES           = {"post", "story", "reel"}
_VALID_POST_STATUSES        = {"in_progress", "draft", "failed", "published",
                               "scheduled", "in_review", "notification_sent", "deleted"}
_VALID_LIST_POST_FILTERS    = {"recent", "all", "scheduled", "draft", "failed",
                               "in_review", "published", "in_progress", "deleted"}
_VALID_SOCIAL_PLATFORMS     = {"facebook", "instagram", "linkedin", "google",
                               "pinterest", "youtube", "tiktok"}
_VALID_INTERACTION_TYPES    = {"meeting", "call", "email", "linkedin",
                               "sms", "whatsapp", "note", "other"}
_VALID_APPOINTMENT_STATUSES   = {"new", "confirmed", "cancelled",
                                 "showed", "noshow", "invalid"}
_VALID_MEETING_LOCATION_TYPES = {"custom", "zoom", "gmeet", "phone",
                                 "address", "ms_teams", "google"}
_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
# Object keys may be a bare standard key ("contact") or a dotted custom-object
# key ("custom_objects.pet"); allow dots but nothing path/query-delimiting.
_OBJECT_KEY_RE = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$")

_MAX_NAME_LEN     = 200
_MAX_FIELD_LEN    = 10_000
_MAX_TAGS         = 50
_MAX_TAG_LEN      = 100
_MAX_MESSAGE_LEN  = 5_000      # plain-text / SMS body
_MAX_HTML_LEN     = 500_000    # email HTML body
_MAX_ATTACHMENTS  = 25
_MAX_NOTE_LEN     = 100_000    # contact note / logged-interaction body
_MAX_OBJECT_KEY_LEN = 100


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _validate_id(value: str, name: str) -> None:
    """Reject IDs that contain path/query delimiters or are empty."""
    if not isinstance(value, str) or not value or not _ID_RE.match(value):
        raise ValueError(
            f"Invalid {name} '{value}': must be 1-64 alphanumeric/dash/underscore characters."
        )


def _require_nonempty_str(value: object, name: str, max_len: int = _MAX_FIELD_LEN) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string, got {value!r}.")
    if len(value) > max_len:
        raise ValueError(f"{name} exceeds max length {max_len} (got {len(value)}).")
    return value


def _validate_optional_str(value: object, name: str, max_len: int = _MAX_FIELD_LEN) -> None:
    """Allow None; otherwise require a string within max_len. Empty string is allowed
    (callers may intentionally clear a field), but non-string types are rejected so
    a stray dict/list/number can't be marshalled into the GHL payload."""
    if value is None:
        return
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string or None, got {type(value).__name__}.")
    if len(value) > max_len:
        raise ValueError(f"{name} exceeds max length {max_len} (got {len(value)}).")


def _validate_tags(tags: object) -> list[str]:
    """Validate a tag list. Empty list is allowed (means 'clear all tags')."""
    if not isinstance(tags, list):
        raise ValueError(f"tags must be a list of strings, got {type(tags).__name__}.")
    if len(tags) > _MAX_TAGS:
        raise ValueError(f"tags list exceeds max length {_MAX_TAGS} (got {len(tags)}).")
    for i, t in enumerate(tags):
        if not isinstance(t, str) or not t.strip():
            raise ValueError(f"tags[{i}] must be a non-empty string, got {t!r}.")
        if len(t) > _MAX_TAG_LEN:
            raise ValueError(f"tags[{i}] exceeds max length {_MAX_TAG_LEN} (got {len(t)}).")
    return tags


def _validate_finite(value: float, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{name} must be numeric, got {type(value).__name__}.")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}.")
    return float(value)


def _validate_object_key(value: str) -> str:
    """Validate a custom-fields object key (e.g. 'contact' or 'custom_objects.pet')."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_OBJECT_KEY_LEN
        or not _OBJECT_KEY_RE.match(value)
    ):
        raise ValueError(
            f"Invalid object_key '{value}': must be a dotted alphanumeric key "
            f"(e.g. 'contact' or 'custom_objects.pet'), max {_MAX_OBJECT_KEY_LEN} chars."
        )
    return value


def _validate_datetime(value: str, name: str) -> str:
    """Accept an ISO-8601 date (YYYY-MM-DD) or datetime string; reject anything else.

    GHL accepts both a bare date and a full timestamp for due dates / event times.
    A trailing 'Z' is normalized so datetime.fromisoformat (pre-3.11) accepts it.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty ISO-8601 date/datetime string, got {value!r}.")
    candidate = value.strip()
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
        return value
    except ValueError:
        pass
    iso = candidate[:-1] + "+00:00" if candidate.endswith(("Z", "z")) else candidate
    # Strip fractional seconds for the parse check: datetime.fromisoformat on
    # Python < 3.11 rejects fractional seconds combined with a timezone offset.
    # We only validate here; the original value is passed through to GHL intact.
    iso = re.sub(r"\.\d+", "", iso)
    try:
        datetime.fromisoformat(iso)
    except ValueError:
        raise ValueError(
            f"{name} must be an ISO-8601 date (YYYY-MM-DD) or datetime, got {value!r}."
        )
    return value


def _iso_to_epoch_millis(value: str, name: str) -> str:
    """Convert an ISO-8601 date/datetime to a string of epoch milliseconds (UTC).

    GHL's GET /calendars/events endpoint takes startTime/endTime as epoch millis,
    unlike the appointment create/update endpoints which take ISO timestamps. We
    accept ISO everywhere for caller consistency and convert here. A naive
    datetime (no timezone offset) is interpreted as UTC.
    """
    _validate_datetime(value, name)
    candidate = value.strip()
    iso = candidate[:-1] + "+00:00" if candidate.endswith(("Z", "z")) else candidate
    iso = re.sub(r"\.\d+", "", iso)
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return str(int(dt.timestamp() * 1000))


def _appointment_optional_payload(
    title: str | None,
    appointment_status: str | None,
    assigned_user_id: str | None,
    address: str | None,
    meeting_location_type: str | None,
    description: str | None,
    to_notify: bool | None,
    ignore_free_slot_validation: bool | None,
) -> dict:
    """Validate and assemble the optional appointment fields shared by create/update."""
    if title is not None:
        _require_nonempty_str(title, "title", _MAX_NAME_LEN)
    if appointment_status is not None and appointment_status not in _VALID_APPOINTMENT_STATUSES:
        raise ValueError(
            f"Invalid appointment_status '{appointment_status}'. Must be one of: "
            f"{', '.join(sorted(_VALID_APPOINTMENT_STATUSES))}"
        )
    if assigned_user_id is not None:
        _validate_id(assigned_user_id, "assigned_user_id")
    _validate_optional_str(address, "address", _MAX_FIELD_LEN)
    if meeting_location_type is not None and meeting_location_type not in _VALID_MEETING_LOCATION_TYPES:
        raise ValueError(
            f"Invalid meeting_location_type '{meeting_location_type}'. Must be one of: "
            f"{', '.join(sorted(_VALID_MEETING_LOCATION_TYPES))}"
        )
    _validate_optional_str(description, "description", _MAX_FIELD_LEN)
    for n, v in (("to_notify", to_notify),
                 ("ignore_free_slot_validation", ignore_free_slot_validation)):
        if v is not None and not isinstance(v, bool):
            raise ValueError(f"{n} must be a boolean, got {type(v).__name__}.")

    payload: dict = {}
    if title is not None:                  payload["title"]                  = title
    if appointment_status is not None:     payload["appointmentStatus"]      = appointment_status
    if assigned_user_id is not None:       payload["assignedUserId"]         = assigned_user_id
    if address is not None:                payload["address"]                = address
    if meeting_location_type is not None:  payload["meetingLocationType"]    = meeting_location_type
    if description is not None:            payload["description"]            = description
    if to_notify is not None:              payload["toNotify"]               = to_notify
    if ignore_free_slot_validation is not None:
        payload["ignoreFreeSlotValidation"] = ignore_free_slot_validation
    return payload


def _build_interaction_note(
    interaction_type: str,
    summary: str,
    occurred_at: str | None,
    link: str | None,
    title: str | None,
) -> str:
    """Render a logged interaction as a structured, human- and grep-readable note body.

    Logged interactions are stored as contact notes (not conversation messages):
    the conversations message API requires a conversationProviderId that a Private
    Integration token does not have, whereas notes need only the contact ID and
    land in the same contact timeline.
    """
    header = f"[{interaction_type.upper()}"
    if occurred_at:
        header += f" - {occurred_at.strip()}"
    header += "]"
    parts = [header]
    if title:
        parts.append(title.strip())
    parts.append(summary.strip())
    if link:
        parts.append(f"Link: {link.strip()}")
    return "\n".join(parts)


def _build_custom_fields(
    person_id: str | None,
    job_title: str | None,
    linkedin_url: str | None,
    bd_priority: str | None,
    relationship_flag: str | None,
    relationship_origin: str | None,
    relationship_started: str | None,
    source_community: str | None,
    custom_fields: dict | None = None,
) -> list[dict]:
    """Return a customFields array using the field_value key GHL v2 requires on write."""
    # Type/length-guard every free-text custom field so a stray dict/list/number
    # or an oversized blob can't be marshalled straight into the GHL payload.
    _validate_optional_str(person_id,           "person_id",           _MAX_NAME_LEN)
    _validate_optional_str(job_title,           "job_title",           _MAX_NAME_LEN)
    _validate_optional_str(linkedin_url,        "linkedin_url",        _MAX_FIELD_LEN)
    _validate_optional_str(relationship_flag,   "relationship_flag",   _MAX_NAME_LEN)
    _validate_optional_str(relationship_origin, "relationship_origin", _MAX_FIELD_LEN)
    _validate_optional_str(source_community,    "source_community",    _MAX_FIELD_LEN)

    if bd_priority is not None and bd_priority not in _VALID_BD_PRIORITIES:
        raise ValueError(
            f"Invalid bd_priority '{bd_priority}'. "
            f"Must be one of: {', '.join(sorted(_VALID_BD_PRIORITIES))}"
        )

    if relationship_started is not None:
        try:
            datetime.strptime(relationship_started, "%Y-%m-%d")
        except (ValueError, TypeError):
            raise ValueError(
                f"Invalid relationship_started '{relationship_started}': must be YYYY-MM-DD."
            )

    mapping = [
        ("person_id",            FIELD_PERSON_ID,            person_id),
        ("job_title",            FIELD_JOB_TITLE,            job_title),
        ("linkedin_url",         FIELD_LINKEDIN_URL,         linkedin_url),
        ("bd_priority",          FIELD_BD_PRIORITY,          bd_priority),
        ("relationship_flag",    FIELD_RELATIONSHIP_FLAG,    relationship_flag),
        ("relationship_origin",  FIELD_RELATIONSHIP_ORIGIN,  relationship_origin),
        ("relationship_started", FIELD_RELATIONSHIP_STARTED, relationship_started),
        ("source_community",     FIELD_SOURCE_COMMUNITY,     source_community),
    ]
    out = []
    for name, fid, val in mapping:
        if val is None:
            continue
        if not fid:
            raise ValueError(
                f"Custom field '{name}' has no field ID configured for this "
                f"location. Discover your IDs with ghl_get_custom_fields, then "
                f"set the matching GHL_FIELD_* environment variable (or edit "
                f"field_ids.py) — or pass custom_fields={{'<fieldId>': value}} "
                f"instead."
            )
        out.append({"id": fid, "field_value": val})

    if custom_fields is not None:
        if not isinstance(custom_fields, dict):
            raise ValueError(
                f"custom_fields must be a dict of {{fieldId: value}}, "
                f"got {type(custom_fields).__name__}."
            )
        for fid, val in custom_fields.items():
            _validate_id(fid, "custom_fields field ID")
            if isinstance(val, str):
                _require_nonempty_str(val, f"custom_fields[{fid}]", _MAX_FIELD_LEN)
            elif isinstance(val, list):
                # CHECKBOX / MULTIPLE_OPTIONS fields take an array of option labels.
                if not val or not all(isinstance(x, str) and x for x in val):
                    raise ValueError(
                        f"custom_fields[{fid}] list values must be non-empty strings."
                    )
            else:
                raise ValueError(
                    f"custom_fields[{fid}] must be a string or a list of strings, "
                    f"got {type(val).__name__}."
                )
            out.append({"id": fid, "field_value": val})

    return out


def _expect_list(result: object, key: str, context: str) -> list[dict]:
    """Extract a list of dicts from an API response or raise loudly on shape mismatch."""
    if isinstance(result, dict):
        value = result.get(key)
        if isinstance(value, list) and all(isinstance(x, dict) for x in value):
            return value
    # Redact before surfacing: a drifted/malformed response can contain contact
    # PII or tokens, and this message propagates into the MCP error payload.
    raise RuntimeError(
        f"Unexpected GHL API response shape for {context}: "
        f"expected dict with '{key}' list of objects, got {type(result).__name__}: "
        f"{redact(str(result))[:200]}"
    )


# ---------------------------------------------------------------------------
# Custom field discovery
# ---------------------------------------------------------------------------

@mcp.tool()
def ghl_get_custom_fields(object_key: str = "contact") -> dict:
    """List custom field definitions (id, name, dataType, options) for an object.

    Use this to discover the field IDs needed elsewhere instead of hardcoding
    them. `object_key` is "contact" or "opportunity" for standard objects, or a
    "custom_objects.<name>" key for a custom object.
    """
    _validate_object_key(object_key)
    return api(
        "GET",
        f"/custom-fields/object-key/{object_key}",
        params={"locationId": LOC},
    )


# ---------------------------------------------------------------------------
# Contact tools
# ---------------------------------------------------------------------------

@mcp.tool()
def ghl_upsert_contact(
    first_name: str,
    last_name: str,
    email: str | None = None,
    company: str | None = None,
    linkedin_url: str | None = None,
    person_id: str | None = None,
    job_title: str | None = None,
    bd_priority: str | None = None,
    relationship_flag: str | None = None,
    relationship_origin: str | None = None,
    relationship_started: str | None = None,
    source_community: str | None = None,
    custom_fields: dict | None = None,
    tags: list[str] | None = None,
    source: str | None = None,
) -> dict:
    """Create or update a GHL contact. Correctly persists all custom fields.

    The named custom-field parameters (person_id, job_title, ...) require the
    matching IDs to be configured (see field_ids.py). For any other field —
    or instead of configuring field_ids.py at all — pass
    custom_fields={"<fieldId>": <value>} with IDs from ghl_get_custom_fields;
    values are strings, or lists of option labels for CHECKBOX /
    MULTIPLE_OPTIONS fields.
    """
    _require_nonempty_str(first_name, "first_name", _MAX_NAME_LEN)
    _require_nonempty_str(last_name,  "last_name",  _MAX_NAME_LEN)
    if tags is not None:
        _validate_tags(tags)

    payload: dict = {
        "locationId": LOC,
        "firstName": first_name,
        "lastName": last_name,
    }
    if email is not None:
        payload["email"] = email
    if company is not None:
        payload["companyName"] = company
    if tags is not None:
        payload["tags"] = tags
    if source is not None:
        payload["source"] = source

    cf_payload = _build_custom_fields(
        person_id, job_title, linkedin_url, bd_priority,
        relationship_flag, relationship_origin, relationship_started, source_community,
        custom_fields=custom_fields,
    )
    if cf_payload:
        payload["customFields"] = cf_payload

    return api("POST", "/contacts/upsert", data=payload)


@mcp.tool()
def ghl_update_contact(
    contact_id: str,
    first_name: str | None = None,
    last_name: str | None = None,
    email: str | None = None,
    company: str | None = None,
    linkedin_url: str | None = None,
    person_id: str | None = None,
    job_title: str | None = None,
    bd_priority: str | None = None,
    relationship_flag: str | None = None,
    relationship_origin: str | None = None,
    relationship_started: str | None = None,
    source_community: str | None = None,
    custom_fields: dict | None = None,
    tags: list[str] | None = None,
) -> dict:
    """Update a GHL contact by ID. Only provided fields are changed.

    custom_fields={"<fieldId>": <value>} writes arbitrary custom fields by ID
    (see ghl_get_custom_fields); the named parameters require field_ids.py /
    GHL_FIELD_* configuration.
    """
    _validate_id(contact_id, "contact_id")
    if tags is not None:
        _validate_tags(tags)

    payload: dict = {}
    if first_name is not None:
        payload["firstName"] = first_name
    if last_name is not None:
        payload["lastName"] = last_name
    if email is not None:
        payload["email"] = email
    if company is not None:
        payload["companyName"] = company
    if tags is not None:
        payload["tags"] = tags

    cf_payload = _build_custom_fields(
        person_id, job_title, linkedin_url, bd_priority,
        relationship_flag, relationship_origin, relationship_started, source_community,
        custom_fields=custom_fields,
    )
    if cf_payload:
        payload["customFields"] = cf_payload

    if not payload:
        raise ValueError(
            "ghl_update_contact requires at least one field to update; "
            "refusing to send an empty PUT."
        )

    return api("PUT", f"/contacts/{contact_id}", data=payload)


@mcp.tool()
def ghl_get_contact(contact_id: str) -> dict:
    """Fetch a GHL contact by ID. Returns contact data including custom fields."""
    _validate_id(contact_id, "contact_id")
    return api("GET", f"/contacts/{contact_id}")


@mcp.tool()
def ghl_search_contacts(
    query: str | None = None,
    tags: list[str] | None = None,
    limit: int = 20,
) -> list[dict]:
    """Search GHL contacts by name/email query or tag filter."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 100):
        raise ValueError(f"limit must be an integer in [1, 100], got {limit!r}.")

    if tags is not None:
        _validate_tags(tags)
        # An explicit empty tag list is almost always a mistake: the old code
        # fell through to an unfiltered GET and returned the default contact
        # page, leaking far more data than the caller asked for. Reject it.
        if not tags:
            raise ValueError(
                "tags filter cannot be an empty list; omit tags to search "
                "without a tag filter."
            )
        payload = {
            "locationId": LOC,
            "filters": [
                {"field": "tags", "operator": "contains", "value": tag}
                for tag in tags
            ],
            "pageLimit": limit,
        }
        result = api("POST", "/contacts/search", data=payload)
        return _expect_list(result, "contacts", "contacts/search")

    params = {"locationId": LOC, "limit": limit}
    if query is not None:
        params["query"] = query
    result = api("GET", "/contacts/", params=params)
    return _expect_list(result, "contacts", "contacts/")


# ---------------------------------------------------------------------------
# Notes tools
# ---------------------------------------------------------------------------

@mcp.tool()
def ghl_create_note(contact_id: str, body: str) -> dict:
    """Create a note on a GHL contact. Returns the created note object."""
    _validate_id(contact_id, "contact_id")
    _require_nonempty_str(body, "body")
    return api("POST", f"/contacts/{contact_id}/notes", data={"body": body})


@mcp.tool()
def ghl_list_notes(contact_id: str) -> list[dict]:
    """List all notes on a GHL contact.

    Note: returns whatever GHL returns in a single response — pagination is
    not yet implemented. Callers should treat this as 'first page' for contacts
    with very many notes.
    """
    _validate_id(contact_id, "contact_id")
    result = api("GET", f"/contacts/{contact_id}/notes")
    return _expect_list(result, "notes", f"contacts/{contact_id}/notes")


@mcp.tool()
def ghl_update_note(contact_id: str, note_id: str, body: str) -> dict:
    """Update the body of an existing note on a GHL contact."""
    _validate_id(contact_id, "contact_id")
    _validate_id(note_id, "note_id")
    _require_nonempty_str(body, "body", _MAX_NOTE_LEN)
    return api("PUT", f"/contacts/{contact_id}/notes/{note_id}", data={"body": body})


@mcp.tool()
def ghl_delete_note(contact_id: str, note_id: str) -> dict:
    """Delete a note from a GHL contact."""
    _validate_id(contact_id, "contact_id")
    _validate_id(note_id, "note_id")
    return api("DELETE", f"/contacts/{contact_id}/notes/{note_id}")


# ---------------------------------------------------------------------------
# Interaction logging
# ---------------------------------------------------------------------------

@mcp.tool()
def ghl_log_interaction(
    contact_id: str,
    interaction_type: str,
    summary: str,
    occurred_at: str | None = None,
    link: str | None = None,
    title: str | None = None,
) -> dict:
    """Log an off-platform interaction (meeting, call, email, LinkedIn DM, etc.)
    to a contact's timeline as a structured note.

    `interaction_type` is one of: meeting, call, email, linkedin, sms, whatsapp,
    note, other. `occurred_at` is an ISO-8601 date/datetime. `link` is an optional
    http(s) URL to an external record (e.g. a Granola meeting transcript), which
    is appended to the note so the interaction links back to its source.

    This writes a contact note rather than a conversation message: the GHL
    conversations message API requires a conversationProviderId that Private
    Integration tokens do not have, while notes need only the contact ID and
    appear in the same timeline.
    """
    _validate_id(contact_id, "contact_id")
    if interaction_type not in _VALID_INTERACTION_TYPES:
        raise ValueError(
            f"Invalid interaction_type '{interaction_type}'. Must be one of: "
            f"{', '.join(sorted(_VALID_INTERACTION_TYPES))}"
        )
    _require_nonempty_str(summary, "summary", _MAX_NOTE_LEN)
    if occurred_at is not None:
        _validate_datetime(occurred_at, "occurred_at")
    if title is not None:
        _require_nonempty_str(title, "title", _MAX_NAME_LEN)
    if link is not None:
        _require_nonempty_str(link, "link", _MAX_FIELD_LEN)
        if not re.match(r"^https?://", link.strip(), re.I):
            raise ValueError(f"link must be an http(s) URL, got {link!r}.")

    body = _build_interaction_note(interaction_type, summary, occurred_at, link, title)
    if len(body) > _MAX_NOTE_LEN:
        raise ValueError(f"composed note body exceeds max length {_MAX_NOTE_LEN}.")
    return api("POST", f"/contacts/{contact_id}/notes", data={"body": body})


# ---------------------------------------------------------------------------
# Tags tools
# ---------------------------------------------------------------------------

@mcp.tool()
def ghl_add_tags(contact_id: str, tags: list[str]) -> dict:
    """Add tags to a GHL contact."""
    _validate_id(contact_id, "contact_id")
    _validate_tags(tags)
    if not tags:
        raise ValueError("ghl_add_tags requires at least one tag (got empty list).")
    return api("POST", f"/contacts/{contact_id}/tags", data={"tags": tags})


@mcp.tool()
def ghl_remove_tags(contact_id: str, tags: list[str]) -> dict:
    """Remove tags from a GHL contact."""
    _validate_id(contact_id, "contact_id")
    _validate_tags(tags)
    if not tags:
        raise ValueError("ghl_remove_tags requires at least one tag (got empty list).")
    return api("DELETE", f"/contacts/{contact_id}/tags", data={"tags": tags})


# ---------------------------------------------------------------------------
# Task tools
# ---------------------------------------------------------------------------

@mcp.tool()
def ghl_create_task(
    contact_id: str,
    title: str,
    due_date: str,
    body: str | None = None,
    assigned_to: str | None = None,
    completed: bool = False,
) -> dict:
    """Create a follow-up task on a GHL contact.

    `due_date` is an ISO-8601 date (YYYY-MM-DD) or datetime. `completed` defaults
    to False (GHL requires the field on create).
    """
    _validate_id(contact_id, "contact_id")
    _require_nonempty_str(title, "title", _MAX_NAME_LEN)
    _validate_datetime(due_date, "due_date")
    _validate_optional_str(body, "body", _MAX_FIELD_LEN)
    if assigned_to is not None:
        _validate_id(assigned_to, "assigned_to")
    if not isinstance(completed, bool):
        raise ValueError(f"completed must be a boolean, got {type(completed).__name__}.")

    payload: dict = {"title": title, "dueDate": due_date, "completed": completed}
    if body is not None:
        payload["body"] = body
    if assigned_to is not None:
        payload["assignedTo"] = assigned_to

    return api("POST", f"/contacts/{contact_id}/tasks", data=payload)


@mcp.tool()
def ghl_list_tasks(contact_id: str) -> list[dict]:
    """List all tasks on a GHL contact."""
    _validate_id(contact_id, "contact_id")
    result = api("GET", f"/contacts/{contact_id}/tasks")
    context = f"contacts/{contact_id}/tasks"
    if isinstance(result, dict):
        return _expect_list(result, "tasks", context)
    # Some GHL list routes return a bare array; still require objects, not scalars.
    if isinstance(result, list) and all(isinstance(x, dict) for x in result):
        return result
    raise RuntimeError(
        f"Unexpected GHL API response shape for {context}: "
        f"expected a list of objects or a dict with a 'tasks' list, "
        f"got {type(result).__name__}: {redact(str(result))[:200]}"
    )


@mcp.tool()
def ghl_update_task(
    contact_id: str,
    task_id: str,
    title: str | None = None,
    body: str | None = None,
    due_date: str | None = None,
    completed: bool | None = None,
    assigned_to: str | None = None,
) -> dict:
    """Update a contact task. Set `completed=True` to mark it done. Only provided
    fields are changed; at least one must be given."""
    _validate_id(contact_id, "contact_id")
    _validate_id(task_id, "task_id")
    if title is not None:
        _require_nonempty_str(title, "title", _MAX_NAME_LEN)
    _validate_optional_str(body, "body", _MAX_FIELD_LEN)
    if due_date is not None:
        _validate_datetime(due_date, "due_date")
    if completed is not None and not isinstance(completed, bool):
        raise ValueError(f"completed must be a boolean or None, got {type(completed).__name__}.")
    if assigned_to is not None:
        _validate_id(assigned_to, "assigned_to")

    payload: dict = {}
    if title is not None:
        payload["title"] = title
    if body is not None:
        payload["body"] = body
    if due_date is not None:
        payload["dueDate"] = due_date
    if completed is not None:
        payload["completed"] = completed
    if assigned_to is not None:
        payload["assignedTo"] = assigned_to

    if not payload:
        raise ValueError(
            "ghl_update_task requires at least one field to update; "
            "refusing to send an empty PUT."
        )

    return api("PUT", f"/contacts/{contact_id}/tasks/{task_id}", data=payload)


# ---------------------------------------------------------------------------
# Workflow enrollment tools
# ---------------------------------------------------------------------------

@mcp.tool()
def ghl_add_to_workflow(
    contact_id: str,
    workflow_id: str,
    event_start_time: str | None = None,
) -> dict:
    """Enroll a contact into a GHL workflow (automation).

    `event_start_time` (ISO-8601) optionally defers when the workflow starts.
    """
    _validate_id(contact_id, "contact_id")
    _validate_id(workflow_id, "workflow_id")
    payload: dict = {}
    if event_start_time is not None:
        _validate_datetime(event_start_time, "event_start_time")
        payload["eventStartTime"] = event_start_time
    return api("POST", f"/contacts/{contact_id}/workflow/{workflow_id}", data=payload)


@mcp.tool()
def ghl_remove_from_workflow(contact_id: str, workflow_id: str) -> dict:
    """Remove a contact from a GHL workflow."""
    _validate_id(contact_id, "contact_id")
    _validate_id(workflow_id, "workflow_id")
    return api("DELETE", f"/contacts/{contact_id}/workflow/{workflow_id}")


# ---------------------------------------------------------------------------
# Opportunity tools
# ---------------------------------------------------------------------------

@mcp.tool()
def ghl_create_opportunity(
    pipeline_id: str,
    name: str,
    contact_id: str,
    stage_id: str | None = None,
    status: str = "open",
    monetary_value: float | None = None,
    assigned_to: str | None = None,
) -> dict:
    """Create a new opportunity (deal) in a pipeline for a contact.

    `status` is one of open, won, lost, abandoned. Use ghl_get_pipelines to
    discover pipeline_id / stage_id.
    """
    _validate_id(pipeline_id, "pipeline_id")
    _validate_id(contact_id, "contact_id")
    _require_nonempty_str(name, "name", _MAX_NAME_LEN)
    if status not in _VALID_OPP_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'. Must be one of: {', '.join(sorted(_VALID_OPP_STATUSES))}"
        )
    if stage_id is not None:
        _validate_id(stage_id, "stage_id")
    if monetary_value is not None:
        _validate_finite(monetary_value, "monetary_value")
    if assigned_to is not None:
        _validate_id(assigned_to, "assigned_to")

    payload: dict = {
        "pipelineId": pipeline_id,
        "locationId": LOC,
        "name": name,
        "status": status,
        "contactId": contact_id,
    }
    if stage_id is not None:
        payload["pipelineStageId"] = stage_id
    if monetary_value is not None:
        payload["monetaryValue"] = monetary_value
    if assigned_to is not None:
        payload["assignedTo"] = assigned_to

    return api("POST", "/opportunities/", data=payload)


@mcp.tool()
def ghl_upsert_opportunity(
    pipeline_id: str,
    contact_id: str,
    name: str | None = None,
    stage_id: str | None = None,
    status: str | None = None,
    monetary_value: float | None = None,
    assigned_to: str | None = None,
) -> dict:
    """Create or update an opportunity for a contact in a pipeline (idempotent).

    GHL matches on contact + pipeline to decide create vs. update. NOTE: the
    documented upsert DTO is inconsistent (it marks follower fields as required
    and does not list contactId); contactId is sent for matching and the
    follower fields default to a no-op. Verify behavior against the live API
    before relying on this for dedup-critical flows — prefer ghl_create_opportunity
    plus ghl_update_opportunity if upsert matching proves unreliable.
    """
    _validate_id(pipeline_id, "pipeline_id")
    _validate_id(contact_id, "contact_id")
    if name is not None:
        _require_nonempty_str(name, "name", _MAX_NAME_LEN)
    if status is not None and status not in _VALID_OPP_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'. Must be one of: {', '.join(sorted(_VALID_OPP_STATUSES))}"
        )
    if stage_id is not None:
        _validate_id(stage_id, "stage_id")
    if monetary_value is not None:
        _validate_finite(monetary_value, "monetary_value")
    if assigned_to is not None:
        _validate_id(assigned_to, "assigned_to")

    payload: dict = {
        "pipelineId": pipeline_id,
        "locationId": LOC,
        "contactId": contact_id,
        # Required by the upsert DTO; defaulted to an explicit no-op so we never
        # silently mutate followers as a side effect of an upsert.
        "followers": [],
        "isRemoveAllFollowers": False,
        "followersActionType": "add",
    }
    if name is not None:
        payload["name"] = name
    if status is not None:
        payload["status"] = status
    if stage_id is not None:
        payload["pipelineStageId"] = stage_id
    if monetary_value is not None:
        payload["monetaryValue"] = monetary_value
    if assigned_to is not None:
        payload["assignedTo"] = assigned_to

    return api("POST", "/opportunities/upsert", data=payload)


@mcp.tool()
def ghl_update_opportunity(
    opportunity_id: str,
    stage_id: str | None = None,
    status: str | None = None,
    monetary_value: float | None = None,
    name: str | None = None,
) -> dict:
    """Update a GHL opportunity stage, status, or monetary value."""
    _validate_id(opportunity_id, "opportunity_id")
    if stage_id is not None:
        _validate_id(stage_id, "stage_id")
    if status is not None and status not in _VALID_OPP_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'. Must be one of: {', '.join(sorted(_VALID_OPP_STATUSES))}"
        )
    if monetary_value is not None:
        _validate_finite(monetary_value, "monetary_value")
    if name is not None:
        _require_nonempty_str(name, "name", _MAX_NAME_LEN)

    payload: dict = {}
    if stage_id is not None:
        # GHL v2 PUT /opportunities/{id} expects `pipelineStageId`; the bare v1
        # `stageId` is rejected with a 422 ("property stageId should not exist").
        payload["pipelineStageId"] = stage_id
    if status is not None:
        payload["status"] = status
    if monetary_value is not None:
        payload["monetaryValue"] = monetary_value
    if name is not None:
        payload["name"] = name

    if not payload:
        raise ValueError("At least one field (stage_id, status, monetary_value, name) must be provided.")

    return api("PUT", f"/opportunities/{opportunity_id}", data=payload)


@mcp.tool()
def ghl_get_pipelines() -> dict:
    """List opportunity pipelines for the location, including their stages.

    Use this to discover the pipeline_id and stage_id values needed by
    ghl_search_opportunities and ghl_update_opportunity.
    """
    return api("GET", "/opportunities/pipelines", params={"locationId": LOC})


@mcp.tool()
def ghl_get_opportunity(opportunity_id: str) -> dict:
    """Fetch a single GHL opportunity by ID."""
    _validate_id(opportunity_id, "opportunity_id")
    return api("GET", f"/opportunities/{opportunity_id}")


@mcp.tool()
def ghl_search_opportunities(
    query: str | None = None,
    pipeline_id: str | None = None,
    stage_id: str | None = None,
    contact_id: str | None = None,
    status: str | None = None,
    assigned_to: str | None = None,
    limit: int = 20,
) -> dict:
    """Search/list GHL opportunities for the location.

    `status` is one of: open, won, lost, abandoned, all. Filter by pipeline,
    stage, contact, or assignee. Returns the full response envelope (including
    `meta` pagination), since opportunity result sets can span many pages.

    Note: this endpoint uses the snake_case `location_id` query parameter, unlike
    most other GHL v2 routes which use `locationId`.
    """
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 100):
        raise ValueError(f"limit must be an integer in [1, 100], got {limit!r}.")
    if status is not None and status not in _VALID_OPP_SEARCH_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'. Must be one of: "
            f"{', '.join(sorted(_VALID_OPP_SEARCH_STATUSES))}"
        )
    if pipeline_id is not None:
        _validate_id(pipeline_id, "pipeline_id")
    if stage_id is not None:
        _validate_id(stage_id, "stage_id")
    if contact_id is not None:
        _validate_id(contact_id, "contact_id")

    params: dict = {"location_id": LOC, "limit": limit}
    if query is not None:
        params["q"] = query
    if pipeline_id is not None:
        params["pipeline_id"] = pipeline_id
    if stage_id is not None:
        params["pipeline_stage_id"] = stage_id
    if contact_id is not None:
        params["contact_id"] = contact_id
    if status is not None:
        params["status"] = status
    if assigned_to is not None:
        params["assigned_to"] = assigned_to

    return api("GET", "/opportunities/search", params=params)


# ---------------------------------------------------------------------------
# Conversations tools
# ---------------------------------------------------------------------------

@mcp.tool()
def ghl_search_conversations(
    query: str | None = None,
    contact_id: str | None = None,
    status: str | None = None,
    assigned_to: str | None = None,
    limit: int = 20,
    sort: str | None = None,
    sort_by: str | None = None,
    start_after_date: float | None = None,
) -> dict:
    """Search GHL conversations.

    `status` is one of: all, read, unread, starred, recents.
    `sort` is asc or desc; `sort_by` selects which timestamp to sort on.
    `assigned_to` accepts comma-separated user IDs or the literal "unassigned".
    """
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 100):
        raise ValueError(f"limit must be an integer in [1, 100], got {limit!r}.")
    if status is not None and status not in _VALID_CONVERSATION_STATUS:
        raise ValueError(
            f"Invalid status '{status}'. Must be one of: {', '.join(sorted(_VALID_CONVERSATION_STATUS))}"
        )
    if sort is not None and sort not in _VALID_SORT:
        raise ValueError(f"Invalid sort '{sort}'. Must be 'asc' or 'desc'.")
    if contact_id is not None:
        _validate_id(contact_id, "contact_id")
    if start_after_date is not None:
        _validate_finite(start_after_date, "start_after_date")

    params: dict = {"locationId": LOC, "limit": limit}
    if query is not None:
        params["query"] = query
    if contact_id is not None:
        params["contactId"] = contact_id
    if status is not None:
        params["status"] = status
    if assigned_to is not None:
        params["assignedTo"] = assigned_to
    if sort is not None:
        params["sort"] = sort
    if sort_by is not None:
        params["sortBy"] = sort_by
    if start_after_date is not None:
        params["startAfterDate"] = start_after_date

    return api("GET", "/conversations/search", params=params)


@mcp.tool()
def ghl_get_messages(
    conversation_id: str,
    limit: int = 20,
    last_message_id: str | None = None,
    message_type: str | None = None,
) -> dict:
    """Get messages from a conversation. `message_type` filters by GHL message type."""
    _validate_id(conversation_id, "conversation_id")
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 100):
        raise ValueError(f"limit must be an integer in [1, 100], got {limit!r}.")
    if last_message_id is not None:
        _validate_id(last_message_id, "last_message_id")

    params: dict = {"limit": limit}
    if last_message_id is not None:
        params["lastMessageId"] = last_message_id
    if message_type is not None:
        params["type"] = message_type
    return api("GET", f"/conversations/{conversation_id}/messages", params=params)


@mcp.tool()
def ghl_send_message(
    message_type: str,
    contact_id: str,
    message: str | None = None,
    html: str | None = None,
    subject: str | None = None,
    attachments: list[str] | None = None,
    email_to: str | None = None,
    email_from: str | None = None,
    email_cc: list[str] | None = None,
    email_bcc: list[str] | None = None,
    email_reply_mode: str | None = None,
    to_number: str | None = None,
    from_number: str | None = None,
    template_id: str | None = None,
    reply_message_id: str | None = None,
    thread_id: str | None = None,
    scheduled_timestamp: float | None = None,
) -> dict:
    """Send a message (SMS / Email / WhatsApp / IG / FB / Custom / Live_Chat)."""
    if message_type not in _VALID_MESSAGE_TYPES:
        raise ValueError(
            f"Invalid message_type '{message_type}'. Must be one of: "
            f"{', '.join(sorted(_VALID_MESSAGE_TYPES))}"
        )
    _validate_id(contact_id, "contact_id")
    if email_reply_mode is not None and email_reply_mode not in {"reply", "reply_all"}:
        raise ValueError(f"Invalid email_reply_mode '{email_reply_mode}'.")
    for name, val in (
        ("attachments", attachments),
        ("email_cc",    email_cc),
        ("email_bcc",   email_bcc),
    ):
        if val is not None:
            if not isinstance(val, list) or not all(isinstance(x, str) and x for x in val):
                raise ValueError(f"{name} must be a list of non-empty strings.")
    if scheduled_timestamp is not None:
        _validate_finite(scheduled_timestamp, "scheduled_timestamp")
    if template_id is not None:
        _validate_id(template_id, "template_id")

    # Bound body / attachment sizes before they hit the wire.
    if message is not None and len(message) > _MAX_MESSAGE_LEN:
        raise ValueError(f"message exceeds max length {_MAX_MESSAGE_LEN} (got {len(message)}).")
    if html is not None and len(html) > _MAX_HTML_LEN:
        raise ValueError(f"html exceeds max length {_MAX_HTML_LEN} (got {len(html)}).")
    if attachments is not None and len(attachments) > _MAX_ATTACHMENTS:
        raise ValueError(
            f"attachments exceeds max count {_MAX_ATTACHMENTS} (got {len(attachments)})."
        )

    # Per-channel required-content contract. A send is side-effecting, so reject
    # a no-op or malformed request locally instead of firing an empty message.
    has_attachments = bool(attachments)
    if message_type == "SMS":
        if not (message and message.strip()):
            raise ValueError("SMS messages require a non-empty 'message'.")
    elif message_type == "Email":
        if not template_id:
            if not ((message and message.strip()) or (html and html.strip())):
                raise ValueError(
                    "Email requires 'html' or 'message' content (or a 'template_id')."
                )
            if not (subject and subject.strip()):
                raise ValueError("Email requires a 'subject' (or a 'template_id').")
    else:  # WhatsApp / IG / FB / Custom / Live_Chat
        if not (
            (message and message.strip())
            or (html and html.strip())
            or has_attachments
            or template_id
        ):
            raise ValueError(
                f"{message_type} messages require 'message', 'html', "
                f"'attachments', or 'template_id'."
            )

    payload: dict = {"type": message_type, "contactId": contact_id}
    if message is not None:           payload["message"]            = message
    if html is not None:              payload["html"]               = html
    if subject is not None:           payload["subject"]            = subject
    if attachments is not None:       payload["attachments"]        = attachments
    if email_to is not None:          payload["emailTo"]            = email_to
    if email_from is not None:        payload["emailFrom"]          = email_from
    if email_cc is not None:          payload["emailCc"]            = email_cc
    if email_bcc is not None:         payload["emailBcc"]           = email_bcc
    if email_reply_mode is not None:  payload["emailReplyMode"]     = email_reply_mode
    if to_number is not None:         payload["toNumber"]           = to_number
    if from_number is not None:       payload["fromNumber"]         = from_number
    if template_id is not None:       payload["templateId"]         = template_id
    if reply_message_id is not None:  payload["replyMessageId"]     = reply_message_id
    if thread_id is not None:         payload["threadId"]           = thread_id
    if scheduled_timestamp is not None: payload["scheduledTimestamp"] = scheduled_timestamp

    return api("POST", "/conversations/messages", data=payload)


# ---------------------------------------------------------------------------
# Email template tools
# ---------------------------------------------------------------------------

@mcp.tool()
def ghl_create_email_template(
    template_type: str,
    name: str | None = None,
    title: str | None = None,
    parent_id: str | None = None,
    builder_version: str | None = None,
    is_plain_text: bool | None = None,
    template_source: str | None = None,
    template_data_url: str | None = None,
    import_provider: str | None = None,
    import_url: str | None = None,
) -> dict:
    """Create an email template (html, builder, blank, folder, or import)."""
    if template_type not in _VALID_TEMPLATE_TYPES:
        raise ValueError(
            f"Invalid template_type '{template_type}'. Must be one of: "
            f"{', '.join(sorted(_VALID_TEMPLATE_TYPES))}"
        )
    if builder_version is not None and builder_version not in _VALID_BUILDER_VERSIONS:
        raise ValueError(f"builder_version must be '1' or '2', got {builder_version!r}.")
    if import_provider is not None and import_provider not in _VALID_IMPORT_PROVIDERS:
        raise ValueError(
            f"Invalid import_provider '{import_provider}'. Must be one of: "
            f"{', '.join(sorted(_VALID_IMPORT_PROVIDERS))}"
        )
    if template_type == "import" and not import_provider:
        raise ValueError("import_provider is required when template_type='import'.")
    if parent_id is not None:
        _validate_id(parent_id, "parent_id")
    if name is not None:
        _require_nonempty_str(name, "name", _MAX_NAME_LEN)

    payload: dict = {"type": template_type, "locationId": LOC}
    if name is not None:              payload["name"]             = name
    if title is not None:             payload["title"]            = title
    if parent_id is not None:         payload["parentId"]         = parent_id
    if builder_version is not None:   payload["builderVersion"]   = builder_version
    if is_plain_text is not None:     payload["isPlainText"]      = is_plain_text
    if template_source is not None:   payload["templateSource"]   = template_source
    if template_data_url is not None: payload["templateDataUrl"]  = template_data_url
    if import_provider is not None:   payload["importProvider"]   = import_provider
    if import_url is not None:        payload["importURL"]        = import_url

    return api("POST", "/emails/builder", data=payload)


@mcp.tool()
def ghl_list_email_templates(
    search: str | None = None,
    name: str | None = None,
    parent_id: str | None = None,
    builder_version: str | None = None,
    archived: bool | None = None,
    templates_only: bool | None = None,
    limit: int = 20,
    offset: int = 0,
    sort_by_date: str | None = None,
    origin_id: str | None = None,
) -> dict:
    """List email templates with optional filters."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 100):
        raise ValueError(f"limit must be an integer in [1, 100], got {limit!r}.")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError(f"offset must be a non-negative integer, got {offset!r}.")
    if builder_version is not None and builder_version not in _VALID_BUILDER_VERSIONS:
        raise ValueError(f"builder_version must be '1' or '2', got {builder_version!r}.")
    if sort_by_date is not None and sort_by_date not in _VALID_SORT:
        raise ValueError(f"sort_by_date must be 'asc' or 'desc', got {sort_by_date!r}.")
    if parent_id is not None:
        _validate_id(parent_id, "parent_id")

    params: dict = {"locationId": LOC, "limit": str(limit), "offset": str(offset)}
    if search is not None:           params["search"]          = search
    if name is not None:             params["name"]            = name
    if parent_id is not None:        params["parentId"]        = parent_id
    if builder_version is not None:  params["builderVersion"]  = builder_version
    if archived is not None:         params["archived"]        = str(archived).lower()
    if templates_only is not None:   params["templatesOnly"]   = str(templates_only).lower()
    if sort_by_date is not None:     params["sortByDate"]      = sort_by_date
    if origin_id is not None:        params["originId"]        = origin_id

    return api("GET", "/emails/builder", params=params)


# ---------------------------------------------------------------------------
# Social media posting tools
# ---------------------------------------------------------------------------

@mcp.tool()
def ghl_get_social_accounts() -> dict:
    """List connected social media accounts and groups for the location."""
    return api("GET", f"/social-media-posting/{LOC}/accounts")


@mcp.tool()
def ghl_get_social_post(post_id: str) -> dict:
    """Fetch a social media post by ID."""
    _validate_id(post_id, "post_id")
    return api("GET", f"/social-media-posting/{LOC}/posts/{post_id}")


@mcp.tool()
def ghl_delete_social_post(post_id: str) -> dict:
    """Delete a social media post by ID."""
    _validate_id(post_id, "post_id")
    return api("DELETE", f"/social-media-posting/{LOC}/posts/{post_id}")


@mcp.tool()
def ghl_list_social_posts(
    from_date: str,
    to_date: str,
    limit: int = 20,
    skip: int = 0,
    include_users: bool = True,
    type: str | None = None,
    post_type: str | None = None,
    accounts: str | None = None,
) -> dict:
    """List social media posts within a date range with optional status/account filters."""
    _require_nonempty_str(from_date, "from_date", _MAX_NAME_LEN)
    _require_nonempty_str(to_date,   "to_date",   _MAX_NAME_LEN)
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 100):
        raise ValueError(f"limit must be an integer in [1, 100], got {limit!r}.")
    if not isinstance(skip, int) or isinstance(skip, bool) or skip < 0:
        raise ValueError(f"skip must be a non-negative integer, got {skip!r}.")
    if type is not None and type not in _VALID_LIST_POST_FILTERS:
        raise ValueError(
            f"Invalid type '{type}'. Must be one of: {', '.join(sorted(_VALID_LIST_POST_FILTERS))}"
        )
    if post_type is not None and post_type not in _VALID_POST_TYPES:
        raise ValueError(
            f"Invalid post_type '{post_type}'. Must be one of: {', '.join(sorted(_VALID_POST_TYPES))}"
        )

    payload: dict = {
        "fromDate":     from_date,
        "toDate":       to_date,
        "limit":        str(limit),
        "skip":         str(skip),
        "includeUsers": str(include_users).lower(),
    }
    if type is not None:        payload["type"]     = type
    if post_type is not None:   payload["postType"] = post_type
    if accounts is not None:    payload["accounts"] = accounts

    return api("POST", f"/social-media-posting/{LOC}/posts/list", data=payload)


@mcp.tool()
def ghl_create_social_post(
    account_ids: list[str],
    status: str,
    post_type: str,
    user_id: str,
    summary: str | None = None,
    media: list[dict] | None = None,
    schedule_date: str | None = None,
    tags: list[str] | None = None,
    category_id: str | None = None,
    follow_up_comment: str | None = None,
    created_by: str | None = None,
) -> dict:
    """Create a social media post across the specified account IDs."""
    if not isinstance(account_ids, list) or not account_ids:
        raise ValueError("account_ids must be a non-empty list of account ID strings.")
    for i, aid in enumerate(account_ids):
        _validate_id(aid, f"account_ids[{i}]")
    if status not in _VALID_POST_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'. Must be one of: {', '.join(sorted(_VALID_POST_STATUSES))}"
        )
    if post_type not in _VALID_POST_TYPES:
        raise ValueError(
            f"Invalid post_type '{post_type}'. Must be one of: {', '.join(sorted(_VALID_POST_TYPES))}"
        )
    _validate_id(user_id, "user_id")
    if tags is not None:
        _validate_tags(tags)
    if category_id is not None:
        _validate_id(category_id, "category_id")
    if media is not None and (not isinstance(media, list) or not all(isinstance(m, dict) for m in media)):
        raise ValueError("media must be a list of objects.")

    payload: dict = {
        "accountIds": account_ids,
        "status":     status,
        "type":       post_type,
        "userId":     user_id,
    }
    if summary is not None:            payload["summary"]          = summary
    if media is not None:              payload["media"]            = media
    if schedule_date is not None:      payload["scheduleDate"]     = schedule_date
    if tags is not None:               payload["tags"]             = tags
    if category_id is not None:        payload["categoryId"]       = category_id
    if follow_up_comment is not None:  payload["followUpComment"]  = follow_up_comment
    if created_by is not None:         payload["createdBy"]        = created_by

    return api("POST", f"/social-media-posting/{LOC}/posts", data=payload)


@mcp.tool()
def ghl_edit_social_post(
    post_id: str,
    post_type: str,
    summary: str | None = None,
    status: str | None = None,
    account_ids: list[str] | None = None,
    media: list[dict] | None = None,
    schedule_date: str | None = None,
    tags: list[str] | None = None,
    category_id: str | None = None,
    follow_up_comment: str | None = None,
    user_id: str | None = None,
) -> dict:
    """Edit an existing social media post."""
    _validate_id(post_id, "post_id")
    if post_type not in _VALID_POST_TYPES:
        raise ValueError(
            f"Invalid post_type '{post_type}'. Must be one of: {', '.join(sorted(_VALID_POST_TYPES))}"
        )
    if status is not None and status not in _VALID_POST_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'. Must be one of: {', '.join(sorted(_VALID_POST_STATUSES))}"
        )
    if account_ids is not None:
        if not isinstance(account_ids, list) or not account_ids:
            raise ValueError("account_ids must be a non-empty list.")
        for i, aid in enumerate(account_ids):
            _validate_id(aid, f"account_ids[{i}]")
    if tags is not None:
        _validate_tags(tags)
    if category_id is not None:
        _validate_id(category_id, "category_id")
    if user_id is not None:
        _validate_id(user_id, "user_id")
    if media is not None and (not isinstance(media, list) or not all(isinstance(m, dict) for m in media)):
        raise ValueError("media must be a list of objects.")

    payload: dict = {"type": post_type}
    if summary is not None:            payload["summary"]          = summary
    if status is not None:             payload["status"]           = status
    if account_ids is not None:        payload["accountIds"]       = account_ids
    if media is not None:              payload["media"]            = media
    if schedule_date is not None:      payload["scheduleDate"]     = schedule_date
    if tags is not None:               payload["tags"]             = tags
    if category_id is not None:        payload["categoryId"]       = category_id
    if follow_up_comment is not None:  payload["followUpComment"]  = follow_up_comment
    if user_id is not None:            payload["userId"]           = user_id

    return api("PUT", f"/social-media-posting/{LOC}/posts/{post_id}", data=payload)


@mcp.tool()
def ghl_get_social_statistics(
    profile_ids: list[str],
    platforms: list[str] | None = None,
) -> dict:
    """Get 7-day social media analytics for the given profile IDs."""
    if not isinstance(profile_ids, list) or not profile_ids:
        raise ValueError("profile_ids must be a non-empty list of profile ID strings.")
    for i, pid in enumerate(profile_ids):
        _validate_id(pid, f"profile_ids[{i}]")
    if platforms is not None:
        if not isinstance(platforms, list) or not platforms:
            raise ValueError("platforms must be a non-empty list or None.")
        invalid = [p for p in platforms if p not in _VALID_SOCIAL_PLATFORMS]
        if invalid:
            raise ValueError(
                f"Invalid platforms {invalid}. Must be from: "
                f"{', '.join(sorted(_VALID_SOCIAL_PLATFORMS))}"
            )

    payload: dict = {"profileIds": profile_ids}
    if platforms is not None:
        payload["platforms"] = platforms
    return api("POST", "/social-media-posting/statistics", data=payload)


# ---------------------------------------------------------------------------
# Calendar / appointment tools  — DISABLED 2026-05-28
# ---------------------------------------------------------------------------
# These 6 tools work and are fully tested (tests/test_calendar.py), but their
# @mcp.tool() registrations are commented out so they are NOT advertised on the
# MCP surface — that removes their per-call schema token cost. Decision: GHL's
# Google Calendar integration is availability/conflict-only (no Google->GHL
# appointment write path), and the location has no GHL calendar objects, so we
# do NOT mirror meetings into GHL. Meetings are tracked via a Note + the
# opportunity stage (+ optional follow-up Task) instead. Re-enable by
# uncommenting the @mcp.tool() lines below if booking ever moves into GHL.

# @mcp.tool()  # DISABLED 2026-05-28: un-advertised on the MCP surface to save
# schema tokens. Calendar tools are unused — GHL's Google sync is availability-
# only (no Google->GHL appointment write path) and the location has no GHL
# calendars, so meetings are tracked via a Note + opportunity stage instead.
# Code/tests are kept intact; re-enable by uncommenting this @mcp.tool() line.
def ghl_list_calendars(
    group_id: str | None = None,
    show_drafted: bool | None = None,
) -> dict:
    """List calendars for the location (id, name, group, slot duration).

    Use this to discover the calendar_id needed by the appointment tools.
    Optionally filter by group_id; set show_drafted to include drafts.
    """
    params: dict = {"locationId": LOC}
    if group_id is not None:
        _validate_id(group_id, "group_id")
        params["groupId"] = group_id
    if show_drafted is not None:
        if not isinstance(show_drafted, bool):
            raise ValueError(f"show_drafted must be a boolean, got {type(show_drafted).__name__}.")
        params["showDrafted"] = str(show_drafted).lower()
    return api("GET", "/calendars/", params=params)


# @mcp.tool()  # DISABLED 2026-05-28: un-advertised on the MCP surface to save
# schema tokens. Calendar tools are unused — GHL's Google sync is availability-
# only (no Google->GHL appointment write path) and the location has no GHL
# calendars, so meetings are tracked via a Note + opportunity stage instead.
# Code/tests are kept intact; re-enable by uncommenting this @mcp.tool() line.
def ghl_list_appointments(
    contact_id: str | None = None,
    calendar_id: str | None = None,
    user_id: str | None = None,
    group_id: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
) -> dict:
    """List appointments, either for a contact or for a calendar/user/group + date range.

    Two modes:
    - Pass `contact_id` alone to list every appointment on that contact — the
      "is the meeting actually on the books?" check.
    - Otherwise pass `start_time` and `end_time` (ISO-8601; converted to epoch
      millis for GHL) together with exactly one of `calendar_id`, `user_id`, or
      `group_id`.

    `contact_id` takes precedence if provided. Returns the `{"events": [...]}`
    envelope in both modes.
    """
    if contact_id is not None:
        _validate_id(contact_id, "contact_id")
        return api("GET", f"/contacts/{contact_id}/appointments")

    scope = [("calendar_id", calendar_id), ("user_id", user_id), ("group_id", group_id)]
    provided = [(n, v) for n, v in scope if v is not None]
    if len(provided) != 1:
        raise ValueError(
            "ghl_list_appointments requires either contact_id, or exactly one of "
            "calendar_id / user_id / group_id together with start_time and end_time."
        )
    if start_time is None or end_time is None:
        raise ValueError(
            "start_time and end_time (ISO-8601) are required when listing by "
            "calendar_id / user_id / group_id."
        )

    name, value = provided[0]
    _validate_id(value, name)
    key = {"calendar_id": "calendarId", "user_id": "userId", "group_id": "groupId"}[name]
    params: dict = {
        "locationId": LOC,
        "startTime": _iso_to_epoch_millis(start_time, "start_time"),
        "endTime": _iso_to_epoch_millis(end_time, "end_time"),
        key: value,
    }
    return api("GET", "/calendars/events", params=params)


# @mcp.tool()  # DISABLED 2026-05-28: un-advertised on the MCP surface to save
# schema tokens. Calendar tools are unused — GHL's Google sync is availability-
# only (no Google->GHL appointment write path) and the location has no GHL
# calendars, so meetings are tracked via a Note + opportunity stage instead.
# Code/tests are kept intact; re-enable by uncommenting this @mcp.tool() line.
def ghl_get_appointment(appointment_id: str) -> dict:
    """Fetch a single appointment (calendar event) by its event/appointment ID."""
    _validate_id(appointment_id, "appointment_id")
    return api("GET", f"/calendars/events/appointments/{appointment_id}")


# @mcp.tool()  # DISABLED 2026-05-28: un-advertised on the MCP surface to save
# schema tokens. Calendar tools are unused — GHL's Google sync is availability-
# only (no Google->GHL appointment write path) and the location has no GHL
# calendars, so meetings are tracked via a Note + opportunity stage instead.
# Code/tests are kept intact; re-enable by uncommenting this @mcp.tool() line.
def ghl_create_appointment(
    calendar_id: str,
    contact_id: str,
    start_time: str,
    end_time: str | None = None,
    title: str | None = None,
    appointment_status: str | None = None,
    assigned_user_id: str | None = None,
    address: str | None = None,
    meeting_location_type: str | None = None,
    description: str | None = None,
    to_notify: bool | None = None,
    ignore_free_slot_validation: bool | None = None,
) -> dict:
    """Book an appointment on a calendar for a contact.

    `start_time`/`end_time` are ISO-8601 timestamps (include a timezone offset for
    an exact time, e.g. 2026-06-10T09:00:00-04:00); `end_time` defaults to the
    calendar's slot duration if omitted. `appointment_status` is one of
    new/confirmed/cancelled/showed/noshow/invalid. `meeting_location_type` is one
    of custom/zoom/gmeet/phone/address/ms_teams/google. Set
    `ignore_free_slot_validation=True` to book outside configured availability.
    """
    _validate_id(calendar_id, "calendar_id")
    _validate_id(contact_id, "contact_id")
    _validate_datetime(start_time, "start_time")
    if end_time is not None:
        _validate_datetime(end_time, "end_time")

    payload: dict = {
        "calendarId": calendar_id,
        "locationId": LOC,
        "contactId": contact_id,
        "startTime": start_time,
    }
    if end_time is not None:
        payload["endTime"] = end_time
    payload.update(_appointment_optional_payload(
        title, appointment_status, assigned_user_id, address,
        meeting_location_type, description, to_notify, ignore_free_slot_validation,
    ))
    return api("POST", "/calendars/events/appointments", data=payload)


# @mcp.tool()  # DISABLED 2026-05-28: un-advertised on the MCP surface to save
# schema tokens. Calendar tools are unused — GHL's Google sync is availability-
# only (no Google->GHL appointment write path) and the location has no GHL
# calendars, so meetings are tracked via a Note + opportunity stage instead.
# Code/tests are kept intact; re-enable by uncommenting this @mcp.tool() line.
def ghl_update_appointment(
    appointment_id: str,
    calendar_id: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    title: str | None = None,
    appointment_status: str | None = None,
    assigned_user_id: str | None = None,
    address: str | None = None,
    meeting_location_type: str | None = None,
    description: str | None = None,
    to_notify: bool | None = None,
    ignore_free_slot_validation: bool | None = None,
) -> dict:
    """Update / reschedule an appointment. Only provided fields change; at least
    one must be given. Times are ISO-8601; statuses and location types are the same
    enums as ghl_create_appointment. To cancel, prefer ghl_cancel_appointment.
    """
    _validate_id(appointment_id, "appointment_id")
    if calendar_id is not None:
        _validate_id(calendar_id, "calendar_id")
    if start_time is not None:
        _validate_datetime(start_time, "start_time")
    if end_time is not None:
        _validate_datetime(end_time, "end_time")

    payload: dict = {}
    if calendar_id is not None:
        payload["calendarId"] = calendar_id
    if start_time is not None:
        payload["startTime"] = start_time
    if end_time is not None:
        payload["endTime"] = end_time
    payload.update(_appointment_optional_payload(
        title, appointment_status, assigned_user_id, address,
        meeting_location_type, description, to_notify, ignore_free_slot_validation,
    ))

    if not payload:
        raise ValueError(
            "ghl_update_appointment requires at least one field to update; "
            "refusing to send an empty PUT."
        )
    return api("PUT", f"/calendars/events/appointments/{appointment_id}", data=payload)


# @mcp.tool()  # DISABLED 2026-05-28: un-advertised on the MCP surface to save
# schema tokens. Calendar tools are unused — GHL's Google sync is availability-
# only (no Google->GHL appointment write path) and the location has no GHL
# calendars, so meetings are tracked via a Note + opportunity stage instead.
# Code/tests are kept intact; re-enable by uncommenting this @mcp.tool() line.
def ghl_cancel_appointment(
    appointment_id: str,
    to_notify: bool | None = None,
) -> dict:
    """Cancel an appointment by setting its status to 'cancelled'.

    This is a soft cancel: the event stays on the contact's timeline for the audit
    trail rather than being deleted. Pass `to_notify=False` to suppress
    cancellation automations.
    """
    _validate_id(appointment_id, "appointment_id")
    payload: dict = {"appointmentStatus": "cancelled"}
    if to_notify is not None:
        if not isinstance(to_notify, bool):
            raise ValueError(f"to_notify must be a boolean, got {type(to_notify).__name__}.")
        payload["toNotify"] = to_notify
    return api("PUT", f"/calendars/events/appointments/{appointment_id}", data=payload)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
