import json
import re
from pathlib import Path
from typing import Callable, Iterable, Mapping, Any

from src.models.action_log import LocatorMetadata
from src.models.ir import ContextHop, validate_context_chain_locators


class LocatorValidationError(ValueError):
    pass


class DuplicateLocatorError(LocatorValidationError):
    pass


class DynamicIdRejectedError(LocatorValidationError):
    pass


class StaleElementError(LocatorValidationError):
    pass


class ObstructedElementError(LocatorValidationError):
    pass


class LocatorSemanticMismatchError(LocatorValidationError):
    pass


class LocatorEngine:
    """Rule-based locator construction and browser-state revalidation."""

    def __init__(self, rules_path: str | Path | None = None):
        if rules_path is None:
            rules_path = Path(__file__).resolve().parents[2] / "config" / "locator_rules.json"
        self.rules_path = Path(rules_path)
        rules = json.loads(self.rules_path.read_text(encoding="utf-8"))
        self.priority = list(rules["priority"])
        self.dynamic_id_patterns = [
            re.compile(pattern) for pattern in rules["dynamic_id_regexes"]
        ]
        self.stability_scores = dict(rules["stability_scores"])
        self._extra_dynamic_id_patterns = [
            re.compile(r"^[A-Za-z_-]*(?:[0-9]{6,}|[a-f0-9]{12,})[A-Za-z0-9_-]*$", re.I),
            re.compile(
                r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
                r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
                re.I,
            ),
            re.compile(r"^[A-Za-z0-9_-]*(?:hash|generated|random)[A-Za-z0-9_-]*$", re.I),
        ]

    def is_dynamic_id(self, element_id: str) -> bool:
        if not element_id:
            return False
        return any(pattern.search(element_id) for pattern in (
            *self.dynamic_id_patterns,
            *self._extra_dynamic_id_patterns,
        ))

    def reject_dynamic_id(self, element_id: str) -> None:
        if self.is_dynamic_id(element_id):
            raise DynamicIdRejectedError(
                f"Rejected unstable dynamic id {element_id!r}"
            )

    @staticmethod
    def _xpath_literal(value: str) -> str:
        if "'" not in value:
            return f"'{value}'"
        if '"' not in value:
            return f'"{value}"'
        parts = value.split("'")
        return "concat(" + ", \"'\", ".join(
            f"'{part}'" for part in parts
        ) + ")"

    def build_locator(self, element: Mapping[str, Any]) -> tuple[LocatorMetadata, int]:
        tag = str(element.get("tag", "")).lower()
        role = str(element.get("role", "")).lower()
        accessible_name = str(element.get("accessible_name") or element.get("label") or "")
        input_type = str(element.get("type") or "text").lower()
        input_button = (
            tag == "input"
            and input_type in {"button", "submit", "reset"}
        )

        data_testid = element.get("data-testid")
        if data_testid:
            return LocatorMetadata(
                type="xpath",
                value=f"//*[@data-testid={self._xpath_literal(str(data_testid))}]",
                stability_score="HIGH",
                rule_tier=1,
            ), 1

        data_cy = element.get("data-cy")
        if data_cy:
            return LocatorMetadata(
                type="xpath",
                value=f"//*[@data-cy={self._xpath_literal(str(data_cy))}]",
                stability_score="HIGH",
                rule_tier=2,
            ), 2

        element_id = element.get("id")
        if element_id:
            self.reject_dynamic_id(str(element_id))
            return LocatorMetadata(
                type="xpath",
                value=f"//*[@id={self._xpath_literal(str(element_id))}]",
                stability_score="HIGH",
                rule_tier=3,
            ), 3

        name = element.get("name")
        if role and accessible_name:
            if input_button:
                input_name_match = (
                    f"@aria-label={self._xpath_literal(accessible_name)} "
                    f"or @value={self._xpath_literal(accessible_name)} "
                    f"or @title={self._xpath_literal(accessible_name)}"
                )
                if (
                    input_type == "submit"
                    and accessible_name == "Submit"
                ):
                    input_name_match += (
                        " or (not(@aria-label) and not(@aria-labelledby) "
                        "and not(@value) and not(@title))"
                    )
                elif input_type == "reset" and accessible_name == "Reset":
                    input_name_match += (
                        " or (not(@aria-label) and not(@aria-labelledby) "
                        "and not(@value) and not(@title))"
                    )
                return LocatorMetadata(
                    type="xpath",
                    value=(
                        f"//input[@type={self._xpath_literal(input_type)} "
                        f"and ({input_name_match})]"
                    ),
                    stability_score="MEDIUM",
                    rule_tier=4,
                ), 4
            return LocatorMetadata(
                type="xpath",
                value=(
                    f"//{tag}[@role={self._xpath_literal(role)} "
                    f"and @aria-label={self._xpath_literal(accessible_name)}]"
                ),
                stability_score="MEDIUM",
                rule_tier=4,
            ), 4

        if name:
            return LocatorMetadata(
                type="xpath",
                value=f"//{tag}[@name={self._xpath_literal(str(name))}]",
                stability_score="MEDIUM",
                rule_tier=5,
            ), 5

        label = element.get("visible_label") or element.get("label")
        if label:
            label_match = (
                f"normalize-space(.)={self._xpath_literal(str(label).strip())} "
                f"or @aria-label={self._xpath_literal(str(label).strip())}"
            )
            if input_button:
                label_match += (
                    f" or @value={self._xpath_literal(str(label).strip())}"
                )
            return LocatorMetadata(
                type="xpath",
                value=(
                    f"//{tag}[{label_match}]"
                ),
                stability_score="MEDIUM",
                rule_tier=6,
            ), 6

        placeholder = element.get("placeholder")
        if placeholder:
            return LocatorMetadata(
                type="xpath",
                value=f"//{tag}[@placeholder={self._xpath_literal(str(placeholder))}]",
                stability_score="LOW",
                rule_tier=7,
            ), 7

        normalized_text = element.get("normalized_text") or accessible_name
        if not normalized_text:
            raise LocatorValidationError("Cannot produce a stable locator without a usable semantic label")
        return LocatorMetadata(
            type="xpath",
            value=(
                f"//{tag}[normalize-space(.)="
                f"{self._xpath_literal(str(normalized_text).strip())}]"
            ),
            stability_score="LOW",
            rule_tier=8,
        ), 8

    @staticmethod
    def _css_attr_literal(value: str) -> str:
        escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'

    @staticmethod
    def _css_id_selector(element_id: str) -> str:
        escaped = re.sub(r"([^A-Za-z0-9_-])", r"\\\1", str(element_id))
        return f"#{escaped}"

    def build_css_locator(self, element: Mapping[str, Any]) -> tuple[LocatorMetadata, int]:
        """Build a CSS-only locator (required for Shadow DOM targets)."""
        tag = str(element.get("tag", "")).lower() or "*"
        role = str(element.get("role", "")).lower()
        accessible_name = str(element.get("accessible_name") or element.get("label") or "")

        data_testid = element.get("data-testid")
        if data_testid:
            return LocatorMetadata(
                type="css",
                value=f"[data-testid={self._css_attr_literal(str(data_testid))}]",
                stability_score="HIGH",
                rule_tier=1,
            ), 1

        data_cy = element.get("data-cy")
        if data_cy:
            return LocatorMetadata(
                type="css",
                value=f"[data-cy={self._css_attr_literal(str(data_cy))}]",
                stability_score="HIGH",
                rule_tier=2,
            ), 2

        element_id = element.get("id")
        if element_id:
            self.reject_dynamic_id(str(element_id))
            return LocatorMetadata(
                type="css",
                value=self._css_id_selector(str(element_id)),
                stability_score="HIGH",
                rule_tier=3,
            ), 3

        if role and accessible_name:
            return LocatorMetadata(
                type="css",
                value=(
                    f"{tag}[role={self._css_attr_literal(role)}]"
                    f"[aria-label={self._css_attr_literal(accessible_name)}]"
                ),
                stability_score="MEDIUM",
                rule_tier=4,
            ), 4

        name = element.get("name")
        if name:
            return LocatorMetadata(
                type="css",
                value=f"{tag}[name={self._css_attr_literal(str(name))}]",
                stability_score="MEDIUM",
                rule_tier=5,
            ), 5

        if accessible_name:
            return LocatorMetadata(
                type="css",
                value=f"{tag}[aria-label={self._css_attr_literal(accessible_name)}]",
                stability_score="MEDIUM",
                rule_tier=6,
            ), 6

        placeholder = element.get("placeholder")
        if placeholder:
            return LocatorMetadata(
                type="css",
                value=f"{tag}[placeholder={self._css_attr_literal(str(placeholder))}]",
                stability_score="LOW",
                rule_tier=7,
            ), 7

        raise LocatorValidationError(
            "Cannot produce a CSS-only shadow locator without a stable attribute or accessible name"
        )

    @staticmethod
    def validate_context_chain(
        context_chain: Iterable[ContextHop | Mapping[str, Any]],
        target_locator: LocatorMetadata,
    ) -> list[ContextHop]:
        hops = [
            hop if isinstance(hop, ContextHop) else ContextHop.model_validate(hop)
            for hop in context_chain
        ]
        try:
            validate_context_chain_locators(hops, target_locator.type)
        except ValueError as exc:
            raise LocatorValidationError(str(exc)) from exc
        return hops

    def validate_unique(
        self,
        locator: LocatorMetadata,
        count: int,
    ) -> None:
        if count != 1:
            raise LocatorValidationError(
                f"Locator must match exactly one element; count == {count}"
            )

    def reject_duplicate_locators(
        self,
        elements: Iterable[Mapping[str, Any]],
    ) -> list[LocatorMetadata]:
        seen: dict[tuple[str, str], int] = {}
        locators: list[LocatorMetadata] = []
        for index, element in enumerate(elements):
            locator, _ = self.build_locator(element)
            key = (locator.type, locator.value)
            if key in seen:
                raise DuplicateLocatorError(
                    f"Duplicate locator for elements {seen[key]} and {index}: "
                    f"{locator.value}"
                )
            seen[key] = index
            locators.append(locator)
        return locators

    def validate_semantic_context(
        self,
        expected: Mapping[str, Any],
        actual: Mapping[str, Any],
    ) -> None:
        fields = (
            ("tag", "tag"),
            ("role", "role"),
            ("accessible_name", "accessible_name"),
            ("context_container", "context_container"),
        )
        for expected_key, actual_key in fields:
            expected_value = expected.get(expected_key)
            normalized_expected = re.sub(
                r"\s+",
                " ",
                str(expected_value or ""),
            ).strip().lower()
            if not normalized_expected:
                continue
            actual_value = actual.get(actual_key)
            normalized_actual = re.sub(
                r"\s+",
                " ",
                str(actual_value or ""),
            ).strip().lower()
            if normalized_actual != normalized_expected:
                raise LocatorSemanticMismatchError(
                    f"Semantic mismatch for {expected_key}: "
                    f"expected {expected_value!r}, got {actual_value!r}"
                )

    def revalidate(
        self,
        locator: LocatorMetadata,
        live_state: Mapping[str, Any],
        expected_semantics: Mapping[str, Any] | None = None,
        context_chain: Iterable[ContextHop | Mapping[str, Any]] | None = None,
    ) -> bool:
        if context_chain:
            self.validate_context_chain(context_chain, locator)
        if not live_state:
            raise StaleElementError("Element is no longer present")
        if live_state.get("context_valid") is False:
            raise StaleElementError(
                str(live_state.get("context_error") or "Nested context hop is unavailable")
            )

        count = live_state.get("count")
        if count is None:
            raise LocatorValidationError("Live element count is required")
        count = int(count)
        if count == 0:
            raise StaleElementError("Element is no longer present")
        self.validate_unique(locator, count)

        if not live_state.get("visible", False):
            raise StaleElementError("Element is not visible")
        if not live_state.get("enabled", False):
            raise StaleElementError("Element is disabled")
        if live_state.get("obstructed", False):
            raise ObstructedElementError(
                live_state.get("obstruction_reason") or "Element click point is obstructed"
            )
        if not live_state.get("unobstructed", True):
            raise ObstructedElementError(
                live_state.get("obstruction_reason")
                or "Element click point is obstructed"
            )
        if expected_semantics is not None:
            self.validate_semantic_context(expected_semantics, live_state)
        return True
