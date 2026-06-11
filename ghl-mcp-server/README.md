# GHL MCP Server

A FastMCP server that wraps the GoHighLevel (GHL) v2 REST API as a drop-in replacement for the broken official `ghl-mcp`. Works with any GHL location (sub-account) — all tenant-specific configuration is supplied via environment variables.

## Why this exists

The official `ghl-mcp` silently drops `customFields` on every contact write — it returns 200/201, but the fields come back empty. Root cause: GHL v2 requires `field_value` on write but returns `value` on read, and the official server uses the wrong key.

This server:
- Writes custom fields correctly using `field_value`
- Adds notes CRUD, tasks, workflow enrollment, opportunities, conversations, email templates, and social posting (most missing from the official MCP)
- Raises loud, sanitized errors instead of failing silently
- Validates all LLM-supplied inputs at the wrapper boundary

## Requirements

- Python 3.10 or later
- A GoHighLevel account with a location (sub-account) and a Private Integration token

## Getting your GHL credentials

1. **Private Integration token** (`GHL_TOKEN`): in GHL, go to **Settings → Private Integrations → Create new integration**. Grant the scopes for the tools you'll use — at minimum Contacts (write/read), and optionally Opportunities, Conversations/Messages, Workflows, Calendars, Email Builder, Social Planner, and Custom Fields depending on which tools you need. The token looks like `pit-xxxxxxxx-xxxx-…`. Treat it like a password.
2. **Location ID** (`GHL_LOCATION_ID`): the ID of your location (sub-account). Find it in GHL under **Settings → Business Profile**, or in the URL when you're inside the location (`/location/{id}/...`).

## Install

```bash
cd ghl-mcp-server
pip install -r requirements.txt
```

## Run

```bash
export GHL_TOKEN="pit-..."
export GHL_LOCATION_ID="your-location-id"
python3 ghl_mcp.py
```

The server uses stdio transport — invoke it from an MCP client (Claude Code, Claude Desktop, etc.) by registering it (see below) rather than running it interactively.

## Claude Code / Claude Desktop registration

Add to `~/.claude/settings.json` (Claude Code) or `claude_desktop_config.json` (Claude Desktop):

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

After restarting the client, the tools appear as `ghl_upsert_contact`, `ghl_create_note`, etc.

## Custom fields: two ways to write them

**Generic (works immediately, any location):** pass `custom_fields={"<fieldId>": <value>}` to `ghl_upsert_contact` / `ghl_update_contact`. Discover your field IDs with the `ghl_get_custom_fields` tool. Values are strings, or lists of option labels for `CHECKBOX` / `MULTIPLE_OPTIONS` fields (e.g. `["Yes"]`).

**Named convenience parameters (optional setup):** the contact tools also expose named parameters (`person_id`, `job_title`, `linkedin_url`, `bd_priority`, …) that map to custom field IDs configured in [field_ids.py](field_ids.py). These ship **empty** — to use them, run `ghl_get_custom_fields` once against your location and supply each ID via the matching `GHL_FIELD_*` environment variable (add them to the `env` block above) or by editing `field_ids.py`. Passing a named parameter whose ID isn't configured raises a clear error rather than writing to the wrong field.

## Tools (35)

### Custom field discovery

| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_get_custom_fields` | `GET /custom-fields/object-key/{objectKey}` | Discover field IDs instead of hardcoding; `object_key` defaults to `contact` |

### Contacts / notes / tags

| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_upsert_contact` | `POST /contacts/upsert` | Create-or-update by email; named custom-field params + generic `custom_fields` |
| `ghl_update_contact` | `PUT /contacts/{contactId}` | Update by GHL ID; same custom-field support |
| `ghl_get_contact` | `GET /contacts/{contactId}` | Full contact incl. custom fields |
| `ghl_search_contacts` | `GET /contacts/` or `POST /contacts/search` | Text or tag search |
| `ghl_create_note` | `POST /contacts/{contactId}/notes` | Missing from official MCP |
| `ghl_list_notes` | `GET /contacts/{contactId}/notes` | |
| `ghl_update_note` | `PUT /contacts/{contactId}/notes/{id}` | |
| `ghl_delete_note` | `DELETE /contacts/{contactId}/notes/{id}` | |
| `ghl_add_tags` | `POST /contacts/{contactId}/tags` | |
| `ghl_remove_tags` | `DELETE /contacts/{contactId}/tags` | |

### Interaction logging

| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_log_interaction` | `POST /contacts/{contactId}/notes` | Logs a meeting/call/email touch as a structured note (type + date + summary + link). Note-backed because the conversations message API requires a `conversationProviderId` unavailable to Private Integration tokens |

### Tasks

| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_create_task` | `POST /contacts/{contactId}/tasks` | `title` + `due_date` required |
| `ghl_list_tasks` | `GET /contacts/{contactId}/tasks` | |
| `ghl_update_task` | `PUT /contacts/{contactId}/tasks/{taskId}` | Set `completed=True` to close |

### Workflow enrollment

| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_add_to_workflow` | `POST /contacts/{contactId}/workflow/{workflowId}` | Optional `eventStartTime` |
| `ghl_remove_from_workflow` | `DELETE /contacts/{contactId}/workflow/{workflowId}` | |

### Opportunities

| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_get_pipelines` | `GET /opportunities/pipelines` | Discover pipeline + stage IDs |
| `ghl_search_opportunities` | `GET /opportunities/search` | List/filter |
| `ghl_get_opportunity` | `GET /opportunities/{opportunityId}` | |
| `ghl_create_opportunity` | `POST /opportunities/` | `pipeline_id`/`name`/`contact_id` required |
| `ghl_upsert_opportunity` | `POST /opportunities/upsert` | Create-or-update by contact + pipeline |
| `ghl_update_opportunity` | `PUT /opportunities/{opportunityId}` | Stage/status/value; sends v2 `pipelineStageId` (v1 `stageId` is rejected with a 422) |

### Conversations

| Tool | Endpoint | Notes |
|------|----------|-------|
| `ghl_search_conversations` | `GET /conversations/search` | Filter by contact, status, assignee, date |
| `ghl_get_messages` | `GET /conversations/{id}/messages` | Optional type filter |
| `ghl_send_message` | `POST /conversations/messages` | SMS / Email / WhatsApp / IG / FB / Custom / Live_Chat |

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

### Calendars / appointments (implemented but disabled)

Six calendar/appointment tools (`ghl_list_calendars`, `ghl_list_appointments`, `ghl_get_appointment`, `ghl_create_appointment`, `ghl_update_appointment`, `ghl_cancel_appointment`) are implemented and tested, but their `@mcp.tool()` registrations are commented out to keep the advertised tool schema small. If you book through GHL calendars, re-enable them by uncommenting the `@mcp.tool()` lines in `ghl_mcp.py` (and restoring the 6 names in `tests/test_mcp_integration.py`'s `ALL_TOOLS`).

## Configuration reference

| Variable | Required | Purpose |
|----------|----------|---------|
| `GHL_TOKEN` | yes | Private Integration token (`pit-…`) |
| `GHL_LOCATION_ID` | yes | Location (sub-account) ID; checked before any request |
| `GHL_FIELD_PERSON_ID` … `GHL_FIELD_SOURCE_COMMUNITY` | no | Custom field IDs backing the named contact parameters (see `field_ids.py`) |

## Behavior contracts

- **Custom fields:** outbound payloads use `field_value`; never `value`.
- **Validation:** every ID is regex-checked (`[A-Za-z0-9_-]{1,64}`); enums and dates are checked; `monetary_value` rejects NaN/Inf; tag lists reject non-string elements.
- **Empty values:** `tags=[]` on `ghl_upsert_contact`/`ghl_update_contact` clears all tags — empty lists are preserved, not silently dropped. `ghl_add_tags`/`ghl_remove_tags` require ≥1 tag.
- **Retries:** idempotent methods (GET/HEAD/OPTIONS/PUT/DELETE) retry on transient failures (408/425/429/5xx + transport errors) up to 3 attempts with capped, jittered backoff; 429 honors `Retry-After`. POST never auto-retries, to avoid duplicate writes.
- **Errors:** all non-2xx responses, transport failures, and malformed JSON raise `GHLAPIError` with method/path/status/attempts. Error bodies are scrubbed of bearer tokens, `pit-…` tokens, and email addresses before surfacing to the MCP caller.
- **Response shape:** list-returning tools verify the documented `{ "<key>": [...] }` shape and raise on edge-proxy garbage.

## Tests

```bash
cd ghl-mcp-server
pip install pytest
python3 -m pytest tests/ -v
```

343 tests; all HTTP calls are mocked — no live GHL traffic, no credentials needed.

## Known limitations

- No pagination on `ghl_list_notes` / `ghl_search_contacts` — returns one page.
- No async transport — synchronous `requests` + `time.sleep` will block FastMCP under concurrent calls.
- `ghl_upsert_opportunity` follows the official spec DTO, which is internally inconsistent (follower fields required, `contactId` undocumented); verify matching behavior against your live account.

## File layout

```
ghl-mcp-server/
├── ghl_mcp.py          # FastMCP server — all tool definitions
├── ghl_client.py       # REST client with retry, redaction, structured errors
├── field_ids.py        # Optional named-parameter field ID mappings (env-configurable)
├── requirements.txt
└── tests/              # 343 unit tests, fully mocked
```

## License

MIT — see [LICENSE](../LICENSE).
