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


@pytest.mark.asyncio
async def test_mcp_client_context_traversal_restores_default_content_and_reads_a11y(
    monkeypatch,
):
    from src.models.ir import ContextHop

    session = mock_session()
    # Add frame tool to mock session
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
            tool("frame"),
        ]
    ))
    session.read_resource = AsyncMock(return_value=SimpleNamespace(
        contents=[SimpleNamespace(text='{"nodes":[{"role":"combobox","name":"Status","expanded":true}]}')]
    ))
    client = SeleniumMCPClient(session=session)
    await client.connect()

    a11y, source = await client.read_accessibility_tree()
    assert source == "mcp_resource"
    assert a11y["nodes"][0]["role"] == "combobox"

    calls = []

    async def fake_call_tool(tool_name, arguments=None):
        calls.append((tool_name, dict(arguments or {})))
        if tool_name == "frame" and arguments.get("action") == "default":
            raise RuntimeError("cleanup failure must not mask primary error")
        if tool_name == "execute_script":
            raise RuntimeError("primary click error inside shadow root")
        return "ok"

    monkeypatch.setattr(client, "call_tool", fake_call_tool)
    chain = [
        ContextHop(type="iframe", locator="iframe#checkout", strategy="css"),
        ContextHop(type="shadow", locator="payment-widget", strategy="css"),
    ]
    # Guardrail #4: primary exception propagates while default_content cleanup still ran
    with pytest.raises(RuntimeError, match="primary click error"):
        await client.click_in_context("css", "button.pay", chain)

    assert ("frame", {"action": "switch", "by": "css", "value": "iframe#checkout"}) in calls
    assert ("frame", {"action": "default"}) in calls


@pytest.mark.asyncio
async def test_mcp_client_bounded_virtualized_table_discovery_stops_early(monkeypatch):
    client = SeleniumMCPClient()
    scroll_steps = []

    batches = [
        {"found": True, "rows": [{"row_index": "1", "text": "Row 1"}, {"row_index": "2", "text": "Row 2"}], "scroll_top": 0, "scroll_height": 1000, "client_height": 200},
        {"found": True, "rows": [{"row_index": "2", "text": "Row 2"}, {"row_index": "3", "text": "Row 3"}], "scroll_top": 160, "scroll_height": 1000, "client_height": 200},
        # Scroll top stops advancing & no new rows -> immediate early stop!
        {"found": True, "rows": [{"row_index": "3", "text": "Row 3"}], "scroll_top": 160, "scroll_height": 1000, "client_height": 200},
        {"found": True, "rows": [{"row_index": "4", "text": "Row 4"}], "scroll_top": 320, "scroll_height": 1000, "client_height": 200},
    ]

    async def fake_exec(script, args=None):
        if "readVirtualizedRows" in script:
            return batches.pop(0)
        scroll_steps.append(args)
        return None

    monkeypatch.setattr(client, "execute_script", fake_exec)
    rows = await client.discover_virtualized_rows(
        "[role='grid']",
        max_rendered_rows=50,
        max_scroll_iterations=10,
        max_duration_seconds=5.0,
    )
    assert [r["row_index"] for r in rows] == ["1", "2", "3"]
    assert len(scroll_steps) == 2
    assert client.last_virtualized_discovery["stop_reason"] == "stagnated"
    assert client.last_virtualized_discovery["identity_reliable"] is True
    assert client.last_virtualized_discovery["identity_mode"] == "stable_id"


@pytest.mark.asyncio
async def test_mcp_client_context_cleanup_covers_all_four_failure_cases(monkeypatch):
    from src.models.ir import ContextHop

    async def make_client():
        session = mock_session()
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
                tool("frame"),
            ]
        ))
        client = SeleniumMCPClient(session=session)
        await client.connect()
        return client

    # (a1) Unavailable 1st iframe -> default_content() cleanup still runs in finally
    client = await make_client()
    calls = []

    async def fail_first_iframe(tool_name, arguments=None):
        calls.append((tool_name, dict(arguments or {})))
        if tool_name == "frame" and arguments.get("action") == "switch":
            raise RuntimeError("1st iframe unavailable")
        return "ok"

    monkeypatch.setattr(client, "call_tool", fail_first_iframe)
    with pytest.raises(RuntimeError, match="1st iframe unavailable"):
        await client._run_in_context(
            [ContextHop(type="iframe", locator="iframe#first", strategy="css")],
            lambda hops: asyncio.sleep(0),
        )
    assert calls[-1] == ("frame", {"action": "default"})

    # (a2) Unavailable nested 2nd iframe -> default_content() restores root
    client = await make_client()
    calls = []

    async def fail_second_iframe(tool_name, arguments=None):
        calls.append((tool_name, dict(arguments or {})))
        if tool_name == "frame" and arguments.get("value") == "iframe#second":
            raise RuntimeError("2nd iframe unavailable")
        return "ok"

    monkeypatch.setattr(client, "call_tool", fail_second_iframe)
    with pytest.raises(RuntimeError, match="2nd iframe unavailable"):
        await client._run_in_context(
            [
                ContextHop(type="iframe", locator="iframe#first", strategy="css"),
                ContextHop(type="iframe", locator="iframe#second", strategy="css"),
            ],
            lambda hops: asyncio.sleep(0),
        )
    assert ("frame", {"action": "default"}) in calls

    # (b) Stale/missing shadow host inside an iframe -> default_content() runs
    import json

    client = await make_client()
    calls = []

    async def stale_shadow_host(tool_name, arguments=None):
        calls.append((tool_name, dict(arguments or {})))
        if tool_name == "execute_script":
            return json.dumps({"ok": False, "error": "Shadow host unavailable or inaccessible"})
        return "ok"

    monkeypatch.setattr(client, "call_tool", stale_shadow_host)
    with pytest.raises(NoSuchElementAdapterError, match="Shadow host unavailable"):
        await client.click_in_context(
            "css",
            "button.pay",
            [
                ContextHop(type="iframe", locator="iframe#checkout", strategy="css"),
                ContextHop(type="shadow", locator="stale-widget", strategy="css"),
            ],
        )
    assert calls[-1] == ("frame", {"action": "default"})

    # (c) Nested iframe -> shadow -> iframe failure + cross-origin inside shadow rejection
    client = await make_client()
    calls = []

    async def nested_shadow_iframe_fail(tool_name, arguments=None):
        calls.append((tool_name, dict(arguments or {})))
        if tool_name == "execute_script":
            script_text = (arguments or {}).get("script", "")
            assert "Cross-origin iframe inside Shadow DOM is inaccessible to script traversal" in script_text
            return json.dumps({
                "ok": False,
                "error": "Cross-origin iframe inside Shadow DOM is inaccessible to script traversal",
            })
        return "ok"

    monkeypatch.setattr(client, "call_tool", nested_shadow_iframe_fail)
    with pytest.raises(NoSuchElementAdapterError, match="Cross-origin iframe inside Shadow DOM"):
        await client.click_in_context(
            "css",
            "button.inner",
            [
                ContextHop(type="iframe", locator="iframe#outer", strategy="css"),
                ContextHop(type="shadow", locator="shell-card", strategy="css"),
                ContextHop(type="iframe", locator="iframe#xorigin", strategy="css"),
            ],
        )
    assert calls[-1] == ("frame", {"action": "default"})

    # (d) Cleanup failure during nested traversal never masks primary error
    client = await make_client()

    async def fail_both(tool_name, arguments=None):
        if tool_name == "frame" and arguments.get("action") == "default":
            raise RuntimeError("cleanup exploded")
        if tool_name == "frame" and arguments.get("action") == "switch":
            raise RuntimeError("primary iframe switch failure")
        return "ok"

    monkeypatch.setattr(client, "call_tool", fail_both)
    with pytest.raises(RuntimeError, match="primary iframe switch failure"):
        await client._run_in_context(
            [ContextHop(type="iframe", locator="iframe#outer", strategy="css")],
            lambda hops: asyncio.sleep(0),
        )


@pytest.mark.asyncio
async def test_mcp_client_snapshot_cross_origin_skip_and_capability_matrix(monkeypatch):
    session = mock_session()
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
            tool("frame"),
        ]
    ))
    client = SeleniumMCPClient(session=session)
    await client.connect()

    frame_calls = []
    root_payload = {
        "mutation_version": 1,
        "current_url": "https://app.example.com",
        "elements": [
            {
                "tag": "button",
                "role": "button",
                "accessible_name": "Main Submit",
                "visible_label": "Main Submit",
                "locator_type": "css",
                "locator": "#main-submit",
                "rule_tier": 1,
                "stability_score": "HIGH",
            }
        ],
        "closed_shadow_hosts": [{"locator": "closed-host", "reason": "closed_or_inaccessible"}],
        "cross_origin_iframes": [
            {
                "locator": "iframe#inside-shadow",
                "strategy": "css",
                "inside_shadow": True,
                "context_chain": [
                    {"type": "shadow", "strategy": "css", "locator": "shell-el"},
                    {"type": "iframe", "strategy": "css", "locator": "iframe#inside-shadow"},
                ],
            },
            {
                "locator": "iframe#top-cross-origin",
                "strategy": "css",
                "inside_shadow": False,
                "context_chain": [
                    {"type": "iframe", "strategy": "css", "locator": "iframe#top-cross-origin"},
                ],
            },
        ],
        "virtualized_containers": [],
    }
    frame_payload = {
        "mutation_version": 1,
        "current_url": "https://other.example.com/embed",
        "elements": [
            {
                "tag": "button",
                "role": "button",
                "accessible_name": "Embedded Pay",
                "visible_label": "Embedded Pay",
                "locator_type": "css",
                "locator": "#pay-btn",
                "rule_tier": 1,
                "stability_score": "HIGH",
            }
        ],
    }

    async def fake_exec(script, args=None):
        if "window.__AI_QA_DOM_DISTILLER__" in script and "root_payload" not in str(frame_calls):
            if any(c.get("value") == "iframe#top-cross-origin" for c in frame_calls):
                return frame_payload
            return root_payload
        return None

    async def fake_switch(by, value, timeout_ms=None):
        frame_calls.append({"action": "switch", "by": by, "value": value})
        return "ok"

    async def fake_default():
        frame_calls.append({"action": "default"})
        return "ok"

    monkeypatch.setattr(client, "execute_script", fake_exec)
    monkeypatch.setattr(client, "switch_to_frame", fake_switch)
    monkeypatch.setattr(client, "switch_to_default_content", fake_default)
    monkeypatch.setattr(client, "read_accessibility_tree", AsyncMock(return_value=({"nodes": []}, "js_fallback")))

    _, result_payload, _ = await client.extract_dom_snapshot()

    # Cross-origin iframe inside shadow root must be skipped; top-level iframe switched + restored
    assert {"action": "switch", "by": "css", "value": "iframe#inside-shadow"} not in frame_calls
    assert {"action": "switch", "by": "css", "value": "iframe#top-cross-origin"} in frame_calls
    assert {"action": "default"} in frame_calls
    assert result_payload["capability_matrix"]["closed_shadow_dom"]["status"] == "unsupported"
    assert all(
        entry["status"] != "supported"
        for entry in result_payload["capability_matrix"].values()
    )


@pytest.mark.asyncio
async def test_mcp_client_virtualized_table_bounds_bottom_and_recycled_nodes(monkeypatch):
    client = SeleniumMCPClient()

    # 1. max_rendered_rows cap
    monkeypatch.setattr(
        client,
        "execute_script",
        AsyncMock(return_value={
            "found": True,
            "rows": [{"stable_id": str(i), "row_index": str(i), "text": f"Row {i}"} for i in range(10)],
            "scroll_top": 0,
            "scroll_height": 1000,
            "client_height": 200,
        }),
    )
    capped = await client.discover_virtualized_rows("[role='grid']", max_rendered_rows=3, max_scroll_iterations=5)
    assert len(capped) == 3
    assert client.last_virtualized_discovery["stop_reason"] == "max_rendered_rows"

    # 2. max_scroll_iterations cap (never reaches bottom, always advances)
    step_idx = {"n": 0}

    async def advancing_exec(script, args=None):
        if "readVirtualizedRows" in script:
            n = step_idx["n"]
            step_idx["n"] += 1
            return {
                "found": True,
                "rows": [{"stable_id": f"id-{n}", "row_index": f"id-{n}", "text": f"Item {n}"}],
                "scroll_top": n * 100,
                "scroll_height": 5000,
                "client_height": 200,
            }
        return None

    monkeypatch.setattr(client, "execute_script", advancing_exec)
    iter_capped = await client.discover_virtualized_rows("[role='grid']", max_rendered_rows=50, max_scroll_iterations=2)
    assert len(iter_capped) == 2
    assert client.last_virtualized_discovery["stop_reason"] == "max_scroll_iterations"

    # 3. max_duration_seconds deadline
    monkeypatch.setattr("src.browser.mcp_client.time.monotonic", lambda: 100.0)
    monkeypatch.setattr(client, "execute_script", AsyncMock(return_value={"found": True, "rows": []}))
    # Force deadline <= current monotonic by resetting after call via side_effect
    times = iter([100.0, 200.0])
    monkeypatch.setattr("src.browser.mcp_client.time.monotonic", lambda: next(times, 200.0))
    timed_out = await client.discover_virtualized_rows("[role='grid']", max_duration_seconds=0.05)
    assert timed_out == []
    assert client.last_virtualized_discovery["stop_reason"] == "max_duration_seconds"

    # Restore monotonic for remaining checks
    import time as _real_time

    monkeypatch.setattr("src.browser.mcp_client.time.monotonic", _real_time.monotonic)

    # 4. Bottom detection stops immediately when scroll_top + client_height >= scroll_height (added > 0)
    scroll_writes = []
    bottom_batches = [
        {"found": True, "rows": [{"stable_id": "1", "row_index": "1", "text": "Row 1"}], "scroll_top": 0, "scroll_height": 400, "client_height": 200},
        {"found": True, "rows": [{"stable_id": "2", "row_index": "2", "text": "Row 2"}], "scroll_top": 200, "scroll_height": 400, "client_height": 200},
    ]

    async def bottom_exec(script, args=None):
        if "readVirtualizedRows" in script:
            return bottom_batches.pop(0)
        scroll_writes.append(args)
        return None

    monkeypatch.setattr(client, "execute_script", bottom_exec)
    bottom_rows = await client.discover_virtualized_rows("[role='grid']", max_scroll_iterations=5)
    assert [r["stable_id"] for r in bottom_rows] == ["1", "2"]
    assert len(scroll_writes) == 1
    assert client.last_virtualized_discovery["stop_reason"] == "bottom_reached"

    # 5. Recycled DOM nodes without stable IDs shift viewport_slot (e.g. slot 1 -> slot 0):
    #    must not duplicate using viewport_slot and must mark identity_reliable=False / heuristic_text.
    recycled_batches = [
        {
            "found": True,
            "identity_mode": "heuristic_text",
            "identity_reliable": False,
            "rows": [
                {"stable_id": None, "row_index": None, "viewport_slot": "0", "text": "Order Alpha"},
                {"stable_id": None, "row_index": None, "viewport_slot": "1", "text": "Order Beta"},
            ],
            "scroll_top": 0,
            "scroll_height": 400,
            "client_height": 200,
        },
        {
            "found": True,
            "identity_mode": "heuristic_text",
            "identity_reliable": False,
            "rows": [
                # Recycled DOM slot 0 now holds "Order Beta"
                {"stable_id": None, "row_index": None, "viewport_slot": "0", "text": "Order Beta"},
                {"stable_id": None, "row_index": None, "viewport_slot": "1", "text": "Order Gamma"},
            ],
            "scroll_top": 200,
            "scroll_height": 400,
            "client_height": 200,
        },
    ]

    async def recycled_exec(script, args=None):
        if "readVirtualizedRows" in script:
            return recycled_batches.pop(0)
        return None

    monkeypatch.setattr(client, "execute_script", recycled_exec)
    recycled_rows = await client.discover_virtualized_rows("[role='grid']", max_scroll_iterations=5)
    assert [r["text"] for r in recycled_rows] == ["Order Alpha", "Order Beta", "Order Gamma"]
    assert all(r["identity_reliable"] is False for r in recycled_rows)
    assert all(r["identity_mode"] == "heuristic_text" for r in recycled_rows)
    assert client.last_virtualized_discovery["identity_reliable"] is False
    assert client.last_virtualized_discovery["identity_mode"] == "heuristic_text"
    assert client.last_virtualized_discovery["stop_reason"] == "bottom_reached"


@pytest.mark.asyncio
async def test_mcp_client_visual_controls_and_in_memory_screenshot_guard(monkeypatch):
    import base64
    import struct
    import zlib
    from src.browser.pii_redactor import PIIRedactionBlockedError, PNG_SIGNATURE, _make_chunk

    session = mock_session()
    client = SeleniumMCPClient(session=session)
    await client.connect()

    # Valid tiny PNG in memory (data URI) accepted without writing to disk
    ihdr = _make_chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
    idat = _make_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00\x00\x00\x00" * 2))
    tiny_png = PNG_SIGNATURE + ihdr + idat + _make_chunk(b"IEND", b"")
    b64 = base64.b64encode(tiny_png).decode("ascii")

    monkeypatch.setattr(client, "take_screenshot", AsyncMock(return_value=f"data:image/png;base64,{b64}"))
    captured = await client.capture_in_memory_screenshot_bytes()
    assert captured == tiny_png

    # Rejects disk-path-only screenshot responses and non-PNG data
    monkeypatch.setattr(client, "take_screenshot", AsyncMock(return_value="/tmp/unredacted_shot.png"))
    with pytest.raises(PIIRedactionBlockedError, match="Disk screenshot paths are unsupported"):
        await client.capture_in_memory_screenshot_bytes()

    for disk_path in (
        r"C:\Users\qa\AppData\Local\Temp\unredacted.png",
        r"\\server\share\shot.png",
        "shot.png",
    ):
        monkeypatch.setattr(client, "take_screenshot", AsyncMock(return_value=disk_path))
        with pytest.raises(PIIRedactionBlockedError, match="Disk screenshot paths are unsupported"):
            await client.capture_in_memory_screenshot_bytes()

    monkeypatch.setattr(client, "take_screenshot", AsyncMock(return_value={"path": "/tmp/shot.png"}))
    with pytest.raises(PIIRedactionBlockedError, match="did not contain in-memory PNG bytes"):
        await client.capture_in_memory_screenshot_bytes()

    monkeypatch.setattr(client, "take_screenshot", AsyncMock(return_value=b"JFIF-not-a-png"))
    with pytest.raises(PIIRedactionBlockedError, match="not a PNG image"):
        await client.capture_in_memory_screenshot_bytes()

    monkeypatch.setattr(client, "take_screenshot", AsyncMock(return_value=tiny_png))
    assert await client.capture_in_memory_screenshot_bytes() == tiny_png

    monkeypatch.setattr(client, "take_screenshot", AsyncMock(return_value={"base64": b64}))
    assert await client.capture_in_memory_screenshot_bytes() == tiny_png

    # extract_sensitive_regions invokes zero-arg distiller helper (no raw secrets in args)
    recorded_args = []

    async def fake_exec(script, args=None):
        recorded_args.append(args)
        if "window.__AI_QA_ALLOWED_DOMAINS__=[" in script:
            return {
                "mutation_version": 1,
                "current_url": "https://app.example.com",
                "elements": [
                    {
                        "tag": "button",
                        "role": "button",
                        "accessible_name": "Save",
                        "visible_label": "Save",
                        "locator_type": "css",
                        "locator": "#save",
                        "rule_tier": 1,
                        "stability_score": "HIGH",
                    }
                ],
                "visual_controls": [
                    {"tag": "canvas", "role": "canvas", "label": "Signature", "rect": {"x": 10, "y": 10, "width": 50, "height": 20}},
                ],
            }
        if "extractSensitiveRegions" in script:
            return {"viewport": {"width": 100, "height": 100, "dpr": 1.0}, "regions": []}
        return {}

    monkeypatch.setattr(client, "execute_script", fake_exec)
    monkeypatch.setattr(client, "read_accessibility_tree", AsyncMock(return_value=({"nodes": []}, "js_fallback")))
    regions = await client.extract_sensitive_regions()
    assert regions["viewport"]["dpr"] == 1.0
    assert recorded_args[0] == []

    snapshot_id, result_payload, prompt_data = await client.extract_dom_snapshot()
    assert result_payload["visual_controls"][0]["tag"] == "canvas"
    assert result_payload["capability_matrix"]["canvas_controls"]["status"] == "partially_supported"
    # 90-row default LLM element rows must not be inflated with visual_controls
    assert len(client.snapshot_manager.get_snapshot(snapshot_id)["mapping"]) == 1
    assert "Signature" not in prompt_data["prompt"]


@pytest.mark.asyncio
async def test_mcp_client_capture_screenshot_omits_output_path_via_call_tool():
    import base64
    import struct
    import zlib
    from src.browser.pii_redactor import PNG_SIGNATURE, _make_chunk

    ihdr = _make_chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
    idat = _make_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00\x00\x00\x00" * 2))
    tiny_png = PNG_SIGNATURE + ihdr + idat + _make_chunk(b"IEND", b"")
    b64 = base64.b64encode(tiny_png).decode("ascii")

    session = mock_session()
    session.call_tool.return_value = result(f"data:image/png;base64,{b64}")
    client = SeleniumMCPClient(session=session)
    await client.connect()

    captured = await client.capture_in_memory_screenshot_bytes()
    assert captured == tiny_png
    session.call_tool.assert_awaited_once_with("take_screenshot", {})
