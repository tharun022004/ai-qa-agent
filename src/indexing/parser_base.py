from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol


LayoutRole = Literal["pom_page", "locator_constants", "utility", "test_flow", "other"]
ParseStatus = Literal["ok", "partial_error", "error"]


@dataclass(frozen=True)
class ParsedParameter:
    type_name: str
    name: str


@dataclass(frozen=True)
class ParsedLocator:
    class_name: str
    field_name: str
    strategy: str
    locator_value: str
    source_kind: str  # "@FindBy" | "By.*" | "StringConstant"
    line_number: int
    is_parameterized: bool = False
    parameter_count: int = 0
    constant_ref: str | None = None
    resolved_from_constant: str | None = None


@dataclass(frozen=True)
class ParsedRelation:
    source_class: str
    relation_type: str  # extends | implements | imports | composes | calls | navigates_to | uses_locator
    target_symbol: str
    source_method: str | None = None
    target_file_hint: str | None = None


@dataclass(frozen=True)
class ParsedMethod:
    class_name: str
    flow_id: str
    method_name: str
    signature: str
    return_type: str
    parameters: tuple[ParsedParameter, ...] = ()
    purpose: str = ""
    preconditions: tuple[str, ...] = ()
    postconditions: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    side_effects: tuple[str, ...] = ()
    required_auth_state: str = ""
    navigates_to: str | None = None
    route_hints: tuple[str, ...] = ()
    start_line: int = 1
    end_line: int = 1


@dataclass(frozen=True)
class ParsedClass:
    class_name: str
    fqcn: str
    kind: Literal["class", "interface", "enum"] = "class"
    superclass: str | None = None
    interfaces: tuple[str, ...] = ()
    imports: tuple[str, ...] = ()
    composed_types: tuple[str, ...] = ()
    is_page_object: bool = False
    is_component: bool = False
    is_test_class: bool = False
    start_line: int = 1
    end_line: int = 1


@dataclass
class ParsedFileResult:
    rel_path: str
    sha256: str
    package_name: str = ""
    layout_role: LayoutRole = "other"
    parse_status: ParseStatus = "ok"
    error_message: str | None = None
    classes: list[ParsedClass] = field(default_factory=list)
    methods: list[ParsedMethod] = field(default_factory=list)
    locators: list[ParsedLocator] = field(default_factory=list)
    relations: list[ParsedRelation] = field(default_factory=list)
    constants: dict[str, tuple[str, str, int, bool, int]] = field(default_factory=dict)
    # constants maps "ClassName.CONST_NAME" -> (strategy, value, line_number, is_param, param_count)


class LanguageParser(Protocol):
    """Pluggable source parser interface for repository indexing."""

    parser_version: str

    def supports_file(self, rel_path: str) -> bool: ...

    def parse_file(
        self,
        rel_path: str,
        source_bytes: bytes,
        sha256: str,
    ) -> ParsedFileResult: ...
