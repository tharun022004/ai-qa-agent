import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.browser.mcp_client import (
    MCPDisconnectedError,
    NoSuchElementAdapterError,
    SchemaValidationAdapterError,
    SeleniumMCPClient,
)


def tool(name: str):
    return SimpleNamespace(name=name, inputSchema=None)


def result(text: str = "", is_error: bool = False):
    return SimpleNamespace(
        isError=is_error,
        content=[SimpleNamespace(text=text, type="text")],
    )


def mock_session():
    session = SimpleNamespace()
    session.initialize = AsyncMock()
    session.list_tools = AsyncMock(return_value=SimpleNamespace(
        tools=[
            tool("start_browser"),
            tool("navigate"),
            tool("interact"),
            tool("send_keys"),
            tool("get_element_text"),
            tool("get_element_attribute"),
            tool("take_screenshot"),
            tool("close_session"),
            tool("execute_script"),
            tool("delete_cookie"),
        ]
    ))
    session.list_resources = AsyncMock(return_value=SimpleNamespace(
        resources=[
            SimpleNamespace(uri="browser-status://current"),
            SimpleNamespace(uri="accessibility://current"),
        ]
    ))
    session.call_tool = AsyncMock()
    session.__aexit__ = AsyncMock()
    return session


@pytest.mark.asyncio
async def test_tool_schema_discovery_and_argument_validation():
    session = mock_session()
    session.call_tool.return_value = result("Browser started")
    client = SeleniumMCPClient(session=session)

    await client.connect()

    assert "start_browser" in client.tool_schemas
    assert "navigate" in client.tool_schemas
    assert client.resource_uris == [
        "browser-status://current",
        "accessibility://current",
    ]

    client.validate_tool_arguments(
        "navigate",
        {"url": "https://staging.example.com/login"},
    )

    with pytest.raises(SchemaValidationAdapterError):
        client.validate_tool_arguments("navigate", {"path": "/login"})


@pytest.mark.asyncio
async def test_unknown_tool_is_rejected():
    session = mock_session()
    client = SeleniumMCPClient(session=session)
    await client.connect()

    with pytest.raises(SchemaValidationAdapterError, match="Unknown MCP tool"):
        await client.call_tool("invented_tool", {})


@pytest.mark.asyncio
async def test_invalid_start_browser_arguments_are_rejected():
    session = mock_session()
    client = SeleniumMCPClient(session=session)
    await client.connect()

    with pytest.raises(SchemaValidationAdapterError):
        client.validate_tool_arguments(
            "start_browser",
            {"browser": "netscape", "unexpected": True},
        )


@pytest.mark.asyncio
async def test_structured_no_such_element_error_mapping():
    session = mock_session()
    session.call_tool.return_value = result(
        "Error performing click: no such element: Unable to locate element",
        is_error=True,
    )
    client = SeleniumMCPClient(session=session)
    await client.connect()

    with pytest.raises(NoSuchElementAdapterError):
        await client.click("id", "missing")


@pytest.mark.asyncio
async def test_start_browser_uses_desktop_window_size():
    session = mock_session()
    session.call_tool.return_value = result("ok")
    client = SeleniumMCPClient(session=session)

    await client.start_session("exec_desktop_viewport", headed=False)

    tool_name, arguments = session.call_tool.call_args_list[0].args
    assert tool_name == "start_browser"
    assert arguments["options"]["arguments"] == [
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--window-size=1440,900",
    ]

    await client.close_session()


@pytest.mark.asyncio
async def test_headed_browser_is_positioned_and_focused():
    session = mock_session()
    session.call_tool.return_value = result("ok")
    client = SeleniumMCPClient(session=session, headed=True)

    await client.start_session("exec_headed_browser")

    start_call = session.call_tool.call_args_list[0]
    assert start_call.args[0] == "start_browser"
    assert start_call.args[1]["options"]["headless"] is False
    assert start_call.args[1]["options"]["arguments"] == [
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--window-size=1440,900",
        "--window-position=40,40",
    ]
    scripts = [
        call.args[1]["script"]
        for call in session.call_tool.call_args_list
        if call.args[0] == "execute_script"
    ]
    assert any("window.focus()" in script for script in scripts)
    assert any("window.moveTo(40,40)" in script for script in scripts)
    assert any("window.resizeTo(1440,900)" in script for script in scripts)

    await client.close_session()


@pytest.mark.asyncio
async def test_headed_setting_is_scoped_to_client_instance():
    headed_session = mock_session()
    headed_session.call_tool.return_value = result("ok")
    headless_session = mock_session()
    headless_session.call_tool.return_value = result("ok")
    headed_client = SeleniumMCPClient(session=headed_session, headed=True)
    headless_client = SeleniumMCPClient(session=headless_session)

    await headed_client.start_session("exec_headed")
    await headless_client.start_session("exec_headless")

    headless_start = headless_session.call_tool.call_args_list[0]
    assert headless_start.args[1]["options"]["headless"] is True
    assert "--window-position=40,40" not in headless_start.args[1]["options"]["arguments"]
    assert not any(
        call.args[0] == "execute_script"
        and "window.focus()" in call.args[1]["script"]
        for call in headless_session.call_tool.call_args_list
    )

    await headed_client.close_session()
    await headless_client.close_session()


@pytest.mark.parametrize(
    "text,error_type",
    [
        ("stale element reference", "StaleElementAdapterError"),
        ("Element click intercepted", "ElementClickInterceptedAdapterError"),
        ("Timeout waiting for element", "TimeoutAdapterError"),
    ],
)
@pytest.mark.asyncio
async def test_structured_selenium_error_mapping(text, error_type):
    session = mock_session()
    session.call_tool.return_value = result(text, is_error=True)
    client = SeleniumMCPClient(session=session)
    await client.connect()

    import src.browser.mcp_client as mcp_module
    expected = getattr(mcp_module, error_type)
    with pytest.raises(expected):
        await client.navigate("https://staging.example.com")


@pytest.mark.asyncio
async def test_disconnect_handling():
    session = mock_session()
    session.call_tool.side_effect = RuntimeError("broken pipe transport disconnected")
    client = SeleniumMCPClient(session=session)
    await client.connect()

    with pytest.raises(MCPDisconnectedError):
        await client.navigate("https://staging.example.com")


@pytest.mark.asyncio
async def test_session_cleanup_on_start_failure():
    session = mock_session()
    session.call_tool.return_value = result("Error starting browser", is_error=True)
    client = SeleniumMCPClient(session=session)

    with pytest.raises(Exception):
        await client.start_session("exec_failure", headed=False)

    assert session.__aexit__.await_count == 1
    assert any(
        call.args[0] == "close_session"
        for call in session.call_tool.call_args_list
    )


@pytest.mark.asyncio
async def test_execute_script_result_is_parsed_as_json():
    session = mock_session()
    session.call_tool.return_value = result('{"snapshot_id":"page_001","elements":[]}')
    client = SeleniumMCPClient(session=session)
    await client.connect()

    parsed = await client.execute_script("return {snapshot_id: 'page_001', elements: []};")

    assert parsed["snapshot_id"] == "page_001"


@pytest.mark.asyncio
async def test_dom_distiller_receives_trusted_navigation_allowlist(monkeypatch):
    client = SeleniumMCPClient()
    scripts = []

    async def execute_script(script, args=None):
        scripts.append(script)
        if script.strip() == "return window.location.href;":
            return "https://staging.example.com/"
        return {"mutation_version": 0, "elements": []}

    monkeypatch.setattr(client, "execute_script", execute_script)

    await client.extract_dom_snapshot()

    assert len(scripts) == 3
    distiller_script = scripts[0]
    assert "window.__AI_QA_ALLOWED_DOMAINS__=" in distiller_script
    assert '"staging.example.com"' in distiller_script
    assert "installNavigationProtection" in distiller_script


@pytest.mark.asyncio
async def test_dom_snapshot_normalizes_accessible_and_visible_text(monkeypatch):
    client = SeleniumMCPClient()

    async def execute_script(script, args=None):
        if script.strip() == "return window.location.href;":
            return "https://demowebshop.tricentis.com/"
        return {
            "mutation_version": 0,
            "elements": [{
                "tag": "select",
                "role": "combobox",
                "accessible_name": "Position\nName: A to Z",
                "visible_label": "Position\nName: A to Z",
                "normalized_text": "Position\nName: A to Z",
                "locator": "//select[@name='products-orderby']",
                "rule_tier": 5,
                "stability_score": "MEDIUM",
                "match_count": 1,
            }],
        }

    monkeypatch.setattr(client, "execute_script", execute_script)

    snapshot_id, payload, _ = await client.extract_dom_snapshot()

    assert payload["elements"][0]["accessible_name"] == "Position Name: A to Z"
    assert payload["elements"][0]["visible_label"] == "Position Name: A to Z"
    assert client.snapshot_manager.get_element_metadata(
        snapshot_id,
        0,
    )["accessible_name"] == "Position Name: A to Z"
    assert client.snapshot_manager.get_element_metadata(
        snapshot_id,
        0,
    )["normalized_text"] == "Position Name: A to Z"
