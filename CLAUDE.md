# GHL MCP Server — CLAUDE.md

## Project Purpose

Custom FastMCP server that replaces the broken official GoHighLevel MCP. The official server silently drops `customFields` on contact write operations (returns 200/201 but fields come back empty). This server fixes that and adds notes CRUD.

## Critical API Contract

**GHL v2 uses `field_value` on write, `value` on read.** This naming mismatch is the root cause of the original bug. Every outbound payload must use `field_value`:

```json
"customFields": [
  { "id": "<customFieldId>", "field_value": "jane-doe" }
]
```

Value type rules:
- `TEXT`, `LARGE_TEXT`, `NUMERICAL`, `PHONE`, `EMAIL`, `DATE` → plain string
- `SINGLE_OPTIONS`, `RADIO` → option label string
- `CHECKBOX`, `MULTIPLE_OPTIONS` → array of strings, e.g. `["Yes"]`

**Never silently swallow API errors.** Raise `RuntimeError` with status code + body. Silent returns are what broke the original MCP.

## API Spec Reference (source of truth)

The authoritative, actively-updated GHL API v2 specs are the official OpenAPI
files at **https://github.com/gohighlevel/highlevel-api-docs** — one JSON spec
per category under `apps/` (e.g. `apps/contacts.json`, `apps/opportunities.json`,
`apps/custom-fields.json`). Use this when adding or fixing a tool; prefer it over
the rendered docs site (marketplace.gohighlevel.com/docs), which is a client-side
SPA that WebFetch can only read partially.

List every endpoint for a category (method, path, summary):

```bash
curl -s https://raw.githubusercontent.com/GoHighLevel/highlevel-api-docs/main/apps/<category>.json \
  | jq -r '.paths | to_entries[] | .key as $p | .value | to_entries[]
           | "\(.key|ascii_upcase)\t\($p)\t\(.value.summary)"'
```

Dump a request DTO's fields (resolve the `$ref` under `components.schemas`):

```bash
curl -s https://raw.githubusercontent.com/GoHighLevel/highlevel-api-docs/main/apps/<category>.json \
  | jq -r '.components.schemas["<DtoName>"]
           | "required: \(.required // [])",
             (.properties // {} | to_entries[] | "  \(.key): \(.value.type // .value["$ref"])")'
```

## Project Layout

```
ghl-mcp-server/
├── ghl_mcp.py          # FastMCP server — all tool definitions
├── ghl_client.py       # Thin GHL REST client (auth, retry, rate-limit)
├── field_ids.py        # Per-location custom field IDs (env-configurable, ships empty)
├── requirements.txt    # fastmcp, requests
├── README.md           # Setup + Claude Code registration instructions
└── tests/
    ├── test_ghl_client.py
    ├── test_ghl_mcp.py
    └── conftest.py
```

## Auth / Config

All tenant-specific configuration comes from environment variables — nothing
is hardcoded:

- `GHL_TOKEN` (required) — Private Integration token, read at call time
- `GHL_LOCATION_ID` (required) — location / sub-account ID, checked before any request
- `GHL_FIELD_*` (optional) — custom field IDs backing the named contact-tool
  parameters; see `field_ids.py`. Unset fields raise a clear error if used.

```python
BASE = "https://services.leadconnectorhq.com"
HEADERS = {
    "Authorization": f"Bearer {token}",
    "Version": "2021-07-28",
    "Content-Type": "application/json",
}
```

## GHL Client Rules

- `api(method, path, data=None, params=None) -> dict`
- Retry on 429 with `Retry-After` header backoff, up to 3 attempts
- 15s timeout on all requests
- Raise `RuntimeError(f"GHL API error {status} on {path}: {body[:300]}")` on non-2xx

## Tools Implemented

35 active tools. New surfaces (custom-field discovery, note edit/delete, interaction
logging, opportunity create/upsert, task CRUD, workflow enrollment, social delete)
are mapped from the official OpenAPI specs at
github.com/gohighlevel/highlevel-api-docs.

The 6 calendars/appointments tools are implemented and tested but **disabled** —
their `@mcp.tool()` registrations are commented out so they don't cost schema
tokens (see the disabled note in that section below). Counting them, there are 41
tools in the file; 35 are exposed.

### Custom field discovery
| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_get_custom_fields` | `GET /custom-fields/object-key/{objectKey}` | Discover field IDs instead of hardcoding; object_key defaults to `contact` |

### Contacts / notes / tags
| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_upsert_contact` | `POST /contacts/upsert` | Creates or updates by email; named custom-field params + generic `custom_fields={id: value}` |
| `ghl_update_contact` | `PUT /contacts/{contactId}` | Updates by GHL ID; same custom-field support |
| `ghl_get_contact` | `GET /contacts/{contactId}` | Returns full contact |
| `ghl_search_contacts` | `GET /contacts/` or `POST /contacts/search` | Text or tag search |
| `ghl_create_note` | `POST /contacts/{contactId}/notes` | Missing from official MCP |
| `ghl_list_notes` | `GET /contacts/{contactId}/notes` | Missing from official MCP |
| `ghl_update_note` | `PUT /contacts/{contactId}/notes/{id}` | Edit note body |
| `ghl_delete_note` | `DELETE /contacts/{contactId}/notes/{id}` | |
| `ghl_add_tags` | `POST /contacts/{contactId}/tags` | |
| `ghl_remove_tags` | `DELETE /contacts/{contactId}/tags` | |

### Interaction logging
| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_log_interaction` | `POST /contacts/{contactId}/notes` | Logs meeting/call/email/LinkedIn touch as a structured note (type + date + summary + external link, e.g. Granola). Note-backed because the conversations message API requires a `conversationProviderId` not available to a Private Integration token. |

### Tasks (follow-ups)
| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_create_task` | `POST /contacts/{contactId}/tasks` | title + due_date required; completed defaults False |
| `ghl_list_tasks` | `GET /contacts/{contactId}/tasks` | |
| `ghl_update_task` | `PUT /contacts/{contactId}/tasks/{taskId}` | Set completed=True to close |

### Workflow enrollment
| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_add_to_workflow` | `POST /contacts/{contactId}/workflow/{workflowId}` | Optional eventStartTime |
| `ghl_remove_from_workflow` | `DELETE /contacts/{contactId}/workflow/{workflowId}` | |

### Opportunities
| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_get_pipelines` | `GET /opportunities/pipelines` | Discover pipeline + stage IDs |
| `ghl_search_opportunities` | `GET /opportunities/search` | List/filter; uses `location_id` (snake_case) |
| `ghl_get_opportunity` | `GET /opportunities/{opportunityId}` | Fetch one |
| `ghl_create_opportunity` | `POST /opportunities/` | Create deal; pipeline_id/name/contact_id required |
| `ghl_upsert_opportunity` | `POST /opportunities/upsert` | Create-or-update by contact+pipeline. Spec DTO is inconsistent (follower fields required, contactId undocumented) — sent with no-op follower defaults; verify matching against live API |
| `ghl_update_opportunity` | `PUT /opportunities/{opportunityId}` | Stage/status/value. Sends `pipelineStageId` (v2); the bare v1 `stageId` is rejected with a 422 ("property stageId should not exist") |

### Conversations
| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_search_conversations` | `GET /conversations/search` | Filter by contact, status, assignee, date |
| `ghl_get_messages` | `GET /conversations/{id}/messages` | Optional type filter |
| `ghl_send_message` | `POST /conversations/messages` | SMS/Email/WhatsApp/IG/FB/Custom/Live_Chat |

### Email templates
| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_create_email_template` | `POST /emails/builder` | html / builder / blank / folder / import |
| `ghl_list_email_templates` | `GET /emails/builder` | Filters: search, parent, archived, sort |

### Social media posting
| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_get_social_accounts` | `GET /social-media-posting/{loc}/accounts` | Connected accounts |
| `ghl_get_social_post` | `GET /social-media-posting/{loc}/posts/{id}` | |
| `ghl_list_social_posts` | `POST /social-media-posting/{loc}/posts/list` | Date-range, status, account filters |
| `ghl_create_social_post` | `POST /social-media-posting/{loc}/posts` | Multi-platform post / story / reel |
| `ghl_edit_social_post` | `PUT /social-media-posting/{loc}/posts/{id}` | |
| `ghl_delete_social_post` | `DELETE /social-media-posting/{loc}/posts/{id}` | |
| `ghl_get_social_statistics` | `POST /social-media-posting/statistics` | 7-day analytics by profile |

### Calendars / appointments — DISABLED (registrations commented out 2026-05-28)

These work and are covered by `tests/test_calendar.py`, but the `@mcp.tool()`
decorators are commented out in `ghl_mcp.py` so they're not advertised on the MCP
surface (saves schema tokens for users who don't book through GHL calendars).
Re-enable by uncommenting the `@mcp.tool()` lines (and restoring the 6 names in
`tests/test_mcp_integration.py`'s `ALL_TOOLS`) if you use GHL calendar booking.

| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_list_calendars` | `GET /calendars/` | Discover calendar_id; optional group_id / show_drafted |
| `ghl_list_appointments` | `GET /contacts/{id}/appointments` **or** `GET /calendars/events` | Pass `contact_id` for the "is the meeting on the books?" check; otherwise `start_time`+`end_time` (ISO, converted to epoch-millis) plus exactly one of calendar_id/user_id/group_id |
| `ghl_get_appointment` | `GET /calendars/events/appointments/{eventId}` | Detail for one booking |
| `ghl_create_appointment` | `POST /calendars/events/appointments` | calendar_id/contact_id/start_time required; ISO times; `ignore_free_slot_validation` to book outside availability |
| `ghl_update_appointment` | `PUT /calendars/events/appointments/{eventId}` | Reschedule / edit; at least one field |
| `ghl_cancel_appointment` | `PUT /calendars/events/appointments/{eventId}` | Soft cancel (`appointmentStatus=cancelled`) — keeps the event on the timeline rather than deleting |

**Calendar time formats differ by endpoint:** the appointment create/update DTOs
take ISO-8601 timestamps (e.g. `2026-06-10T09:00:00-04:00`), but `GET
/calendars/events` takes `startTime`/`endTime` as epoch **milliseconds**. The
wrapper accepts ISO everywhere and converts to millis for the events query.

## Running the Server

```bash
cd ghl-mcp-server
pip install -r requirements.txt
python3 ghl_mcp.py
```

## Running Tests

```bash
cd ghl-mcp-server
pip install pytest pytest-mock
pytest tests/ -v
```

Tests use `unittest.mock` / `pytest-mock` to mock `requests.Session` — no live API calls in the test suite.

## Claude Code Registration

Add to `~/.claude/settings.json`:

```json
{
  "mcpServers": {
    "ghl": {
      "command": "python3",
      "args": ["/absolute/path/to/ghl-mcp-server/ghl_mcp.py"],
      "env": {
        "GHL_TOKEN": "REPLACE_WITH_YOUR_GHL_PRIVATE_INTEGRATION_TOKEN",
        "GHL_LOCATION_ID": "REPLACE_WITH_YOUR_LOCATION_ID"
      }
    }
  }
}
```

## Acceptance Criteria

1. `ghl_upsert_contact` with `person_id` + `job_title` → subsequent `ghl_get_contact` returns those values in `customFields` (not empty)
2. `ghl_create_note` → note appears in GHL contact timeline
3. Any non-2xx API response raises with status code and body visible in error message
4. Server starts with `python3 ghl_mcp.py` and registers in Claude Code without errors

## Out of Scope (future)

- Appointment notes CRUD (`/calendars/appointments/{id}/notes`)
- Calendar block-slots / free-slots / availability schedules
- Hard delete of calendar events (`DELETE /calendars/events/{eventId}`) — only
  soft cancel is exposed, to preserve the timeline/audit trail
- `additionalEmails` / `additionalPhones` bug investigation
