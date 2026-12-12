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


@pytest.mark.asyncio
async def test_execute_script_result_is_parsed_as_json():
    session = mock_session()
    session.call_tool.return_value = result('{"snapshot_id":"page_001","elements":[]}')
    client = SeleniumMCPClient(session=session)
    await client.connect()

    parsed = await client.execute_script("return {snapshot_id: 'page_001', elements: []};")

    assert parsed["snapshot_id"] == "page_001"
