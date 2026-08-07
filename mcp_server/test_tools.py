"""MCP server tests.

The tool surface is a security boundary. These tests mostly assert what is *not* there.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from mcp_server import client
from mcp_server.tools import server

EXPECTED_TOOLS = {
    "create_app", "create_repository", "deploy_app", "deployment_status",
    "get_logs", "rollback", "delete_app", "list_apps",
}


def tools() -> dict:
    return {t.name: t for t in asyncio.run(server.list_tools())}


def test_exactly_the_intended_tools_are_exposed():
    assert set(tools()) == EXPECTED_TOOLS


@pytest.mark.parametrize(
    "forbidden",
    ["run", "exec", "shell", "bash", "command", "docker", "compose", "sql", "query",
     "read_file", "write_file", "fetch", "http", "request", "ssh", "container"],
)
def test_no_infrastructure_primitive_is_exposed(forbidden):
    """Tools express user intent. A tool that runs things is a shell with extra steps."""
    assert not any(forbidden in name for name in tools())


def test_destructive_tool_is_flagged_and_needs_confirmation():
    delete = tools()["delete_app"]
    assert delete.annotations.destructive_hint is True
    assert "confirm_slug" in delete.input_schema["properties"]
    assert "confirm_slug" in delete.input_schema.get("required", [])


def test_read_only_tools_are_flagged():
    for name in ("deployment_status", "get_logs", "list_apps"):
        assert tools()[name].annotations.read_only_hint is True


def test_no_tool_accepts_a_user_identity():
    """Identity comes from the token. A tool taking a user field would let Claude spoof one."""
    for tool in tools().values():
        properties = set(tool.input_schema.get("properties", {}))
        assert not properties & {"user", "user_id", "subject", "actor", "as_user", "email"}


def test_no_tool_accepts_a_url_or_a_path():
    """An arbitrary URL would make this an SSRF gadget; a path would make it a file reader."""
    for tool in tools().values():
        properties = set(tool.input_schema.get("properties", {}))
        assert not properties & {"url", "endpoint", "path", "file", "host", "image"}


def test_every_tool_is_documented():
    for tool in tools().values():
        assert tool.description and len(tool.description) > 40, tool.name


# --- client behaviour --------------------------------------------------------


def test_missing_token_is_a_clear_message(monkeypatch):
    monkeypatch.delenv("PAAS_API_TOKEN", raising=False)
    with pytest.raises(client.PlatformError, match="cannot identify you"):
        client.call("GET", "/v1/apps")


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer abc123secret",
        "cloned with ghp_AAAAAAAAAAAAAAAAAAAAAAAA",
        "connection failed password=hunter2",
        'set token: "sk-live-9999999"',
    ],
)
def test_secrets_are_redacted_before_reaching_the_model(text):
    assert "[redacted]" in client.redact(text)
    for secret in ("abc123secret", "ghp_AAAAAAAAAAAAAAAAAAAAAAAA", "hunter2", "sk-live-9999999"):
        if secret in text:
            assert secret not in client.redact(text)


def test_api_errors_become_plain_english(monkeypatch):
    def fake_request(method, url, **kwargs):
        return httpx.Response(
            403,
            json={"error": "forbidden", "detail": "requires deployer on this application"},
            request=httpx.Request(method, url),
        )

    monkeypatch.setenv("PAAS_API_TOKEN", "t")
    monkeypatch.setattr(client.httpx, "request", fake_request)
    with pytest.raises(client.PlatformError) as exc:
        client.call("GET", "/v1/apps/x")
    assert "do not have permission" in str(exc.value)


def test_unreachable_platform_does_not_leak_the_token(monkeypatch):
    def boom(method, url, **kwargs):
        raise httpx.ConnectError(f"failed connecting with header Bearer supersecret to {url}")

    monkeypatch.setenv("PAAS_API_TOKEN", "supersecret")
    monkeypatch.setattr(client.httpx, "request", boom)
    with pytest.raises(client.PlatformError) as exc:
        client.call("GET", "/v1/apps")
    assert "supersecret" not in str(exc.value)


def test_token_is_sent_as_a_bearer_header(monkeypatch):
    seen = {}

    def capture(method, url, **kwargs):
        seen.update(kwargs.get("headers") or {})
        return httpx.Response(200, json={}, request=httpx.Request(method, url))

    monkeypatch.setenv("PAAS_API_TOKEN", "tok-abc")
    monkeypatch.setattr(client.httpx, "request", capture)
    client.call("GET", "/v1/apps")
    assert seen["Authorization"] == "Bearer tok-abc"


def test_log_lines_are_redacted_on_the_way_out(monkeypatch):
    from mcp_server import tools as tool_module

    monkeypatch.setattr(
        tool_module.client, "call",
        lambda *a, **k: {"release": "r1", "logs": "started with token=ghp_SECRETSECRETSECRET1"},
    )
    result = tool_module.get_logs(app_id="x")
    assert "ghp_SECRETSECRETSECRET1" not in json.dumps(result)
