from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, AsyncContextManager, Iterable, Protocol

import jsonschema
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from config.settings import load_settings
from src.browser.locator_engine import LocatorEngine
from src.browser.snapshot_manager import SnapshotManager


class AdapterError(RuntimeError):
    pass


class NoSuchElementAdapterError(AdapterError):
    pass


class StaleElementAdapterError(AdapterError):
    pass


class ElementClickInterceptedAdapterError(AdapterError):
    pass


class TimeoutAdapterError(AdapterError):
    pass


class MCPDisconnectedError(AdapterError):
    pass


class SchemaValidationAdapterError(AdapterError):
    pass


class BrowserAdapter(Protocol):
    async def start_session(
        self,
        execution_id: str,
        headed: bool = False,
    ) -> str: ...

    async def close_session(self) -> None: ...

    async def navigate(self, url: str) -> str: ...

    async def execute_script(self, script: str, args: list[Any] | None = None) -> Any: ...

    async def click(
        self,
        by: str,
        value: str,
        timeout_ms: int | None = None,
    ) -> str: ...

    async def interact(
        self,
        action: str,
        by: str,
        value: str,
        timeout_ms: int | None = None,
    ) -> str: ...

    async def fill(
        self,
        by: str,
        value: str,
        text: str,
        timeout_ms: int | None = None,
    ) -> str: ...

    async def send_keys(
        self,
        by: str,
        value: str,
        text: str,
        timeout_ms: int | None = None,
    ) -> str: ...

    async def get_current_url(self) -> str: ...

    async def get_element_text(
        self,
        by: str,
        value: str,
        timeout_ms: int | None = None,
    ) -> str: ...

    async def get_element_attribute(
        self,
        by: str,
        value: str,
        attribute: str,
        timeout_ms: int | None = None,
    ) -> str: ...

    async def take_screenshot(self, output_path: str | None = None) -> Any: ...

    async def extract_dom_snapshot(self) -> tuple[str, dict[str, Any], dict[str, Any]]: ...


LOCATOR_PROPERTIES = {
    "by": {
        "type": "string",
        "enum": ["id", "css", "xpath", "name", "tag", "class"],
    },
    "value": {"type": "string"},
    "timeout": {"type": "number"},
}


DISCOVERED_TOOL_SCHEMAS = {
    "start_browser": {
        "type": "object",
        "properties": {
            "browser": {
                "type": "string",
                "enum": ["chrome", "firefox", "edge", "safari"],
            },
            "options": {
                "type": "object",
                "properties": {
                    "headless": {"type": "boolean"},
                    "arguments": {"type": "array", "items": {"type": "string"}},
                },
                "additionalProperties": False,
            },
        },
        "required": ["browser"],
        "additionalProperties": False,
    },
    "navigate": {
        "type": "object",
        "properties": {"url": {"type": "string"}},
        "required": ["url"],
        "additionalProperties": False,
    },
    "interact": {
        "type": "object",
        "properties": {
            **LOCATOR_PROPERTIES,
            "action": {
                "type": "string",
                "enum": ["click", "doubleclick", "rightclick", "hover"],
            },
        },
        "required": ["action", "by", "value"],
        "additionalProperties": False,
    },
    "send_keys": {
        "type": "object",
        "properties": {
            **LOCATOR_PROPERTIES,
            "text": {"type": "string"},
        },
        "required": ["by", "value", "text"],
        "additionalProperties": False,
    },
    "get_element_text": {
        "type": "object",
        "properties": LOCATOR_PROPERTIES,
        "required": ["by", "value"],
        "additionalProperties": False,
    },
    "press_key": {
        "type": "object",
        "properties": {"key": {"type": "string"}},
        "required": ["key"],
        "additionalProperties": False,
    },
    "upload_file": {
        "type": "object",
        "properties": {
            **LOCATOR_PROPERTIES,
            "filePath": {"type": "string"},
        },
        "required": ["by", "value", "filePath"],
        "additionalProperties": False,
    },
    "take_screenshot": {
        "type": "object",
        "properties": {"outputPath": {"type": "string"}},
        "additionalProperties": False,
    },
    "close_session": {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    "get_element_attribute": {
        "type": "object",
        "properties": {
            **LOCATOR_PROPERTIES,
            "attribute": {"type": "string"},
        },
        "required": ["by", "value", "attribute"],
        "additionalProperties": False,
    },
    "execute_script": {
        "type": "object",
        "properties": {
            "script": {"type": "string"},
            "args": {"type": "array"},
        },
        "required": ["script"],
        "additionalProperties": False,
    },
    "delete_cookie": {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "additionalProperties": False,
    },
    "diagnostics": {
        "type": "object",
        "properties": {
            "type": {"type": "string", "enum": ["console", "errors", "network"]},
            "clear": {"type": "boolean"},
        },
        "required": ["type"],
        "additionalProperties": False,
    },
}


class SeleniumMCPClient:
    def __init__(
        self,
        session: ClientSession | None = None,
        server_parameters: StdioServerParameters | None = None,
        execution_id: str | None = None,
        locator_engine: LocatorEngine | None = None,
        snapshot_manager: SnapshotManager | None = None,
        allowed_domains: Iterable[str] | None = None,
        headed: bool = False,
    ) -> None:
        settings = load_settings()
        command = settings.mcp_server_command
        self.execution_id = execution_id or "exec_default"
        self.server_parameters = server_parameters or StdioServerParameters(
            command=command[0],
            args=command[1:],
            encoding="utf-8",
        )
        self.session = session
        self._stdio_context: AsyncContextManager[Any] | None = None
        self._connected = False
        self._active = False
        self.tool_schemas: dict[str, dict[str, Any]] = {}
        self.resource_uris: list[str] = []
        self.locator_engine = locator_engine or LocatorEngine()
        self.snapshot_manager = snapshot_manager or SnapshotManager()
        self.allowed_domains = (
            set(allowed_domains) if allowed_domains is not None else None
        )
        self.headed = headed

    @staticmethod
    def _normalize_dom_text(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return re.sub(r"\s+", " ", value).strip()

    async def __aenter__(self) -> "SeleniumMCPClient":
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close_session()
        if self._stdio_context is not None:
            await self._stdio_context.__aexit__(exc_type, exc, tb)
            self._stdio_context = None

    async def connect(self) -> None:
        if self._connected:
            return
        if self.session is None:
            self._stdio_context = stdio_client(self.server_parameters)
            read_stream, write_stream = await self._stdio_context.__aenter__()
            self.session = ClientSession(read_stream, write_stream)
            await self.session.__aenter__()
        try:
            await self.session.initialize()
            tools = await self.session.list_tools()
            resources = await self.session.list_resources()
        except Exception as exc:
            await self._disconnect_after_failure()
            raise MCPDisconnectedError(f"MCP server disconnected during discovery: {exc}") from exc

        live_tools = {tool.name: tool for tool in tools.tools}
        self.tool_schemas = {}
        for name, tool in live_tools.items():
            live_schema = getattr(tool, "inputSchema", None)
            if live_schema:
                self.tool_schemas[name] = live_schema
            elif name in DISCOVERED_TOOL_SCHEMAS:
                self.tool_schemas[name] = DISCOVERED_TOOL_SCHEMAS[name]

        self.resource_uris = [str(resource.uri) for resource in resources.resources]
        self._connected = True

    async def _disconnect_after_failure(self) -> None:
        if self.session is not None:
            try:
                await self.session.__aexit__(None, None, None)
            except Exception:
                pass
        if self._stdio_context is not None:
            try:
                await self._stdio_context.__aexit__(None, None, None)
            except Exception:
                pass
        self._stdio_context = None
        self.session = None
        self._connected = False
        self._active = False

    def validate_tool_arguments(
        self,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> None:
        if tool_name not in self.tool_schemas:
            raise SchemaValidationAdapterError(
                f"Unknown MCP tool {tool_name!r}; tool was not discovered"
            )
        schema = self.tool_schemas[tool_name]
        errors = sorted(
            jsonschema.Draft202012Validator(schema).iter_errors(arguments),
            key=lambda error: list(error.absolute_path),
        )
        if errors:
            details = "; ".join(error.message for error in errors)
            raise SchemaValidationAdapterError(
                f"Invalid arguments for MCP tool {tool_name}: {details}"
            )

    def _result_text(self, result: Any) -> str:
        if getattr(result, "isError", False):
            text = self._extract_text(result)
            raise self.map_selenium_error(text)
        return self._extract_text(result)

    @staticmethod
    def _extract_text(result: Any) -> str:
        content = getattr(result, "content", None)
        if content is None and isinstance(result, dict):
            content = result.get("content")
        pieces: list[str] = []
        if content:
            for item in content:
                text = getattr(item, "text", None)
                if text is None and isinstance(item, dict):
                    text = item.get("text")
                if text is not None:
                    pieces.append(str(text))
        return "\n".join(pieces)

    @staticmethod
    def map_selenium_error(text: str) -> AdapterError:
        lower = text.lower()
        if "no such element" in lower or "nosuchelement" in lower:
            return NoSuchElementAdapterError(text)
        if "stale element" in lower or "staleelement" in lower:
            return StaleElementAdapterError(text)
        if "element click intercepted" in lower or "intercepted" in lower:
            return ElementClickInterceptedAdapterError(text)
        if "timeout" in lower or "timed out" in lower:
            return TimeoutAdapterError(text)
        if any(token in lower for token in ("disconnected", "broken pipe", "closed", "transport")):
            return MCPDisconnectedError(text)
        return AdapterError(text)

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> str:
        if not self._connected:
            await self.connect()
        args = arguments or {}
        self.validate_tool_arguments(tool_name, args)
        try:
            result = await self.session.call_tool(tool_name, args)
        except Exception as exc:
            lower = str(exc).lower()
            if any(token in lower for token in ("disconnected", "broken pipe", "closed", "transport")):
                raise MCPDisconnectedError(f"MCP transport disconnected: {exc}") from exc
            raise AdapterError(f"MCP call failed: {exc}") from exc
        return self._result_text(result)

    async def start_session(
        self,
        execution_id: str,
        headed: bool | None = None,
    ) -> str:
        self.execution_id = execution_id
        show_browser = self.headed if headed is None else headed
        if not self._connected:
            await self.connect()
        try:
            arguments = [
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--window-size=1440,900",
            ]
            if show_browser:
                arguments.append("--window-position=40,40")
            self._active = True
            response = await self.call_tool(
                "start_browser",
                {
                    "browser": "chrome",
                    "options": {
                        "headless": not show_browser,
                        "arguments": arguments,
                    },
                },
            )
            if show_browser:
                await self.execute_script(
                    "window.moveTo(40,40);"
                    "window.resizeTo(1440,900);"
                    "window.focus();"
                )
            await self.delete_cookie()
            await self.execute_script(
                "window.localStorage?.clear(); window.sessionStorage?.clear();",
            )
            return response
        except Exception:
            await self.close_session()
            raise

    async def close_session(self) -> None:
        if not self._connected:
            return
        cleanup_error: Exception | None = None
        try:
            if self._active:
                try:
                    await self.delete_cookie()
                except Exception as exc:
                    cleanup_error = exc
                try:
                    await self.call_tool("close_session", {})
                except Exception as exc:
                    if cleanup_error is None:
                        cleanup_error = exc
        finally:
            self._active = False
            await self._disconnect_after_failure()
        if cleanup_error is not None:
            raise cleanup_error

    async def delete_cookie(self) -> str:
        if "delete_cookie" not in self.tool_schemas:
            return ""
        return await self.call_tool("delete_cookie", {})

    async def navigate(self, url: str) -> str:
        return await self.call_tool("navigate", {"url": url})

    async def execute_script(
        self,
        script: str,
        args: list[Any] | None = None,
    ) -> Any:
        arguments: dict[str, Any] = {"script": script}
        if args is not None:
            arguments["args"] = args
        text = await self.call_tool("execute_script", arguments)
        stripped = text.strip()
        if not stripped or stripped.startswith("Script executed"):
            return None
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            return stripped

    async def interact(
        self,
        action: str,
        by: str,
        value: str,
        timeout_ms: int | None = None,
    ) -> str:
        arguments: dict[str, Any] = {
            "action": action,
            "by": by,
            "value": value,
        }
        if timeout_ms is not None:
            arguments["timeout"] = timeout_ms
        return await self.call_tool("interact", arguments)

    async def click(
        self,
        by: str,
        value: str,
        timeout_ms: int | None = None,
    ) -> str:
        return await self.interact("click", by, value, timeout_ms)

    async def send_keys(
        self,
        by: str,
        value: str,
        text: str,
        timeout_ms: int | None = None,
    ) -> str:
        arguments: dict[str, Any] = {"by": by, "value": value, "text": text}
        if timeout_ms is not None:
            arguments["timeout"] = timeout_ms
        return await self.call_tool("send_keys", arguments)

    async def fill(
        self,
        by: str,
        value: str,
        text: str,
        timeout_ms: int | None = None,
    ) -> str:
        return await self.send_keys(by, value, text, timeout_ms)

    async def get_current_url(self) -> str:
        result = await self.execute_script("return window.location.href;", [])
        if isinstance(result, str):
            return result
        if isinstance(result, dict):
            return str(result.get("href") or "")
        return str(result)

    async def get_element_text(
        self,
        by: str,
        value: str,
        timeout_ms: int | None = None,
    ) -> str:
        arguments: dict[str, Any] = {"by": by, "value": value}
        if timeout_ms is not None:
            arguments["timeout"] = timeout_ms
        return await self.call_tool("get_element_text", arguments)

    async def get_element_attribute(
        self,
        by: str,
        value: str,
        attribute: str,
        timeout_ms: int | None = None,
    ) -> str:
        arguments: dict[str, Any] = {
            "by": by,
            "value": value,
            "attribute": attribute,
        }
        if timeout_ms is not None:
            arguments["timeout"] = timeout_ms
        return await self.call_tool("get_element_attribute", arguments)

    async def take_screenshot(self, output_path: str | None = None) -> Any:
        arguments: dict[str, Any] = {}
        if output_path is not None:
            arguments["outputPath"] = output_path
        return await self.call_tool("take_screenshot", arguments)

    async def extract_dom_snapshot(
        self,
    ) -> tuple[str, dict[str, Any], dict[str, Any]]:
        distiller_path = Path(__file__).with_name("dom_distiller.js")
        snippet = distiller_path.read_text(encoding="utf-8")
        configured_domains = (
            self.allowed_domains
            if self.allowed_domains is not None
            else load_settings().allowed_domain_set
        )
        allowed_domains = json.dumps(sorted(configured_domains))
        script = (
            "return (function(){"
            f"window.__AI_QA_ALLOWED_DOMAINS__={allowed_domains};"
            f"return {snippet};"
            "})();"
        )
        payload = await self.execute_script(script)
        if not isinstance(payload, dict):
            raise AdapterError("DOM distiller did not return a JSON object")

        elements = payload.get("elements")
        if not isinstance(elements, list):
            raise AdapterError("DOM distiller result has no elements array")
        for element in elements:
            if not isinstance(element, dict):
                continue
            for field in ("accessible_name", "visible_label", "normalized_text"):
                if field in element:
                    element[field] = self._normalize_dom_text(element[field])

        snapshot_id = self.snapshot_manager.create_snapshot(
            elements,
            mutation_version=int(payload.get("mutation_version", 0)),
            current_url=await self.get_current_url(),
        )
        result_payload = {
            "snapshot_id": snapshot_id,
            "mutation_version": int(payload.get("mutation_version", 0)),
            "elements": elements,
        }
        return snapshot_id, result_payload, {
            "prompt": self.snapshot_manager.format_llm_payload(
                snapshot_id,
                goal="Inspect the current page",
                current_url=await self.get_current_url(),
            )
        }
