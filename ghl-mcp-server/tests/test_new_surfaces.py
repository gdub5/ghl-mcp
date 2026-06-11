"""Tests for conversations, email templates, and social media posting tools."""

import sys
import os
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


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------

class TestSearchConversations:
    def test_happy_path_query_only(self, monkeypatch):
        calls = patch_api(monkeypatch, {"conversations": []})
        ghl_mcp.ghl_search_conversations(query="hello")
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/conversations/search"
        assert calls[0]["params"]["query"] == "hello"
        assert calls[0]["params"]["locationId"] == LOC
        assert calls[0]["params"]["limit"] == 20

    def test_all_filters_passed_through(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_search_conversations(
            query="x", contact_id="c1", status="unread",
            assigned_to="u1,u2", limit=50, sort="desc",
            sort_by="last_message_date", start_after_date=12345.6,
        )
        p = calls[0]["params"]
        assert p["contactId"] == "c1"
        assert p["status"] == "unread"
        assert p["assignedTo"] == "u1,u2"
        assert p["sort"] == "desc"
        assert p["sortBy"] == "last_message_date"
        assert p["startAfterDate"] == 12345.6
        assert p["limit"] == 50

    def test_invalid_status_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="Invalid status"):
            ghl_mcp.ghl_search_conversations(status="bogus")

    def test_invalid_limit_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="limit"):
            ghl_mcp.ghl_search_conversations(limit=0)
        with pytest.raises(ValueError, match="limit"):
            ghl_mcp.ghl_search_conversations(limit=101)

    def test_bad_contact_id_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="contact_id"):
            ghl_mcp.ghl_search_conversations(contact_id="../etc/passwd")


class TestGetMessages:
    def test_happy_path(self, monkeypatch):
        calls = patch_api(monkeypatch, {"messages": []})
        ghl_mcp.ghl_get_messages(conversation_id="conv1", limit=10)
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/conversations/conv1/messages"
        assert calls[0]["params"]["limit"] == 10

    def test_optional_filters(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_get_messages(
            conversation_id="conv1", last_message_id="msg9", message_type="TYPE_SMS",
        )
        assert calls[0]["params"]["lastMessageId"] == "msg9"
        assert calls[0]["params"]["type"] == "TYPE_SMS"

    def test_bad_conversation_id_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="conversation_id"):
            ghl_mcp.ghl_get_messages(conversation_id="../x")


class TestSendMessage:
    def test_sms_happy_path(self, monkeypatch):
        calls = patch_api(monkeypatch, {"messageId": "m1"})
        ghl_mcp.ghl_send_message(
            message_type="SMS", contact_id="c1", message="hi", to_number="+15551234"
        )
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/conversations/messages"
        d = calls[0]["data"]
        assert d["type"] == "SMS"
        assert d["contactId"] == "c1"
        assert d["message"] == "hi"
        assert d["toNumber"] == "+15551234"

    def test_email_with_cc_bcc(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_send_message(
            message_type="Email", contact_id="c1",
            subject="S", html="<p>hi</p>",
            email_to="a@b.co", email_cc=["c@d.co"], email_bcc=["e@f.co"],
        )
        d = calls[0]["data"]
        assert d["type"] == "Email"
        assert d["html"] == "<p>hi</p>"
        assert d["subject"] == "S"
        assert d["emailCc"] == ["c@d.co"]
        assert d["emailBcc"] == ["e@f.co"]

    def test_invalid_type_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="message_type"):
            ghl_mcp.ghl_send_message(message_type="Telegram", contact_id="c1")

    def test_invalid_attachment_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="attachments"):
            ghl_mcp.ghl_send_message(
                message_type="SMS", contact_id="c1", attachments=[""]
            )

    def test_invalid_email_reply_mode_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="email_reply_mode"):
            ghl_mcp.ghl_send_message(
                message_type="Email", contact_id="c1", email_reply_mode="forward"
            )


# ---------------------------------------------------------------------------
# Email templates
# ---------------------------------------------------------------------------

class TestCreateEmailTemplate:
    def test_html_template(self, monkeypatch):
        calls = patch_api(monkeypatch, {"id": "t1"})
        ghl_mcp.ghl_create_email_template(template_type="html", name="Welcome")
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/emails/builder"
        d = calls[0]["data"]
        assert d["type"] == "html"
        assert d["name"] == "Welcome"
        assert d["locationId"] == LOC

    def test_import_requires_provider(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="import_provider is required"):
            ghl_mcp.ghl_create_email_template(template_type="import")

    def test_import_with_provider(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_create_email_template(
            template_type="import", import_provider="mailchimp", import_url="https://x"
        )
        d = calls[0]["data"]
        assert d["importProvider"] == "mailchimp"
        assert d["importURL"] == "https://x"

    def test_invalid_template_type(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="template_type"):
            ghl_mcp.ghl_create_email_template(template_type="markdown")

    def test_invalid_builder_version(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="builder_version"):
            ghl_mcp.ghl_create_email_template(template_type="html", builder_version="3")


class TestListEmailTemplates:
    def test_defaults(self, monkeypatch):
        calls = patch_api(monkeypatch, {"templates": []})
        ghl_mcp.ghl_list_email_templates()
        p = calls[0]["params"]
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == "/emails/builder"
        assert p["locationId"] == LOC
        assert p["limit"] == "20"
        assert p["offset"] == "0"

    def test_filters_passed(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_list_email_templates(
            search="welcome", builder_version="2", archived=False,
            templates_only=True, sort_by_date="desc", limit=50, offset=10,
        )
        p = calls[0]["params"]
        assert p["search"] == "welcome"
        assert p["builderVersion"] == "2"
        assert p["archived"] == "false"
        assert p["templatesOnly"] == "true"
        assert p["sortByDate"] == "desc"
        assert p["limit"] == "50"
        assert p["offset"] == "10"

    def test_negative_offset_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="offset"):
            ghl_mcp.ghl_list_email_templates(offset=-1)


# ---------------------------------------------------------------------------
# Social media posting
# ---------------------------------------------------------------------------

class TestSocialAccounts:
    def test_get_accounts(self, monkeypatch):
        calls = patch_api(monkeypatch, {"accounts": []})
        ghl_mcp.ghl_get_social_accounts()
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == f"/social-media-posting/{LOC}/accounts"


class TestGetSocialPost:
    def test_happy_path(self, monkeypatch):
        calls = patch_api(monkeypatch, {"post": {}})
        ghl_mcp.ghl_get_social_post(post_id="p1")
        assert calls[0]["method"] == "GET"
        assert calls[0]["path"] == f"/social-media-posting/{LOC}/posts/p1"

    def test_bad_id_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="post_id"):
            ghl_mcp.ghl_get_social_post(post_id="../x")


class TestListSocialPosts:
    def test_happy_path(self, monkeypatch):
        calls = patch_api(monkeypatch, {"posts": []})
        ghl_mcp.ghl_list_social_posts(
            from_date="2026-01-01", to_date="2026-01-31", limit=10, skip=0,
        )
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == f"/social-media-posting/{LOC}/posts/list"
        d = calls[0]["data"]
        assert d["fromDate"] == "2026-01-01"
        assert d["toDate"] == "2026-01-31"
        assert d["limit"] == "10"
        assert d["skip"] == "0"
        assert d["includeUsers"] == "true"

    def test_filters(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_list_social_posts(
            from_date="2026-01-01", to_date="2026-01-31",
            type="scheduled", post_type="reel", accounts="a1,a2",
            include_users=False,
        )
        d = calls[0]["data"]
        assert d["type"] == "scheduled"
        assert d["postType"] == "reel"
        assert d["accounts"] == "a1,a2"
        assert d["includeUsers"] == "false"

    def test_invalid_type_filter(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="Invalid type"):
            ghl_mcp.ghl_list_social_posts(
                from_date="2026-01-01", to_date="2026-01-31", type="archived"
            )

    def test_required_dates(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="from_date"):
            ghl_mcp.ghl_list_social_posts(from_date="", to_date="2026-01-31")


class TestCreateSocialPost:
    def test_happy_path(self, monkeypatch):
        calls = patch_api(monkeypatch, {"id": "p1"})
        ghl_mcp.ghl_create_social_post(
            account_ids=["a1", "a2"], status="scheduled", post_type="post",
            user_id="u1", summary="Hello world",
            schedule_date="2026-06-01T12:00:00Z", tags=["launch"],
        )
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == f"/social-media-posting/{LOC}/posts"
        d = calls[0]["data"]
        assert d["accountIds"] == ["a1", "a2"]
        assert d["status"] == "scheduled"
        assert d["type"] == "post"
        assert d["userId"] == "u1"
        assert d["summary"] == "Hello world"
        assert d["tags"] == ["launch"]

    def test_empty_account_ids_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="account_ids"):
            ghl_mcp.ghl_create_social_post(
                account_ids=[], status="draft", post_type="post", user_id="u1"
            )

    def test_invalid_status(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="Invalid status"):
            ghl_mcp.ghl_create_social_post(
                account_ids=["a1"], status="archived", post_type="post", user_id="u1"
            )

    def test_invalid_post_type(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="post_type"):
            ghl_mcp.ghl_create_social_post(
                account_ids=["a1"], status="draft", post_type="album", user_id="u1"
            )

    def test_bad_account_id(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match=r"account_ids\[0\]"):
            ghl_mcp.ghl_create_social_post(
                account_ids=["../x"], status="draft", post_type="post", user_id="u1"
            )


class TestEditSocialPost:
    def test_happy_path(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_edit_social_post(
            post_id="p1", post_type="post", summary="updated", status="draft",
        )
        assert calls[0]["method"] == "PUT"
        assert calls[0]["path"] == f"/social-media-posting/{LOC}/posts/p1"
        d = calls[0]["data"]
        assert d["type"] == "post"
        assert d["summary"] == "updated"
        assert d["status"] == "draft"

    def test_bad_post_id(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="post_id"):
            ghl_mcp.ghl_edit_social_post(post_id="../x", post_type="post")


class TestSocialStatistics:
    def test_happy_path(self, monkeypatch):
        calls = patch_api(monkeypatch, {"stats": {}})
        ghl_mcp.ghl_get_social_statistics(profile_ids=["pr1", "pr2"])
        assert calls[0]["method"] == "POST"
        assert calls[0]["path"] == "/social-media-posting/statistics"
        assert calls[0]["data"]["profileIds"] == ["pr1", "pr2"]
        assert "platforms" not in calls[0]["data"]

    def test_with_platforms(self, monkeypatch):
        calls = patch_api(monkeypatch, {})
        ghl_mcp.ghl_get_social_statistics(
            profile_ids=["pr1"], platforms=["facebook", "linkedin"]
        )
        assert calls[0]["data"]["platforms"] == ["facebook", "linkedin"]

    def test_empty_profile_ids_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="profile_ids"):
            ghl_mcp.ghl_get_social_statistics(profile_ids=[])

    def test_invalid_platform_rejected(self, monkeypatch):
        patch_api(monkeypatch, {})
        with pytest.raises(ValueError, match="Invalid platforms"):
            ghl_mcp.ghl_get_social_statistics(
                profile_ids=["pr1"], platforms=["myspace"]
            )
