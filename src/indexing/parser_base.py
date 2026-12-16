from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Literal, Protocol


LayoutRole = Literal["pom_page", "locator_constants", "utility", "test_flow", "other"]
ParseStatus = Literal["ok", "partial_error", "error"]
LocatorGroupKind = Literal["single", "find_bys", "find_all"]

_STANDARD_MAIN_ROOTS = ("/src/main/java", "/src/main/kotlin")
_STANDARD_TEST_ROOTS = ("/src/test/java", "/src/test/kotlin")
_SINGLE_MODULE_UNPREFIXED_ROOTS = frozenset({"", "src", "src/main/java", "src/main/kotlin"})
_TOP_LEVEL_PACKAGE_DOMAINS = frozenset({"com", "org", "net", "io", "edu", "gov", "dev", "app"})


def derive_module_and_source_root(rel_path: str, package_name: str = "") -> tuple[str, str, str]:
    """Derive deterministic `(module_root, source_root, flow_scope)` from a repo-relative path.

    - `module_root` is empty (`""`) for single-module root trees and holds the module
      path prefix (e.g. `"module-a"` or `"services/billing"`) for multi-module/sub-root trees.
    - `source_root` identifies the Java source root (e.g. `"module-a/src/main/java"` or `"src/test/java"`).
    - `flow_scope` is `""` only for standard single-module main/flat roots (`""`, `"src"`,
      `"src/main/java"`, `"src/main/kotlin"`); otherwise it equals `module_root` when the
      source root is that module's primary root, or `source_root` for secondary/distinct
      source roots (such as `"src/test/java"` or `"module-a/src/test/java"`).
    """
    norm = rel_path.replace("\\", "/").lstrip("/")
    dir_posix = PurePosixPath(norm).parent.as_posix()
    if dir_posix == ".":
        dir_posix = ""

    module_root = ""
    source_root = ""

    padded = f"/{dir_posix}/" if dir_posix else "/"
    matched_marker = False
    for marker in (*_STANDARD_MAIN_ROOTS, *_STANDARD_TEST_ROOTS):
        probe = f"{marker}/"
        idx = padded.find(probe)
        if idx != -1:
            prefix = padded[:idx].strip("/")
            module_root = prefix
            marker_clean = marker.strip("/")
            source_root = f"{prefix}/{marker_clean}" if prefix else marker_clean
            matched_marker = True
            break

    if not matched_marker:
        pkg_parts = tuple(p for p in (package_name or "").strip().split(".") if p)
        dir_parts = tuple(p for p in dir_posix.split("/") if p)
        if pkg_parts and len(dir_parts) >= len(pkg_parts) and dir_parts[-len(pkg_parts):] == pkg_parts:
            root_parts = dir_parts[: -len(pkg_parts)]
            if root_parts and root_parts[-1] == "src":
                module_root = "/".join(root_parts[:-1])
                source_root = "/".join(root_parts)
            else:
                source_root = "/".join(root_parts)
                module_root = source_root
        elif pkg_parts and len(dir_parts) >= len(pkg_parts) and dir_parts[: len(pkg_parts)] == pkg_parts:
            # Package directory starts directly beneath repository root
            module_root = ""
            source_root = ""
        elif dir_parts and "src" in dir_parts:
            src_idx = dir_parts.index("src")
            module_root = "/".join(dir_parts[:src_idx])
            source_root = "/".join(dir_parts[: src_idx + 1])
        elif len(dir_parts) >= 2 and dir_parts[0] in _TOP_LEVEL_PACKAGE_DOMAINS:
            # Root-level reverse-DNS package tree even when package_name is unavailable (e.g. error file)
            module_root = ""
            source_root = ""
        else:
            source_root = dir_posix
            module_root = dir_posix

    if not module_root and source_root in _SINGLE_MODULE_UNPREFIXED_ROOTS:
        flow_scope = ""
    elif module_root and source_root in {module_root, f"{module_root}/src", f"{module_root}/src/main/java", f"{module_root}/src/main/kotlin"}:
        flow_scope = module_root
    else:
        flow_scope = source_root or module_root

    return module_root, source_root, flow_scope


def format_flow_id(flow_scope: str, fqcn: str, method_name: str, param_types: str) -> str:
    """Format deterministic repository-level flow identity."""
    base = f"{fqcn}.{method_name}({param_types})"
    return f"{flow_scope}::{base}" if flow_scope else base


@dataclass(frozen=True)
class ParsedParameter:
    type_name: str
    name: str


@dataclass(frozen=True)
class ParsedLocator:
    class_name: str
    class_fqcn: str
    field_name: str
    strategy: str
    locator_value: str
    source_kind: str  # "@FindBy" | "@FindBys" | "@FindAll" | "By.*" | "StringConstant"
    line_number: int
    raw_expression: str = ""
    is_parameterized: bool = False
    parameter_count: int = 0
    constant_ref: str | None = None
    resolved_from_constant: str | None = None
    group_kind: LocatorGroupKind = "single"
    group_id: str | None = None
    group_index: int = 0


@dataclass(frozen=True)
class ParsedRelation:
    source_class: str
    source_fqcn: str
    relation_type: str  # extends | implements | imports | composes | calls | navigates_to | uses_locator
    target_symbol: str
    source_method: str | None = None
    target_file_hint: str | None = None
    receiver_type: str | None = None
    arg_count: int | None = None


@dataclass(frozen=True)
class ParsedMethod:
    class_name: str
    class_fqcn: str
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
    module_root: str = ""
    source_root: str = ""
    layout_role: LayoutRole = "other"
    parse_status: ParseStatus = "ok"
    error_message: str | None = None
    classes: list[ParsedClass] = field(default_factory=list)
    methods: list[ParsedMethod] = field(default_factory=list)
    locators: list[ParsedLocator] = field(default_factory=list)
    relations: list[ParsedRelation] = field(default_factory=list)
    constants: dict[str, tuple[str, str, int, bool, int, str]] = field(default_factory=dict)
    # constants maps "fqcn.CONST_NAME" -> (strategy, value, line_number, is_param, param_count, class_fqcn)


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
