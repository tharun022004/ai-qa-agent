from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path
from typing import Any, AsyncContextManager, Iterable, Mapping, Protocol

import jsonschema
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from config.settings import load_settings
from src.browser.capability_matrix import BrowserCapabilityMatrix
from src.browser.locator_engine import LocatorEngine
from src.browser.pii_redactor import PIIRedactionBlockedError, PNG_SIGNATURE
from src.browser.snapshot_manager import SnapshotManager
from src.models.ir import ContextHop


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
    "frame": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["switch", "default"]},
            "by": {
                "type": "string",
                "enum": ["id", "css", "xpath", "name", "tag", "class"],
            },
            "value": {"type": "string"},
            "index": {"type": "number"},
            "timeout": {"type": "number"},
        },
        "required": ["action"],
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
        self.last_virtualized_discovery: dict[str, Any] = {}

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

    async def capture_in_memory_screenshot_bytes(self) -> bytes:
        """Capture an in-memory PNG buffer without passing disk paths (fail closed otherwise)."""
        raw = await self.take_screenshot(output_path=None)
        if isinstance(raw, (bytes, bytearray)):
            data = bytes(raw)
        elif isinstance(raw, Mapping):
            candidate = raw.get("image") or raw.get("data") or raw.get("base64") or ""
            if not isinstance(candidate, str) or not candidate.strip():
                raise PIIRedactionBlockedError("Screenshot payload did not contain in-memory PNG bytes")
            raw = candidate
            data = b""
        elif not isinstance(raw, str):
            raise PIIRedactionBlockedError("Unsupported in-memory screenshot return type")
        else:
            data = b""

        if not data:
            text = raw.strip()
            if text.startswith("{"):
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError as exc:
                    raise PIIRedactionBlockedError("Malformed JSON screenshot payload") from exc
                if not isinstance(parsed, Mapping):
                    raise PIIRedactionBlockedError("Screenshot JSON payload must be an object")
                candidate = parsed.get("image") or parsed.get("data") or parsed.get("base64") or ""
                if not isinstance(candidate, str) or not candidate.strip():
                    raise PIIRedactionBlockedError("Screenshot JSON lacked base64 PNG data")
                text = candidate.strip()

            if text.startswith("data:image/png;base64,"):
                text = text.split(",", 1)[1]
            elif (
                "\\" in text
                or text.lower().endswith(".png")
                or bool(re.match(r"^[A-Za-z]:[\\/]", text))
                or text.startswith(("/", "~/", "./", "../"))
            ):
                # Disk paths returned by external servers are rejected to fail closed cleanly
                raise PIIRedactionBlockedError("Disk screenshot paths are unsupported; require in-memory PNG")

            try:
                data = base64.b64decode(text, validate=True)
            except Exception as exc:
                raise PIIRedactionBlockedError(
                    "In-memory screenshot is neither PNG bytes nor valid base64"
                ) from exc

        if not data.startswith(PNG_SIGNATURE):
            raise PIIRedactionBlockedError("Captured screenshot is not a PNG image")
        return data

    async def extract_sensitive_regions(self) -> dict[str, Any]:
        """Extract local DOM sensitive-region geometry without passing raw secrets to JS."""
        distiller_path = Path(__file__).with_name("dom_distiller.js")
        snippet = distiller_path.read_text(encoding="utf-8")
        result = await self.execute_script(
            "return (function(){"
            "if(!window.__AI_QA_DOM_DISTILLER__){"
            f"(function(){{{snippet}}})();"
            "}"
            "return window.__AI_QA_DOM_DISTILLER__ && "
            "window.__AI_QA_DOM_DISTILLER__.extractSensitiveRegions "
            "? window.__AI_QA_DOM_DISTILLER__.extractSensitiveRegions() : null;"
            "})();",
            [],
        )
        if not isinstance(result, dict) or not isinstance(result.get("viewport"), dict):
            raise PIIRedactionBlockedError("Failed to extract local DOM sensitive region geometry")
        return result

    async def switch_to_frame(
        self,
        by: str,
        value: str,
        timeout_ms: int | None = None,
    ) -> str:
        arguments: dict[str, Any] = {"action": "switch", "by": by, "value": value}
        if timeout_ms is not None:
            arguments["timeout"] = timeout_ms
        return await self.call_tool("frame", arguments)

    async def switch_to_default_content(self) -> str:
        if "frame" not in self.tool_schemas:
            return ""
        return await self.call_tool("frame", {"action": "default"})

    @staticmethod
    def _split_iframe_prefix(
        context_chain: Iterable[ContextHop | Mapping[str, Any]],
    ) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        hops = [
            hop.model_dump() if isinstance(hop, ContextHop) else dict(hop)
            for hop in context_chain
        ]
        driver_iframes: list[dict[str, str]] = []
        remaining: list[dict[str, str]] = []
        seen_shadow = False
        for hop in hops:
            if hop["type"] == "shadow":
                seen_shadow = True
                remaining.append(hop)
            elif hop["type"] == "iframe" and not seen_shadow:
                driver_iframes.append(hop)
            else:
                remaining.append(hop)
        return driver_iframes, remaining

    async def _run_in_context(
        self,
        context_chain: Iterable[ContextHop | Mapping[str, Any]],
        callback: Any,
    ) -> Any:
        chain_list = list(context_chain or [])
        has_iframe = any(
            (hop.type if isinstance(hop, ContextHop) else hop.get("type")) == "iframe"
            for hop in chain_list
        )
        driver_iframes, remaining_hops = self._split_iframe_prefix(chain_list)
        try:
            for hop in driver_iframes:
                await self.switch_to_frame(hop["strategy"], hop["locator"])
            return await callback(remaining_hops)
        finally:
            if has_iframe:
                try:
                    await self.switch_to_default_content()
                except Exception:
                    # Guardrail #4: cleanup failure must never mask primary exception
                    pass

    @staticmethod
    def _context_resolution_preamble() -> str:
        return (
            "function resolveInContext(hops, by, target){"
            "let currentRoot=document;"
            "for(const hop of (hops||[])){"
            "if(hop.type==='shadow'){"
            "if(hop.strategy!=='css')return {ok:false,error:'Shadow hop requires CSS selector'};"
            "const hosts=currentRoot.querySelectorAll(hop.locator);"
            "if(hosts.length!==1)return {ok:false,error:'Shadow host not unique or missing'};"
            "const host=hosts[0];"
            "const rect=host.getBoundingClientRect();"
            "if(!rect.width||!rect.height)return {ok:false,error:'Shadow host is not visible'};"
            "if(!host.shadowRoot)return {ok:false,error:'Shadow root is closed or inaccessible'};"
            "currentRoot=host.shadowRoot;"
            "}else if(hop.type==='iframe'){"
            "if(hop.strategy!=='css')return {ok:false,error:'Shadow-hosted iframe hop requires CSS selector'};"
            "const frames=currentRoot.querySelectorAll(hop.locator);"
            "if(frames.length!==1)return {ok:false,error:'Nested iframe not unique or missing'};"
            "const f=frames[0];"
            "let doc=null;try{doc=f.contentDocument||null;}catch(_e){doc=null;}"
            "if(!doc)return {ok:false,error:'Cross-origin iframe inside Shadow DOM is inaccessible to script traversal'};"
            "currentRoot=doc;"
            "}"
            "}"
            "let el=null,count=0;"
            "if(by==='css'){"
            "const matches=currentRoot.querySelectorAll(target);"
            "count=matches.length;if(count===1)el=matches[0];"
            "}else{"
            "const ownerDoc=currentRoot.nodeType===9?currentRoot:(currentRoot.ownerDocument||document);"
            "const snap=ownerDoc.evaluate(target,currentRoot,null,XPathResult.ORDERED_NODE_SNAPSHOT_TYPE,null);"
            "count=snap.snapshotLength;if(count===1)el=snap.snapshotItem(0);"
            "}"
            "return {ok:true,el,count,root:currentRoot};"
            "}"
        )

    async def revalidate_in_context(
        self,
        by: str,
        value: str,
        context_chain: Iterable[ContextHop | Mapping[str, Any]],
    ) -> dict[str, Any]:
        async def _probe(remaining_hops: list[dict[str, str]]) -> dict[str, Any]:
            script = (
                "return (function(hops,by,target){"
                + self._context_resolution_preamble()
                + "const r=resolveInContext(hops,by,target);"
                "if(!r.ok)return {count:0,visible:false,enabled:false,obstructed:false,"
                "unobstructed:false,context_valid:false,context_error:r.error};"
                "if(r.count!==1||!r.el)return {count:r.count||0,visible:false,enabled:false,"
                "obstructed:false,unobstructed:false,context_valid:true};"
                "const e=r.el;"
                "const rect=e.getBoundingClientRect();"
                "const visible=!!rect.width&&!!rect.height&&getComputedStyle(e).visibility!=='hidden';"
                "const enabled=!e.disabled&&e.getAttribute('aria-disabled')!=='true';"
                "const norm=v=>String(v||'').replace(/\\s+/g,' ').trim();"
                "const tag=e.tagName.toLowerCase();"
                "const role=norm(e.getAttribute('role')).toLowerCase();"
                "const name=norm(e.getAttribute('aria-label'))||norm(e.textContent).slice(0,200);"
                "return {count:1,visible,enabled,obstructed:false,unobstructed:true,"
                "obstruction_reason:'',tag,role,accessible_name:name,"
                "href:tag==='a'?e.getAttribute('href'):null,context_container:'',"
                "context_valid:true};"
                "})(arguments[0],arguments[1],arguments[2]);"
            )
            res = await self.execute_script(script, [remaining_hops, by, value])
            return res if isinstance(res, dict) else {}

        return await self._run_in_context(context_chain, _probe)

    async def click_in_context(
        self,
        by: str,
        value: str,
        context_chain: Iterable[ContextHop | Mapping[str, Any]],
    ) -> str:
        async def _act(remaining_hops: list[dict[str, str]]) -> str:
            if not remaining_hops:
                return await self.click(by, value)
            script = (
                "return (function(hops,by,target){"
                + self._context_resolution_preamble()
                + "const r=resolveInContext(hops,by,target);"
                "if(!r.ok)return {ok:false,error:r.error};"
                "if(r.count!==1||!r.el)return {ok:false,error:'Target not unique or missing (count='+r.count+')'};"
                "r.el.scrollIntoView({block:'center',inline:'center',behavior:'instant'});"
                "r.el.click();"
                "return {ok:true,message:'Element clicked in context'};"
                "})(arguments[0],arguments[1],arguments[2]);"
            )
            res = await self.execute_script(script, [remaining_hops, by, value])
            if not isinstance(res, dict) or not res.get("ok"):
                raise NoSuchElementAdapterError(
                    str((res or {}).get("error") or "Context click failed")
                )
            return str(res.get("message") or "Element clicked in context")

        return await self._run_in_context(context_chain, _act)

    async def fill_in_context(
        self,
        by: str,
        value: str,
        text: str,
        context_chain: Iterable[ContextHop | Mapping[str, Any]],
    ) -> str:
        async def _act(remaining_hops: list[dict[str, str]]) -> str:
            if not remaining_hops:
                return await self.fill(by, value, text)
            script = (
                "return (function(hops,by,target,text){"
                + self._context_resolution_preamble()
                + "const r=resolveInContext(hops,by,target);"
                "if(!r.ok)return {ok:false,error:r.error};"
                "if(r.count!==1||!r.el)return {ok:false,error:'Target not unique or missing'};"
                "r.el.value=text;"
                "r.el.dispatchEvent(new Event('input',{bubbles:true}));"
                "r.el.dispatchEvent(new Event('change',{bubbles:true}));"
                "return {ok:true,message:'Text entered in context'};"
                "})(arguments[0],arguments[1],arguments[2],arguments[3]);"
            )
            res = await self.execute_script(script, [remaining_hops, by, value, text])
            if not isinstance(res, dict) or not res.get("ok"):
                raise NoSuchElementAdapterError(
                    str((res or {}).get("error") or "Context fill failed")
                )
            return str(res.get("message") or "Text entered in context")

        return await self._run_in_context(context_chain, _act)

    async def select_in_context(
        self,
        by: str,
        value: str,
        selection: str,
        context_chain: Iterable[ContextHop | Mapping[str, Any]],
    ) -> str:
        async def _act(remaining_hops: list[dict[str, str]]) -> str:
            script = (
                "return (function(hops,by,target,selection){"
                + self._context_resolution_preamble()
                + "const r=resolveInContext(hops,by,target);"
                "if(!r.ok)return {ok:false,error:r.error};"
                "if(r.count!==1||!r.el)return {ok:false,error:'Select target not unique or missing'};"
                "const e=r.el;"
                "if(e.tagName.toLowerCase()==='select'){"
                "const opt=Array.from(e.options).find(o=>o.value===selection||o.textContent.trim()===selection);"
                "if(!opt)return {ok:false,error:'Option not found'};e.value=opt.value;"
                "}else{e.value=selection;}"
                "e.dispatchEvent(new Event('change',{bubbles:true}));"
                "return {ok:true,message:'Selected in context'};"
                "})(arguments[0],arguments[1],arguments[2],arguments[3]);"
            )
            res = await self.execute_script(script, [remaining_hops, by, value, selection])
            if not isinstance(res, dict) or not res.get("ok"):
                raise NoSuchElementAdapterError(
                    str((res or {}).get("error") or "Context select failed")
                )
            return str(res.get("message") or "Selected in context")

        return await self._run_in_context(context_chain, _act)

    async def read_element_in_context(
        self,
        cmd: str,
        by: str,
        value: str,
        context_chain: Iterable[ContextHop | Mapping[str, Any]],
        attribute: str | None = None,
    ) -> Any:
        async def _read(remaining_hops: list[dict[str, str]]) -> Any:
            if not remaining_hops:
                if cmd == "assert_text":
                    return await self.get_element_text(by, value)
                if cmd == "assert_attribute":
                    return await self.get_element_attribute(by, value, str(attribute or ""))
            script = (
                "return (function(hops,cmd,by,target,attr){"
                + self._context_resolution_preamble()
                + "const r=resolveInContext(hops,by,target);"
                "if(!r.ok)return {ok:false,error:r.error};"
                "if(cmd==='assert_count'){return {ok:true,value:r.count||0};}"
                "if(r.count!==1||!r.el)return {ok:false,error:'Target missing'};"
                "const e=r.el;"
                "if(cmd==='assert_visible')return {ok:true,value:!!(e.getBoundingClientRect().width>0)};"
                "if(cmd==='assert_text')return {ok:true,value:String(e.textContent||'').replace(/\\s+/g,' ').trim()};"
                "if(cmd==='assert_attribute')return {ok:true,value:e.getAttribute(attr)};"
                "if(cmd==='assert_value')return {ok:true,value:e.value};"
                "return {ok:false,error:'Unsupported assertion cmd'};"
                "})(arguments[0],arguments[1],arguments[2],arguments[3],arguments[4]);"
            )
            res = await self.execute_script(script, [remaining_hops, cmd, by, value, attribute])
            if not isinstance(res, dict) or not res.get("ok"):
                raise NoSuchElementAdapterError(
                    str((res or {}).get("error") or "Context read failed")
                )
            return res.get("value")

        return await self._run_in_context(context_chain, _read)

    async def read_accessibility_tree(self) -> tuple[dict[str, Any] | None, str]:
        if (
            self._connected
            and self.session is not None
            and "accessibility://current" in self.resource_uris
            and hasattr(self.session, "read_resource")
        ):
            try:
                resource = await self.session.read_resource("accessibility://current")
                contents = getattr(resource, "contents", None) or []
                for item in contents:
                    text = getattr(item, "text", None)
                    if text:
                        parsed = json.loads(text)
                        if isinstance(parsed, dict):
                            return parsed, "mcp_resource"
            except Exception:
                pass
        return None, "js_fallback"

    async def discover_virtualized_rows(
        self,
        container_selector: str,
        *,
        max_rendered_rows: int = 100,
        max_scroll_iterations: int = 5,
        max_duration_seconds: float = 3.0,
    ) -> list[dict[str, Any]]:
        """Bounded incremental visible-row discovery with honest identity mode."""
        max_rows = max(1, int(max_rendered_rows))
        max_iters = max(1, int(max_scroll_iterations))
        deadline = time.monotonic() + max(0.05, float(max_duration_seconds))
        collected: dict[str, dict[str, Any]] = {}
        prev_scroll_top: float | None = None
        stop_reason = "max_scroll_iterations"
        any_missing_or_mixed_stable_id = False

        for iteration in range(max_iters):
            if time.monotonic() >= deadline:
                stop_reason = "max_duration_seconds"
                break
            if len(collected) >= max_rows:
                stop_reason = "max_rendered_rows"
                break
            batch = await self.execute_script(
                "return window.__AI_QA_DOM_DISTILLER__ "
                "? window.__AI_QA_DOM_DISTILLER__.readVirtualizedRows(arguments[0], arguments[1]) "
                ": {found:false,rows:[]};",
                [container_selector, max_rows],
            )
            if not isinstance(batch, dict) or not batch.get("found"):
                stop_reason = "container_not_found"
                break
            if (
                batch.get("identity_reliable") is False
                or batch.get("identity_mode") == "heuristic_text"
            ):
                any_missing_or_mixed_stable_id = True
            added = 0
            for raw_row in batch.get("rows") or []:
                raw_stable = (
                    raw_row.get("stable_id")
                    if "stable_id" in raw_row
                    else raw_row.get("row_index")
                )
                stable_id = (
                    str(raw_stable).strip()
                    if raw_stable not in (None, "")
                    else None
                )
                norm_text = self._normalize_dom_text(str(raw_row.get("text") or ""))
                if stable_id is not None:
                    key = f"stable::{stable_id}::{norm_text}"
                else:
                    any_missing_or_mixed_stable_id = True
                    # Never deduplicate by viewport DOM slot (breaks under node recycling).
                    key = f"heuristic::{norm_text}"
                if key not in collected:
                    row_entry = dict(raw_row)
                    row_entry["stable_id"] = stable_id
                    row_entry["identity_mode"] = (
                        "stable_id" if stable_id is not None else "heuristic_text"
                    )
                    row_entry["identity_reliable"] = stable_id is not None
                    collected[key] = row_entry
                    added += 1
                    if len(collected) >= max_rows:
                        stop_reason = "max_rendered_rows"
                        break
            scroll_top = float(batch.get("scroll_top", 0) or 0)
            scroll_height = float(batch.get("scroll_height", 0) or 0)
            client_height = float(batch.get("client_height", 0) or 0)
            if len(collected) >= max_rows:
                stop_reason = "max_rendered_rows"
                break
            if prev_scroll_top is not None and (added == 0 or scroll_top <= prev_scroll_top):
                stop_reason = "stagnated"
                break
            if scroll_top + client_height >= scroll_height:
                stop_reason = "bottom_reached"
                break
            if iteration + 1 >= max_iters:
                stop_reason = "max_scroll_iterations"
                break
            if time.monotonic() >= deadline:
                stop_reason = "max_duration_seconds"
                break
            prev_scroll_top = scroll_top
            step = max(50, int(client_height * 0.8))
            await self.execute_script(
                "const c=document.querySelector(arguments[0]);if(c){c.scrollTop+=arguments[1];}",
                [container_selector, step],
            )

        identity_reliable = (
            bool(collected)
            and not any_missing_or_mixed_stable_id
            and all(entry.get("stable_id") is not None for entry in collected.values())
        )
        identity_mode = "stable_id" if identity_reliable else "heuristic_text"
        reliability_warning = (
            None
            if identity_reliable
            else (
                "Stable row identifiers missing or mixed; heuristic normalized-text "
                "fingerprinting is unreliable for identical rows under DOM recycling "
                "and unsupported for nested/in-frame/in-shadow scroll containers."
            )
        )
        rows_out = list(collected.values())
        if not identity_reliable:
            for row_entry in rows_out:
                row_entry["identity_mode"] = "heuristic_text"
                row_entry["identity_reliable"] = False
                row_entry["reliability_warning"] = reliability_warning

        self.last_virtualized_discovery = {
            "container_selector": container_selector,
            "row_count": len(rows_out),
            "stop_reason": stop_reason,
            "identity_mode": identity_mode,
            "identity_reliable": identity_reliable,
            "scope_limitation": (
                "Top-level document only; identical rows under DOM recycling and "
                "nested/in-frame/in-shadow scroll containers are unsupported or unreliable."
            ),
            "reliability_warning": reliability_warning,
        }
        return rows_out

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
        closed_shadow_hosts = list(payload.get("closed_shadow_hosts") or [])
        cross_origin_iframes = list(payload.get("cross_origin_iframes") or [])
        virtualized_containers = list(payload.get("virtualized_containers") or [])
        visual_controls = list(payload.get("visual_controls") or [])

        # Driver-level cross-origin iframe inspection (guarded finally default_content)
        if cross_origin_iframes and "frame" in self.tool_schemas:
            for frame_info in cross_origin_iframes[:5]:
                if frame_info.get("inside_shadow"):
                    continue
                frame_chain = list(frame_info.get("context_chain") or [])
                if not frame_chain:
                    continue
                switched = False
                try:
                    for hop in frame_chain:
                        await self.switch_to_frame(hop["strategy"], hop["locator"])
                        switched = True
                    frame_payload = await self.execute_script(script)
                    if isinstance(frame_payload, dict) and isinstance(frame_payload.get("elements"), list):
                        for frame_el in frame_payload["elements"]:
                            if not isinstance(frame_el, dict):
                                continue
                            merged_chain = [*frame_chain, *(frame_el.get("context_chain") or [])]
                            frame_el["context_chain"] = merged_chain
                            frame_el["in_iframe"] = True
                            frame_el["id"] = len(elements)
                            elements.append(frame_el)
                except Exception:
                    pass
                finally:
                    if switched:
                        try:
                            await self.switch_to_default_content()
                        except Exception:
                            pass

        a11y_tree, accessibility_source = await self.read_accessibility_tree()
        if isinstance(a11y_tree, dict) and isinstance(a11y_tree.get("nodes"), list):
            a11y_by_name = {
                (
                    str(node.get("role") or "").lower(),
                    self._normalize_dom_text(node.get("name") or "").lower(),
                ): node
                for node in a11y_tree["nodes"]
                if isinstance(node, dict) and node.get("name")
            }
            for element in elements:
                if not isinstance(element, dict):
                    continue
                key = (
                    str(element.get("role") or "").lower(),
                    self._normalize_dom_text(element.get("accessible_name") or "").lower(),
                )
                matched = a11y_by_name.get(key)
                if matched:
                    if matched.get("expanded") is not None:
                        element["expanded"] = bool(matched["expanded"])
                    if matched.get("selected") is not None:
                        element["selected"] = bool(matched["selected"])

        for element in elements:
            if not isinstance(element, dict):
                continue
            for field in ("accessible_name", "visible_label", "normalized_text"):
                if field in element:
                    element[field] = self._normalize_dom_text(element[field])

        current_url = await self.get_current_url()
        snapshot_id = self.snapshot_manager.create_snapshot(
            elements,
            mutation_version=int(payload.get("mutation_version", 0)),
            current_url=current_url,
            closed_shadow_hosts=closed_shadow_hosts,
            cross_origin_iframes=cross_origin_iframes,
            virtualized_containers=virtualized_containers,
            visual_controls=visual_controls,
            accessibility_source=accessibility_source,
        )
        capability_matrix = {
            name: entry.model_dump()
            for name, entry in BrowserCapabilityMatrix.evaluate(
                accessibility_source=accessibility_source,
                closed_shadow_detected=bool(closed_shadow_hosts),
                live_canvas_visual_verified=False,
                visual_redaction_configured=True,
            ).items()
        }
        result_payload = {
            "snapshot_id": snapshot_id,
            "mutation_version": int(payload.get("mutation_version", 0)),
            "elements": elements,
            "closed_shadow_hosts": closed_shadow_hosts,
            "cross_origin_iframes": cross_origin_iframes,
            "virtualized_containers": virtualized_containers,
            "visual_controls": visual_controls,
            "accessibility_source": accessibility_source,
            "capability_matrix": capability_matrix,
        }
        return snapshot_id, result_payload, {
            "prompt": self.snapshot_manager.format_llm_payload(
                snapshot_id,
                goal="Inspect the current page",
                current_url=await self.get_current_url(),
            )
        }
