"""Real local MCP transport and signed SDK request checks. No live API calls."""

import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock

import anyio
import requests
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from hy3d_intl.core import Config, GlobalClient, build_request, make_sdk_client


def test_real_sdk_signed_wire_request_has_model_and_global_endpoint(monkeypatch):
    monkeypatch.setenv("TENCENTCLOUD_SECRET_ID", "unit-test-id")
    monkeypatch.setenv("TENCENTCLOUD_SECRET_KEY", "unit-test-key")
    sdk = make_sdk_client(Config())
    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps({"Response": {"JobId": "j1", "RequestId": "r1"}}).encode()
    sdk.request.send_request = Mock(return_value=response)
    result = GlobalClient(Config(), sdk_client=sdk).submit(
        build_request(model="3.1", prompt="chair")
    )
    request = sdk.request.send_request.call_args.args[0]
    assert request.host == "hunyuan.intl.tencentcloudapi.com"
    assert request.header["X-TC-Action"] == "SubmitHunyuanTo3DProJob"
    assert request.header["X-TC-Version"] == "2023-09-01"
    assert request.header["X-TC-Region"] == "ap-singapore"
    assert request.header["Authorization"].startswith("TC3-HMAC-SHA256")
    assert json.loads(request.data)["Model"] == "3.1"
    assert sdk.request.send_request.call_count == 1
    assert result["request_evidence"]["provider_reported_model"] is None


def test_real_stdio_mcp_discovery_and_preview_without_credentials():
    root = Path(__file__).resolve().parents[1]
    env = {
        key: value
        for key, value in os.environ.items()
        if key
        not in {
            "TENCENTCLOUD_SECRET_ID",
            "TENCENTCLOUD_SECRET_KEY",
            "TENCENTCLOUD_TOKEN",
            "TENCENTCLOUD_REGION",
        }
    }
    env["PYTHONPATH"] = str(root / "src")
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "hy3d_intl.server"], cwd=root, env=env
    )

    async def session_test():
        with anyio.fail_after(20):
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    assert len(tools.tools) == 7
                    catalog = await session.call_tool("hy3d_list_models", {})
                    assert catalog.isError is False
                    assert len(catalog.structuredContent["models"]) == 12
                    assert catalog.structuredContent["live_api_called"] is False
                    check = await session.call_tool("hy3d_check_config", {})
                    assert check.isError is False
                    assert check.structuredContent["credentials_present"] is False
                    preview = await session.call_tool(
                        "hy3d_preview_generation", {"model": "3.1", "prompt": "chair"}
                    )
                    assert preview.isError is False
                    assert preview.structuredContent["request"]["Model"] == "3.1"
                    invalid = await session.call_tool(
                        "hy3d_preview_generation",
                        {"model": "3.1", "prompt": "chair", "generate_type": "LowPoly"},
                    )
                    assert invalid.isError is True
                    assert "3.1" in invalid.content[0].text
                    missing = await session.call_tool(
                        "hy3d_preview_generation", {"prompt": "chair"}
                    )
                    assert missing.isError is True

    anyio.run(session_test)


def test_sdk_debug_logging_does_not_expose_request_credentials(monkeypatch, caplog):
    import logging

    monkeypatch.setenv("TENCENTCLOUD_SECRET_ID", "sensitive-id-marker")
    monkeypatch.setenv("TENCENTCLOUD_SECRET_KEY", "sensitive-key-marker")
    monkeypatch.setenv("TENCENTCLOUD_TOKEN", "sensitive-token-marker")
    caplog.set_level(logging.DEBUG)
    logging.getLogger("tencentcloud_sdk_common").setLevel(logging.DEBUG)
    sdk = make_sdk_client(Config())
    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps({"Response": {"JobId": "j1", "RequestId": "r1"}}).encode()
    response.raw = Mock(version=11)
    response.reason = "OK"
    sdk.request.conn.request = Mock(return_value=response)
    GlobalClient(Config(), sdk_client=sdk).submit(
        build_request(model="3.1", prompt="sensitive-prompt-marker")
    )
    assert "sensitive-" not in caplog.text
