from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from src.models.action_log import LocatorMetadata
from src.models.ir import ContextHop, validate_context_chain_locators

DEFAULT_LLM_ELEMENT_ROWS = 90
RETRY_LLM_ELEMENT_ROWS = 150
MAX_LLM_ELEMENT_ROWS = DEFAULT_LLM_ELEMENT_ROWS
LANDMARKS = {"header", "nav", "main", "sidebar", "footer"}
LANDMARK_PRIORITY = {
    "header": 0,
    "nav": 0,
    "main": 0,
    "sidebar": 0,
    "": 0,
    "footer": 1,
}


class SnapshotError(RuntimeError):
    pass


class InvalidSnapshotIdError(SnapshotError):
    pass


class InvalidatedSnapshotError(SnapshotError):
    pass


class StaleSnapshotError(SnapshotError):
    pass


class SnapshotManager:
    """In-memory versioned snapshots with XPath-masked LLM payloads."""

    def __init__(self) -> None:
        self._snapshots: dict[str, dict[str, Any]] = {}
        self._counter = 0

    def create_snapshot(
        self,
        elements: Iterable[Mapping[str, Any]],
        mutation_version: int = 0,
        current_url: str = "",
        *,
        closed_shadow_hosts: Iterable[Mapping[str, Any]] | None = None,
        cross_origin_iframes: Iterable[Mapping[str, Any]] | None = None,
        virtualized_containers: Iterable[Mapping[str, Any]] | None = None,
        visual_controls: Iterable[Mapping[str, Any]] | None = None,
        accessibility_source: str = "js_fallback",
    ) -> str:
        self._counter += 1
        snapshot_id = f"page_{self._counter:03d}"
        mapping: dict[int, dict[str, Any]] = {}

        for element_id, element in enumerate(elements):
            raw_chain = element.get("context_chain") or []
            context_chain = [
                hop if isinstance(hop, ContextHop) else ContextHop.model_validate(hop)
                for hop in raw_chain
            ]
            metadata = element.get("_locator")
            if isinstance(metadata, LocatorMetadata):
                locator = metadata
            elif metadata is not None:
                locator = LocatorMetadata.model_validate(metadata)
            else:
                locator_type = str(element.get("locator_type") or "xpath").lower()
                if locator_type not in {"xpath", "css", "id", "name"}:
                    locator_type = "xpath"
                locator = LocatorMetadata(
                    type=locator_type,
                    value=str(element.get("locator") or element.get("value") or "//*"),
                    stability_score=str(element.get("stability_score") or "LOW"),
                    rule_tier=int(element.get("rule_tier") or 8),
                )
            validate_context_chain_locators(context_chain, locator.type)

            in_shadow = bool(
                element.get("in_shadow")
                or any(hop.type == "shadow" for hop in context_chain)
            )
            in_iframe = bool(
                element.get("in_iframe")
                or any(hop.type == "iframe" for hop in context_chain)
            )

            mapping[element_id] = {
                "locator": locator,
                "context_chain": [hop.model_dump() for hop in context_chain],
                "tag": str(element.get("tag", "")).lower(),
                "type": str(element.get("type", "") or "").lower(),
                "label": re.sub(r"\s+", " ", str(
                    element.get("visible_label")
                    or element.get("accessible_name")
                    or element.get("label")
                    or ""
                )).strip(),
                "role": str(element.get("role", "")).lower(),
                "accessible_name": re.sub(
                    r"\s+",
                    " ",
                    str(element.get("accessible_name", "")),
                ).strip(),
                "context_container": str(element.get("context_container", "")).strip(),
                "item_context": re.sub(
                    r"\s+",
                    " ",
                    str(element.get("item_context", "")),
                ).strip(),
                "normalized_text": re.sub(
                    r"\s+",
                    " ",
                    str(element.get("normalized_text") or ""),
                ).strip(),
                "landmark": str(element.get("landmark", "")).strip().lower(),
                "match_count": int(element.get("match_count", 0) or 0),
                "href": element.get("href"),
                "checked": bool(element.get("checked", False)),
                "selected": bool(element.get("selected", False)),
                "expanded": bool(
                    element.get("expanded", False)
                    or str(element.get("aria_expanded") or "").lower() == "true"
                ),
                "in_modal": bool(element.get("in_modal", False)),
                "required": bool(element.get("required", False)),
                "disabled": bool(element.get("disabled", False)),
                "in_shadow": in_shadow,
                "in_iframe": in_iframe,
                "aria_controls": element.get("aria_controls"),
                "aria_activedescendant": element.get("aria_activedescendant"),
            }

        self._snapshots[snapshot_id] = {
            "mapping": mapping,
            "mutation_version": mutation_version,
            "valid": True,
            "invalidated_reason": None,
            "current_url": current_url,
            "has_active_modal": any(record["in_modal"] for record in mapping.values()),
            "closed_shadow_hosts": [dict(item) for item in (closed_shadow_hosts or [])],
            "cross_origin_iframes": [dict(item) for item in (cross_origin_iframes or [])],
            "virtualized_containers": [dict(item) for item in (virtualized_containers or [])],
            "visual_controls": [dict(item) for item in (visual_controls or [])],
            "accessibility_source": accessibility_source,
        }
        return snapshot_id

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        self._validate_snapshot_id(snapshot_id)
        snapshot = self._snapshots[snapshot_id]
        if not snapshot["valid"]:
            raise InvalidatedSnapshotError(
                f"Snapshot {snapshot_id} was invalidated: "
                f"{snapshot['invalidated_reason']}"
            )
        return snapshot

    def lookup(
        self,
        snapshot_id: str,
        element_id: int,
    ) -> LocatorMetadata:
        snapshot = self.get_snapshot(snapshot_id)
        mapping = snapshot["mapping"]
        if element_id not in mapping:
            raise StaleSnapshotError(
                f"Element id {element_id} is stale or not present in {snapshot_id}"
            )
        return mapping[element_id]["locator"]

    def get_element_metadata(
        self,
        snapshot_id: str,
        element_id: int,
    ) -> dict[str, Any]:
        snapshot = self.get_snapshot(snapshot_id)
        mapping = snapshot["mapping"]
        if element_id not in mapping:
            raise StaleSnapshotError(
                f"Element id {element_id} is stale or not present in {snapshot_id}"
            )
        return dict(mapping[element_id])

    def find_matching_element_id(
        self,
        snapshot_id: str,
        original_metadata: Mapping[str, Any],
    ) -> int | None:
        snapshot = self.get_snapshot(snapshot_id)
        mapping = snapshot["mapping"]
        original_locator = original_metadata.get("locator")
        if isinstance(original_locator, LocatorMetadata):
            locator_value = original_locator.value
        elif isinstance(original_locator, Mapping):
            locator_value = original_locator.get("value")
        else:
            locator_value = None

        original_chain = tuple(
            (hop.get("type"), hop.get("strategy"), hop.get("locator"))
            if isinstance(hop, Mapping)
            else (hop.type, hop.strategy, hop.locator)
            for hop in (original_metadata.get("context_chain") or [])
        )

        def record_chain(record: Mapping[str, Any]) -> tuple[tuple[Any, Any, Any], ...]:
            return tuple(
                (hop.get("type"), hop.get("strategy"), hop.get("locator"))
                if isinstance(hop, Mapping)
                else (hop.type, hop.strategy, hop.locator)
                for hop in (record.get("context_chain") or [])
            )

        if locator_value is not None:
            locator_matches = [
                element_id
                for element_id, record in mapping.items()
                if record["locator"].value == locator_value
                and record_chain(record) == original_chain
            ]
            if len(locator_matches) == 1:
                return locator_matches[0]

        identity_fields = (
            "tag",
            "role",
            "accessible_name",
            "item_context",
            "context_container",
        )
        original_identity = tuple(
            str(original_metadata.get(field, "")).strip()
            for field in identity_fields
        )
        identity_matches = [
            element_id
            for element_id, record in mapping.items()
            if tuple(str(record.get(field, "")).strip() for field in identity_fields)
            == original_identity
            and record_chain(record) == original_chain
        ]
        if len(identity_matches) == 1:
            return identity_matches[0]
        return None

    def invalidate_snapshot(self, snapshot_id: str, reason: str) -> None:
        self._validate_snapshot_id(snapshot_id)
        snapshot = self._snapshots[snapshot_id]
        snapshot["valid"] = False
        snapshot["invalidated_reason"] = reason

    def invalidate_all(self, reason: str) -> None:
        for snapshot in self._snapshots.values():
            if snapshot["valid"]:
                snapshot["valid"] = False
                snapshot["invalidated_reason"] = reason

    def invalidate_on_navigation(self, snapshot_id: str | None = None) -> None:
        if snapshot_id is None:
            self.invalidate_all("navigation")
        else:
            self.invalidate_snapshot(snapshot_id, "navigation")

    def observe_mutation(
        self,
        snapshot_id: str,
        mutation_version: int,
        significant: bool = True,
    ) -> bool:
        snapshot = self.get_snapshot(snapshot_id)
        if significant and mutation_version != snapshot["mutation_version"]:
            snapshot["mutation_version"] = mutation_version
            snapshot["valid"] = False
            snapshot["invalidated_reason"] = "significant DOM mutation"
            return False
        if mutation_version != snapshot["mutation_version"]:
            snapshot["mutation_version"] = mutation_version
        return snapshot["valid"]

    @staticmethod
    def _sanitize_prompt_url(url: str) -> str:
        try:
            parsed = urlsplit(url)
            hostname = parsed.hostname
            port = parsed.port
            if not parsed.scheme or not hostname:
                return "[REDACTED_URL]"
            if ":" in hostname:
                hostname = f"[{hostname}]"
            netloc = hostname.lower()
            if port is not None:
                netloc = f"{netloc}:{port}"
            query_parts = []
            for parameter in parsed.query.split("&"):
                if not parameter:
                    continue
                key = parameter.partition("=")[0]
                query_parts.append(f"{quote(key, safe='')}=[REDACTED]")
            return urlunsplit((
                parsed.scheme,
                netloc,
                parsed.path,
                "&".join(query_parts),
                "",
            ))
        except ValueError:
            return "[REDACTED_URL]"

    @staticmethod
    def _state_flags(record: Mapping[str, Any]) -> list[str]:
        flag_map = (
            ("checked", "checked"),
            ("selected", "selected"),
            ("expanded", "expanded"),
            ("in_modal", "in-modal"),
            ("required", "required"),
            ("disabled", "disabled"),
            ("in_shadow", "in-shadow"),
            ("in_iframe", "in-iframe"),
        )
        return [label for key, label in flag_map if record.get(key)]

    def format_llm_payload(
        self,
        snapshot_id: str,
        goal: str,
        current_url: str,
        history_summary: str = "",
        *,
        max_rows: int | None = None,
        retry_turn: bool = False,
    ) -> str:
        snapshot = self.get_snapshot(snapshot_id)
        safe_current_url = self._sanitize_prompt_url(current_url)
        lines = [
            f"SNAPSHOT_ID: {snapshot_id}",
            f"CURRENT_URL: {safe_current_url}",
            f"GOAL: {goal}",
            "HISTORY_SUMMARY:",
        ]
        if history_summary:
            lines.append(history_summary)

        row_limit = (
            max_rows
            if max_rows is not None
            else (RETRY_LLM_ELEMENT_ROWS if retry_turn else DEFAULT_LLM_ELEMENT_ROWS)
        )
        modal_scoped = bool(snapshot.get("has_active_modal")) and not retry_turn
        if modal_scoped:
            lines.append("MODAL_SCOPE: active_dialog_only")

        label_counts = Counter(
            (
                record["tag"] or "element",
                record["label"].lower(),
            )
            for record in snapshot["mapping"].values()
        )
        entries: list[dict[str, Any]] = []
        seen_elements: set[tuple[str, str, str, str, str, bool, str]] = set()
        goal_terms = set(re.findall(r"[a-z0-9]+", goal.lower()))
        goal_terms.update({
            "searching": "search",
            "searched": "search",
            "typing": "type",
            "typed": "type",
            "filling": "fill",
            "filled": "fill",
            "submitting": "submit",
            "submitted": "submit",
        }[term] for term in tuple(goal_terms) if term in {
            "searching", "searched", "typing", "typed",
            "filling", "filled", "submitting", "submitted",
        })
        form_workflow = bool(re.search(
            r"\b(type|typing|fill|filling|search|searching|submit|submitting|enter)\b",
            goal.lower(),
        ))
        for element_id in sorted(snapshot["mapping"]):
            record = snapshot["mapping"][element_id]
            if modal_scoped and not record.get("in_modal"):
                continue
            tag = record["tag"] or "element"
            locator_value = record["locator"].value
            identity = (
                locator_value,
                tag,
                record["label"],
                record["item_context"],
                record["landmark"],
                bool(record.get("in_modal")),
                str(record.get("context_chain") or []),
            )
            if identity in seen_elements:
                continue
            seen_elements.add(identity)
            label = (
                record["label"]
                .replace("|", " ")
                .replace("\r", " ")
                .replace("\n", " ")
                .strip()
            )
            item_context = (
                record["item_context"]
                .replace("|", " ")
                .replace("\r", " ")
                .replace("\n", " ")
                .strip()
            )
            item_context = item_context[:60]
            normalized_text = (
                record["normalized_text"]
                .replace("|", " ")
                .replace("\r", " ")
                .replace("\n", " ")
                .strip()
            )
            if normalized_text and normalized_text != record["label"]:
                visible_text = normalized_text[:80]
                label = (
                    f"{label} (visible text: {visible_text})"
                    if label
                    else visible_text
                )
            if (
                item_context
                and item_context != record["label"]
                and (
                    label_counts[(tag, record["label"].lower())] > 1
                    or not record["label"]
                )
            ):
                if label:
                    label = f"{label} ({item_context})"
                else:
                    label = item_context
            landmark = record["landmark"] if record["landmark"] in LANDMARKS else ""
            if landmark:
                label = f"{label} [{landmark}]" if label else f"[{landmark}]"
            label = label[:160]
            state_flags = self._state_flags(record)
            row_line = (
                f"{element_id}|{tag}|{label}|[{','.join(state_flags)}]"
                if state_flags
                else f"{element_id}|{tag}|{label}"
            )
            searchable_text = " ".join((
                tag,
                label,
                record["accessible_name"],
                record["item_context"],
                record["normalized_text"],
            )).lower()
            entries.append({
                "element_id": element_id,
                "landmark": landmark,
                "line": row_line,
                "relevance": sum(term in searchable_text for term in goal_terms),
                "form_priority": int(
                    form_workflow
                    and tag in {"input", "textarea", "select", "button"}
                    and sum(term in searchable_text for term in goal_terms) > 0
                ),
            })

        selected_ids: set[int] = set()
        for landmark in ("header", "nav", "main", "sidebar", "footer"):
            landmark_entries = [
                entry for entry in entries if entry["landmark"] == landmark
            ]
            if landmark_entries:
                best = max(
                    landmark_entries,
                    key=lambda entry: (entry["relevance"], -entry["element_id"]),
                )
                if len(selected_ids) < row_limit:
                    selected_ids.add(best["element_id"])

        ranked_entries = sorted(
            entries,
            key=lambda entry: (
                -entry["form_priority"],
                -entry["relevance"],
                LANDMARK_PRIORITY.get(entry["landmark"], 0),
                entry["element_id"],
            ),
        )
        for entry in ranked_entries:
            if len(selected_ids) >= row_limit:
                break
            selected_ids.add(entry["element_id"])

        selected_entries = [
            entry for entry in entries if entry["element_id"] in selected_ids
        ]
        omitted_records = [
            record
            for element_id, record in snapshot["mapping"].items()
            if element_id not in selected_ids
        ]
        omitted_count = len(omitted_records)
        if omitted_count:
            landmark_counts = Counter(
                (record["landmark"] if record["landmark"] in LANDMARKS else "other")
                for record in omitted_records
            )
            landmark_summary = ", ".join(
                f"{name}={count}"
                for name, count in sorted(landmark_counts.items())
            )
            lines.append(
                f"ELEMENTS_OMITTED: {omitted_count} (landmarks: {landmark_summary})"
            )
        lines.append("<<<UNTRUSTED_PAGE_ELEMENTS_START>>>")
        lines.extend(entry["line"] for entry in selected_entries)
        lines.append("<<<UNTRUSTED_PAGE_ELEMENTS_END>>>")

        payload = "\n".join(lines)
        if (
            "//*[@".lower() in payload.lower()
            or "normalize-space(".lower() in payload.lower()
            or "<html" in payload.lower()
            or "getpagesource" in payload.lower()
        ):
            raise SnapshotError("LLM payload unexpectedly contains XPath or raw HTML data")
        return payload

    def _validate_snapshot_id(self, snapshot_id: str) -> None:
        if not isinstance(snapshot_id, str) or not snapshot_id.startswith("page_"):
            raise InvalidSnapshotIdError(
                f"Invalid snapshot_id {snapshot_id!r}; expected page_001 format"
            )
        if snapshot_id not in self._snapshots:
            raise InvalidSnapshotIdError(
                f"Unknown or expired snapshot_id {snapshot_id!r}"
            )
