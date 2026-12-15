from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


CapabilityStatus = Literal["supported", "partially_supported", "unsupported"]


class CapabilityEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    capability: str
    status: CapabilityStatus
    boundary: str
    evidence: str


class BrowserCapabilityMatrix:
    """Explicit runtime & compiler discovery capability matrix (Guardrail #3)."""

    @staticmethod
    def evaluate(
        *,
        accessibility_source: str = "js_fallback",
        live_open_shadow_verified: bool = False,
        live_same_origin_iframe_verified: bool = False,
        live_cross_origin_iframe_verified: bool = False,
        live_nested_chain_verified: bool = False,
        live_accessibility_verified: bool = False,
        live_virtualized_verified: bool = False,
        live_canvas_visual_verified: bool = False,
        visual_redaction_configured: bool = True,
        closed_shadow_detected: bool = False,
    ) -> dict[str, CapabilityEntry]:
        return {
            "open_shadow_dom": CapabilityEntry(
                capability="open_shadow_dom",
                status="supported" if live_open_shadow_verified else "partially_supported",
                boundary=(
                    "Sequential CSS-only shadow hops (getShadowRoot / shadowRoot.querySelectorAll); "
                    "XPath inside Shadow DOM is forbidden."
                ),
                evidence=(
                    "Verified in live browser session via CSS shadow traversal"
                    if live_open_shadow_verified
                    else "Implemented in distiller, CSS validator, MCP runtime, and Jinja2 compiler; "
                    "verified with mocked adapters only (unverified in live browser)"
                ),
            ),
            "closed_shadow_dom": CapabilityEntry(
                capability="closed_shadow_dom",
                status="unsupported",
                boundary=(
                    "Closed shadow roots are inaccessible to DOM/WebDriver shadowRoot APIs; "
                    "hosts are heuristically flagged as inaccessible for NEED_HUMAN escalation."
                ),
                evidence=(
                    "Closed/inaccessible shadow host detected during snapshot extraction; traversal unsupported"
                    if closed_shadow_detected
                    else "Traversal unsupported by W3C WebDriver/DOM boundary; never fabricates target locators"
                ),
            ),
            "same_origin_iframe": CapabilityEntry(
                capability="same_origin_iframe",
                status="supported" if live_same_origin_iframe_verified else "partially_supported",
                boundary=(
                    "Same-origin iframe trees traversed via contentDocument at discovery and "
                    "driver switch_to.frame(...) with guaranteed finally default_content() cleanup."
                ),
                evidence=(
                    "Verified in live browser session with frame switching and cleanup"
                    if live_same_origin_iframe_verified
                    else "Implemented across distiller, MCP frame tool, and compiler templates; "
                    "verified with mocked adapters only"
                ),
            ),
            "cross_origin_iframe": CapabilityEntry(
                capability="cross_origin_iframe",
                status="partially_supported",
                boundary=(
                    "Driver-level frame switching and independent per-frame inspection supported "
                    "when iframe is reachable from top/parent frame; cross-origin iframes nested inside "
                    "shadow roots cannot be switched via MCP frame locator strings."
                ),
                evidence=(
                    "Verified cross-origin frame switch in live browser"
                    if live_cross_origin_iframe_verified
                    else "Driver-level frame switch + independent inspection implemented; "
                    "subject to browser cross-origin restrictions and shadow-hosted frame limits"
                ),
            ),
            "nested_iframe_shadow_dom": CapabilityEntry(
                capability="nested_iframe_shadow_dom",
                status="supported" if live_nested_chain_verified else "partially_supported",
                boundary=(
                    "Typed ContextHop chain traversal with current_root tracking (CSS-only for shadow "
                    "hops and shadow-hosted iframe hops) and guaranteed default_content() cleanup."
                ),
                evidence=(
                    "Verified nested iframe + Shadow DOM traversal in live browser"
                    if live_nested_chain_verified
                    else "Implemented with mocked adapter & AST compiler checks; live browser check pending"
                ),
            ),
            "accessibility_inspection": CapabilityEntry(
                capability="accessibility_inspection",
                status="supported" if live_accessibility_verified else "partially_supported",
                boundary=(
                    "Inspects roles, accessible names, and ARIA widget relationships "
                    "(combobox, listbox, option, aria-expanded, aria-controls, aria-activedescendant) "
                    "via accessibility://current resource with deterministic JS fallback."
                ),
                evidence=(
                    f"Active accessibility source: {accessibility_source} (live verified)"
                    if live_accessibility_verified
                    else f"Configured source: {accessibility_source}; verified with mocked adapters only"
                ),
            ),
            "virtualized_tables": CapabilityEntry(
                capability="virtualized_tables",
                status="partially_supported",
                boundary=(
                    "Incremental visible-row discovery bounded by max_rendered_rows, "
                    "max_scroll_iterations, max_duration_seconds, and early stop on zero progress."
                ),
                evidence=(
                    "Verified bounded virtualized scrolling in live browser"
                    if live_virtualized_verified
                    else "Bounded visible-row discovery implemented; off-screen unrendered rows require scrolling"
                ),
            ),
            "canvas_controls": CapabilityEntry(
                capability="canvas_controls",
                status=(
                    "unsupported"
                    if not visual_redaction_configured
                    else (
                        "supported"
                        if live_canvas_visual_verified
                        else "partially_supported"
                    )
                ),
                boundary=(
                    "Gated strictly read-only visual fallback after local fail-closed PNG PII "
                    "redaction; fails closed to NEED_HUMAN if coordinate scaling or region "
                    "extraction cannot be verified or uninspectable surfaces exist."
                ),
                evidence=(
                    "Verified live canvas visual fallback with fail-closed PII redaction"
                    if (live_canvas_visual_verified and visual_redaction_configured)
                    else (
                        "Local fail-closed PII screenshot redactor and read-only vision helper "
                        "implemented; verified via unit mocks only (unverified in live browser)"
                        if visual_redaction_configured
                        else "Visual fallback disabled because fail-closed PII redactor is unavailable"
                    )
                ),
            ),
        }
