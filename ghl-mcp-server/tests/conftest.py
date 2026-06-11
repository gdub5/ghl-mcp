"""Shared pytest fixtures and test bootstrap.

Sets the GHL_* environment variables before any test module imports
ghl_client / ghl_mcp / field_ids, since LOC and the field IDs are read
from the environment at import time.
"""

import os
import sys

os.environ.setdefault("GHL_TOKEN", "test-token-not-real")
os.environ.setdefault("GHL_LOCATION_ID", "test-location-id")

# Field IDs for the named custom-field parameters (any distinct non-empty
# strings work — payload tests assert against the imported constants).
for _name in (
    "PERSON_ID", "JOB_TITLE", "LINKEDIN_URL", "BD_PRIORITY",
    "RELATIONSHIP_FLAG", "RELATIONSHIP_ORIGIN", "RELATIONSHIP_STARTED",
    "SOURCE_COMMUNITY",
):
    os.environ.setdefault(f"GHL_FIELD_{_name}", f"test-field-{_name.lower()}")

# Make src files importable from tests/
_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)

import pytest


@pytest.fixture
def ok_response():
    """Factory for a mock requests.Response that returns 200 with a given body."""
    import unittest.mock as mock

    def _make(status_code: int = 200, json_body: dict | None = None, text: str = ""):
        resp = mock.MagicMock()
        resp.status_code = status_code
        resp.json.return_value = json_body or {}
        resp.text = text or str(json_body or {})
        resp.headers = {}
        return resp

    return _make
