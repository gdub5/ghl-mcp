# GHL MCP

A custom [MCP](https://modelcontextprotocol.io) server for the GoHighLevel v2 API that actually persists custom fields — a drop-in replacement for the broken official `ghl-mcp`, plus notes, tasks, opportunities, conversations, email templates, and social posting.

**→ Full documentation, setup, and tool reference: [ghl-mcp-server/README.md](ghl-mcp-server/README.md)**

Quick start:

```bash
cd ghl-mcp-server
pip install -r requirements.txt
export GHL_TOKEN="pit-..."           # GHL Settings → Private Integrations
export GHL_LOCATION_ID="..."         # GHL Settings → Business Profile
python3 ghl_mcp.py
```

Requires Python 3.10+. MIT licensed.
