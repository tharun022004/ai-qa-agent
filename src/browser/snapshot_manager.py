from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from src.models.action_log import LocatorMetadata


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
    ) -> str:
        self._counter += 1
        snapshot_id = f"page_{self._counter:03d}"
        mapping: dict[int, dict[str, Any]] = {}

        for element_id, element in enumerate(elements):
            metadata = element.get("_locator")
            if isinstance(metadata, LocatorMetadata):
                locator = metadata
            elif metadata is not None:
                locator = LocatorMetadata.model_validate(metadata)
            else:
                locator = LocatorMetadata(
                    type="xpath",
                    value=str(element.get("locator") or element.get("value") or "//*"),
                    stability_score=str(element.get("stability_score") or "LOW"),
                    rule_tier=int(element.get("rule_tier") or 8),
                )

            mapping[element_id] = {
                "locator": locator,
                "tag": str(element.get("tag", "")).lower(),
                "label": str(
                    element.get("visible_label")
                    or element.get("accessible_name")
                    or element.get("label")
                    or ""
                ).strip(),
                "role": str(element.get("role", "")).lower(),
                "accessible_name": str(element.get("accessible_name", "")).strip(),
                "context_container": str(element.get("context_container", "")).strip(),
            }

        self._snapshots[snapshot_id] = {
            "mapping": mapping,
            "mutation_version": mutation_version,
            "valid": True,
            "invalidated_reason": None,
            "current_url": current_url,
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

    def format_llm_payload(
        self,
        snapshot_id: str,
        goal: str,
        current_url: str,
        history_summary: str = "",
    ) -> str:
        snapshot = self.get_snapshot(snapshot_id)
        lines = [
            f"SNAPSHOT_ID: {snapshot_id}",
            f"CURRENT_URL: {current_url}",
            f"GOAL: {goal}",
            "HISTORY_SUMMARY:",
        ]
        if history_summary:
            lines.append(history_summary)

        lines.extend([
            "<<<UNTRUSTED_PAGE_ELEMENTS_START>>>",
        ])
        for element_id in sorted(snapshot["mapping"]):
            record = snapshot["mapping"][element_id]
            tag = record["tag"] or "element"
            label = record["label"].replace("|", " ").replace("\n", " ").strip()
            lines.append(f"{element_id}|{tag}|{label}")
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
