"""Custom field ID mappings for the named contact-tool parameters.

Custom field IDs are unique to each GHL location (sub-account), so this file
ships empty. To use the named convenience parameters on ghl_upsert_contact /
ghl_update_contact (person_id, job_title, linkedin_url, ...):

1. Create the matching custom fields in your GHL location (Settings >
   Custom Fields), if they don't already exist.
2. Discover their IDs with the ghl_get_custom_fields tool
   (GET /custom-fields/object-key/contact).
3. Provide each ID either as the environment variable named below (set it in
   the "env" block of your MCP server registration) or by editing the
   fallback value here.

Any field left blank is simply disabled: passing its named parameter raises an
error explaining how to configure it. Alternatively, skip this file entirely
and pass custom_fields={"<fieldId>": <value>} on the contact tools — that
works with any field in any location, no configuration needed.
"""

import os

FIELD_PERSON_ID            = os.environ.get("GHL_FIELD_PERSON_ID", "")             # TEXT — stable external join key
FIELD_JOB_TITLE            = os.environ.get("GHL_FIELD_JOB_TITLE", "")             # TEXT
FIELD_LINKEDIN_URL         = os.environ.get("GHL_FIELD_LINKEDIN_URL", "")          # TEXT
FIELD_BD_PRIORITY          = os.environ.get("GHL_FIELD_BD_PRIORITY", "")           # SINGLE_OPTIONS: P1/P2/P3/WARM/REVIEW/REFERRAL/SKIP/DROPPED
FIELD_RELATIONSHIP_FLAG    = os.environ.get("GHL_FIELD_RELATIONSHIP_FLAG", "")     # SINGLE_OPTIONS (e.g. prospect/partner/network)
FIELD_RELATIONSHIP_ORIGIN  = os.environ.get("GHL_FIELD_RELATIONSHIP_ORIGIN", "")   # TEXT
FIELD_RELATIONSHIP_STARTED = os.environ.get("GHL_FIELD_RELATIONSHIP_STARTED", "")  # TEXT (YYYY-MM-DD)
FIELD_SOURCE_COMMUNITY     = os.environ.get("GHL_FIELD_SOURCE_COMMUNITY", "")      # TEXT
