from __future__ import annotations

import re
from typing import Any

import tree_sitter_java as tsjava
from tree_sitter import Language, Node, Parser

from src.indexing.parser_base import (
    LayoutRole,
    LocatorGroupKind,
    ParsedClass,
    ParsedFileResult,
    ParsedLocator,
    ParsedMethod,
    ParsedParameter,
    ParsedRelation,
    derive_module_and_source_root,
    format_flow_id,
)


JAVA_LANGUAGE = Language(tsjava.language())

_BY_METHOD_TO_STRATEGY: dict[str, str] = {
    "id": "id",
    "name": "name",
    "cssSelector": "css",
    "xpath": "xpath",
    "className": "className",
    "tagName": "tagName",
    "linkText": "linkText",
    "partialLinkText": "partialLinkText",
}

_FINDBY_ATTR_TO_STRATEGY: dict[str, str] = {
    "id": "id",
    "name": "name",
    "css": "css",
    "xpath": "xpath",
    "className": "className",
    "tagName": "tagName",
    "linkText": "linkText",
    "partialLinkText": "partialLinkText",
}

_HOW_TO_STRATEGY: dict[str, str] = {
    "ID": "id",
    "NAME": "name",
    "CSS": "css",
    "XPATH": "xpath",
    "CLASS_NAME": "className",
    "TAG_NAME": "tagName",
    "LINK_TEXT": "linkText",
    "PARTIAL_LINK_TEXT": "partialLinkText",
}

_NON_COMPONENT_TYPES = {
    "String", "Integer", "Long", "Double", "Float", "Boolean", "Object",
    "int", "long", "double", "float", "boolean", "char", "byte", "short",
    "WebDriver", "WebElement", "By", "JavascriptExecutor", "Actions",
    "WebDriverWait", "Select", "List", "Set", "Map", "Logger", "Pattern",
}

_ROUTE_RE = re.compile(r"^(?:https?://[^\s]+|/[A-Za-z0-9_./{}-]+)$")
_LOCATOR_CONST_NAME_RE = re.compile(
    r"(?:XPATH|CSS|SELECTOR|LOCATOR|BY|ID|NAME|CLASS_NAME|CLASSNAME|TAG_NAME|TAGNAME|LINK_TEXT|LINKTEXT|BTN|INPUT|LINK)$",
    re.I,
)


class TreeSitterJavaParser:
    """AST-based Java source parser using tree-sitter-java."""

    parser_version: str = "tree-sitter-java:0.23.5"

    def __init__(self) -> None:
        self._parser = Parser(JAVA_LANGUAGE)

    @staticmethod
    def supports_file(rel_path: str) -> bool:
        return rel_path.lower().endswith(".java")

    @staticmethod
    def _text(node: Node | None, source: bytes) -> str:
        if node is None:
            return ""
        return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

    @staticmethod
    def _find_syntax_error(root: Node) -> str | None:
        stack = [root]
        while stack:
            node = stack.pop()
            if node.type == "ERROR" or node.is_missing:
                row, col = node.start_point
                kind = "missing token" if node.is_missing else "syntax error"
                return f"{kind} ({node.type}) at line {row + 1}, column {col + 1}"
            stack.extend(reversed(node.children))
        if root.has_error:
            return "syntax error in Java AST"
        return None

    @staticmethod
    def _unquote_string(raw: str) -> str:
        text = raw.strip()
        if text.startswith('"""') and text.endswith('"""') and len(text) >= 6:
            return text[3:-3].strip("\r\n")
        if text.startswith('"') and text.endswith('"') and len(text) >= 2:
            inner = text[1:-1]
            return (
                inner.replace('\\"', '"')
                .replace("\\'", "'")
                .replace("\\n", "\n")
                .replace("\\t", "\t")
                .replace("\\\\", "\\")
            )
        return text

    @staticmethod
    def _infer_constant_strategy(field_name: str, value: str) -> str:
        """Infer Selenium locator strategy from constant name tokens and value syntax."""
        tokens = [
            tok.lower()
            for tok in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?=[A-Z][a-z]|\d|\b)", field_name)
        ]
        joined = "_".join(tokens)
        val = value.strip()

        if "xpath" in tokens:
            return "xpath"
        if "css" in tokens or "selector" in tokens:
            return "css"
        if "partial_link_text" in joined or "partiallinktext" in joined:
            return "partialLinkText"
        if "link_text" in joined or "linktext" in joined:
            return "linkText"
        if "class_name" in joined or "classname" in joined:
            return "className"
        if "tag_name" in joined or "tagname" in joined:
            return "tagName"
        if "id" in tokens:
            return "id"
        if "name" in tokens:
            return "name"

        if val.startswith(("/", "(", ".//")):
            return "xpath"
        if val.startswith(("#", ".", "[")) or "[data-" in val or " > " in val:
            return "css"
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_:-]*", val):
            return "id"
        return "xpath"

    def _extract_string_expr(self, node: Node | None, source: bytes) -> dict[str, Any]:
        """Extract static value, constant reference, or String.format/concat template."""
        if node is None:
            return {"value": "", "is_parameterized": False, "param_count": 0, "const_ref": None}

        if node.type == "string_literal":
            return {
                "value": self._unquote_string(self._text(node, source)),
                "is_parameterized": False,
                "param_count": 0,
                "const_ref": None,
            }

        if node.type == "text_block":
            return {
                "value": self._unquote_string(self._text(node, source)),
                "is_parameterized": False,
                "param_count": 0,
                "const_ref": None,
            }

        if node.type in {"identifier", "field_access", "scoped_identifier"}:
            ref = self._text(node, source).strip()
            return {
                "value": "",
                "is_parameterized": False,
                "param_count": 0,
                "const_ref": ref,
            }

        if node.type == "parenthesized_expression":
            for child in node.children:
                if child.type not in {"(", ")"}:
                    return self._extract_string_expr(child, source)

        if node.type == "method_invocation":
            inv_text = self._text(node, source).strip()
            name_node = node.child_by_field_name("name")
            obj_node = node.child_by_field_name("object")
            args_node = node.child_by_field_name("arguments")
            if (
                self._text(name_node, source) == "format"
                and self._text(obj_node, source) in {"String", "java.lang.String"}
                and args_node is not None
            ):
                arg_exprs = [c for c in args_node.named_children]
                if arg_exprs:
                    tmpl = self._extract_string_expr(arg_exprs[0], source)
                    param_count = max(1, len(arg_exprs) - 1)
                    return {
                        "value": tmpl["value"] or inv_text,
                        "is_parameterized": True,
                        "param_count": param_count,
                        "const_ref": tmpl["const_ref"],
                    }

        if node.type == "binary_expression":
            left = self._extract_string_expr(node.child_by_field_name("left"), source)
            right = self._extract_string_expr(node.child_by_field_name("right"), source)
            if (
                left["const_ref"] is None
                and right["const_ref"] is None
                and not left["is_parameterized"]
                and not right["is_parameterized"]
            ):
                left_node = node.child_by_field_name("left")
                right_node = node.child_by_field_name("right")
                if (
                    left_node is not None
                    and right_node is not None
                    and left_node.type in {"string_literal", "binary_expression"}
                    and right_node.type in {"string_literal", "binary_expression"}
                    and left["value"]
                    and right["value"]
                ):
                    return {
                        "value": left["value"] + right["value"],
                        "is_parameterized": False,
                        "param_count": 0,
                        "const_ref": None,
                    }
            left_part = left["value"] or (f"{{{left['const_ref']}}}" if left["const_ref"] else "{arg}")
            right_part = right["value"] or (f"{{{right['const_ref']}}}" if right["const_ref"] else "{arg}")
            return {
                "value": left_part + right_part,
                "is_parameterized": True,
                "param_count": max(
                    1,
                    left["param_count"]
                    + right["param_count"]
                    + (1 if not left["value"] else 0)
                    + (1 if not right["value"] else 0),
                ),
                "const_ref": None,
            }

        return {
            "value": self._text(node, source).strip(),
            "is_parameterized": False,
            "param_count": 0,
            "const_ref": None,
        }

    def _parse_javadoc(self, comment_text: str) -> dict[str, Any]:
        raw = comment_text.strip()
        if not raw.startswith("/**"):
            return {"purpose": "", "preconditions": (), "postconditions": (), "side_effects": (), "auth": ""}
        body = raw[3:-2] if raw.endswith("*/") else raw[3:]
        prose_lines: list[str] = []
        preconditions: list[str] = []
        postconditions: list[str] = []
        side_effects: list[str] = []
        auth_state = ""

        for raw_line in body.splitlines():
            line = re.sub(r"^\s*\*\s?", "", raw_line).strip()
            if not line:
                continue
            lower = line.lower()
            if lower.startswith("@precondition"):
                preconditions.append(line.split(None, 1)[1].strip() if " " in line else "")
            elif lower.startswith("@postcondition"):
                postconditions.append(line.split(None, 1)[1].strip() if " " in line else "")
            elif lower.startswith("@sideeffect"):
                side_effects.append(line.split(None, 1)[1].strip() if " " in line else "")
            elif lower.startswith("@auth"):
                auth_state = line.split(None, 1)[1].strip() if " " in line else ""
            elif line.startswith("@"):
                continue
            else:
                prose_lines.append(line)

        return {
            "purpose": " ".join(prose_lines)[:400],
            "preconditions": tuple(p for p in preconditions if p),
            "postconditions": tuple(p for p in postconditions if p),
            "side_effects": tuple(s for s in side_effects if s),
            "auth": auth_state,
        }

    @staticmethod
    def _preceding_javadoc(node: Node, source: bytes) -> str:
        prev = node.prev_sibling
        while prev is not None and prev.type == "line_comment":
            prev = prev.prev_sibling
        if prev is not None and prev.type == "block_comment":
            text = source[prev.start_byte:prev.end_byte].decode("utf-8", errors="replace")
            if text.startswith("/**"):
                return text
        return ""

    def _parse_single_findby(
        self,
        ann: Node,
        source: bytes,
        *,
        class_name: str,
        class_fqcn: str,
        field_name: str,
        source_kind: str,
        group_kind: LocatorGroupKind,
        group_id: str | None,
        group_index: int,
    ) -> ParsedLocator | None:
        args_node = ann.child_by_field_name("arguments")
        if args_node is None:
            return None

        kv: dict[str, Node] = {}
        for child in args_node.named_children:
            if child.type == "element_value_pair":
                key_node = child.child_by_field_name("key")
                val_node = child.child_by_field_name("value")
                if key_node is not None and val_node is not None:
                    kv[self._text(key_node, source)] = val_node

        strategy = ""
        expr_node: Node | None = None
        if "how" in kv and "using" in kv:
            how_text = self._text(kv["how"], source).split(".")[-1]
            strategy = _HOW_TO_STRATEGY.get(how_text, how_text.lower())
            expr_node = kv["using"]
        else:
            for attr, mapped in _FINDBY_ATTR_TO_STRATEGY.items():
                if attr in kv:
                    strategy = mapped
                    expr_node = kv[attr]
                    break
        if not strategy or expr_node is None:
            return None

        extracted = self._extract_string_expr(expr_node, source)
        const_ref = extracted["const_ref"]
        raw_expr = self._text(expr_node, source).strip()
        value = extracted["value"] or (const_ref or raw_expr)
        return ParsedLocator(
            class_name=class_name,
            class_fqcn=class_fqcn,
            field_name=field_name,
            strategy=strategy,
            locator_value=value,
            raw_expression=raw_expr if const_ref else value,
            source_kind=source_kind,
            line_number=ann.start_point[0] + 1,
            is_parameterized=bool(extracted["is_parameterized"]),
            parameter_count=int(extracted["param_count"]),
            constant_ref=const_ref,
            group_kind=group_kind,
            group_id=group_id,
            group_index=group_index,
        )

    @staticmethod
    def _collect_nested_findby_nodes(container_ann: Node, source: bytes) -> list[Node]:
        nested: list[Node] = []
        args_node = container_ann.child_by_field_name("arguments")
        if args_node is None:
            return nested
        stack = [args_node]
        while stack:
            node = stack.pop()
            if node.type == "annotation":
                name_node = node.child_by_field_name("name")
                ann_name = source[name_node.start_byte:name_node.end_byte].decode("utf-8", errors="replace").split(".")[-1] if name_node else ""
                if ann_name == "FindBy":
                    nested.append(node)
                    continue
            stack.extend(reversed(node.children))
        return nested

    def _extract_findby_annotations(
        self,
        modifiers_node: Node | None,
        source: bytes,
        class_name: str,
        class_fqcn: str,
        field_name: str,
    ) -> list[ParsedLocator]:
        if modifiers_node is None:
            return []
        locators: list[ParsedLocator] = []
        for child in modifiers_node.named_children:
            if child.type != "annotation":
                continue
            name_node = child.child_by_field_name("name")
            ann_name = self._text(name_node, source).split(".")[-1]
            if ann_name == "FindBy":
                parsed = self._parse_single_findby(
                    child,
                    source,
                    class_name=class_name,
                    class_fqcn=class_fqcn,
                    field_name=field_name,
                    source_kind="@FindBy",
                    group_kind="single",
                    group_id=None,
                    group_index=0,
                )
                if parsed is not None:
                    locators.append(parsed)
            elif ann_name in {"FindBys", "FindAll"}:
                group_kind: LocatorGroupKind = "find_bys" if ann_name == "FindBys" else "find_all"
                source_kind = f"@{ann_name}"
                group_id = f"{class_fqcn}.{field_name}@{child.start_point[0] + 1}:{group_kind}"
                nested = self._collect_nested_findby_nodes(child, source)
                for idx, inner_ann in enumerate(nested):
                    parsed = self._parse_single_findby(
                        inner_ann,
                        source,
                        class_name=class_name,
                        class_fqcn=class_fqcn,
                        field_name=field_name,
                        source_kind=source_kind,
                        group_kind=group_kind,
                        group_id=group_id,
                        group_index=idx,
                    )
                    if parsed is not None:
                        locators.append(parsed)
        return locators

    def _extract_by_invocations(
        self,
        root: Node,
        source: bytes,
        class_name: str,
        class_fqcn: str,
        field_name: str,
    ) -> list[ParsedLocator]:
        found: list[ParsedLocator] = []
        stack = [root]
        while stack:
            node = stack.pop()
            if node.type == "method_invocation":
                obj_node = node.child_by_field_name("object")
                name_node = node.child_by_field_name("name")
                args_node = node.child_by_field_name("arguments")
                obj_text = self._text(obj_node, source)
                method_name = self._text(name_node, source)
                if obj_text in {"By", "org.openqa.selenium.By"} and method_name in _BY_METHOD_TO_STRATEGY:
                    strategy = _BY_METHOD_TO_STRATEGY[method_name]
                    if args_node is not None and args_node.named_children:
                        arg_node = args_node.named_children[0]
                        extracted = self._extract_string_expr(arg_node, source)
                        const_ref = extracted["const_ref"]
                        raw_expr = self._text(arg_node, source).strip()
                        value = extracted["value"] or (const_ref or raw_expr)
                        found.append(
                            ParsedLocator(
                                class_name=class_name,
                                class_fqcn=class_fqcn,
                                field_name=field_name,
                                strategy=strategy,
                                locator_value=value,
                                raw_expression=raw_expr if const_ref else value,
                                source_kind="By.*",
                                line_number=node.start_point[0] + 1,
                                is_parameterized=bool(extracted["is_parameterized"]),
                                parameter_count=int(extracted["param_count"]),
                                constant_ref=const_ref,
                            )
                        )
            stack.extend(reversed(node.children))
        return found

    @staticmethod
    def _clean_type_name(raw_type: str) -> str:
        base = raw_type.strip().split("<", 1)[0].strip()
        if "." in base:
            base = base.rsplit(".", 1)[-1]
        return base

    def _extract_parameters(self, params_node: Node | None, source: bytes) -> tuple[ParsedParameter, ...]:
        if params_node is None:
            return ()
        params: list[ParsedParameter] = []
        for child in params_node.named_children:
            if child.type == "formal_parameter":
                type_node = child.child_by_field_name("type")
                name_node = child.child_by_field_name("name")
                params.append(
                    ParsedParameter(
                        type_name=self._clean_type_name(self._text(type_node, source)) or "Object",
                        name=self._text(name_node, source).strip() or "arg",
                    )
                )
            elif child.type == "spread_parameter":
                type_node = next(
                    (c for c in child.named_children if "type" in c.type or c.type == "identifier"),
                    None,
                )
                decl_node = next(
                    (c for c in child.named_children if c.type == "variable_declarator"),
                    None,
                )
                name_node = decl_node.child_by_field_name("name") if decl_node else None
                params.append(
                    ParsedParameter(
                        type_name=(self._clean_type_name(self._text(type_node, source)) or "Object") + "...",
                        name=self._text(name_node, source).strip() or "args",
                    )
                )
        return tuple(params)

    def _collect_block_signals(
        self,
        body_block: Node | None,
        source: bytes,
        *,
        class_name: str,
        class_fqcn: str,
        source_flow_id: str,
        var_types: dict[str, str],
        relations: list[ParsedRelation],
    ) -> tuple[str | None, list[str]]:
        if body_block is None:
            return None, []

        local_types = dict(var_types)
        navigates_to: str | None = None
        route_hints: list[str] = []

        stack = [body_block]
        while stack:
            bnode = stack.pop()
            if bnode.type == "local_variable_declaration":
                t_node = bnode.child_by_field_name("type")
                vtype = self._clean_type_name(self._text(t_node, source))
                if vtype:
                    for decl in [c for c in bnode.named_children if c.type == "variable_declarator"]:
                        vname = self._text(decl.child_by_field_name("name"), source).strip()
                        if vname:
                            local_types[vname] = vtype
            elif bnode.type == "object_creation_expression":
                created = self._clean_type_name(
                    self._text(bnode.child_by_field_name("type"), source)
                )
                if created and created.endswith(("Page", "View", "Screen")):
                    navigates_to = navigates_to or created
            elif bnode.type == "method_invocation":
                inv_name = self._text(bnode.child_by_field_name("name"), source).strip()
                inv_obj = self._text(bnode.child_by_field_name("object"), source).strip()
                args_node = bnode.child_by_field_name("arguments")
                arg_count = len(args_node.named_children) if args_node is not None else 0
                if inv_name:
                    if not inv_obj or inv_obj == "this":
                        receiver_type: str | None = class_fqcn
                    elif inv_obj in local_types:
                        receiver_type = local_types[inv_obj]
                    elif inv_obj[:1].isupper() and "." not in inv_obj:
                        receiver_type = inv_obj
                    else:
                        receiver_type = None
                    target_sym = f"{inv_obj}.{inv_name}" if inv_obj else inv_name
                    relations.append(
                        ParsedRelation(
                            source_class=class_name,
                            source_fqcn=class_fqcn,
                            source_method=source_flow_id,
                            relation_type="calls",
                            target_symbol=target_sym,
                            receiver_type=receiver_type,
                            arg_count=arg_count,
                        )
                    )
            elif bnode.type == "string_literal":
                lit = self._unquote_string(self._text(bnode, source))
                if _ROUTE_RE.match(lit):
                    route_hints.append(lit)
            stack.extend(reversed(bnode.children))

        if navigates_to:
            relations.append(
                ParsedRelation(
                    source_class=class_name,
                    source_fqcn=class_fqcn,
                    source_method=source_flow_id,
                    relation_type="navigates_to",
                    target_symbol=navigates_to,
                )
            )
        return navigates_to, list(dict.fromkeys(route_hints))

    def _infer_layout_role(
        self,
        rel_path: str,
        classes: list[ParsedClass],
        locators: list[ParsedLocator],
        methods: list[ParsedMethod],
    ) -> LayoutRole:
        if any(c.is_test_class for c in classes):
            return "test_flow"
        if any(c.is_page_object or c.is_component for c in classes):
            return "pom_page"
        if locators and not methods:
            return "locator_constants"
        if methods:
            return "utility"
        if "locator" in rel_path.lower() or "constant" in rel_path.lower():
            return "locator_constants"
        return "other"

    def _parse_type_node(
        self,
        type_node: Node,
        source_bytes: bytes,
        *,
        package_name: str,
        flow_scope: str,
        enclosing_classes: tuple[str, ...],
        imports: list[str],
        classes: list[ParsedClass],
        methods: list[ParsedMethod],
        locators: list[ParsedLocator],
        relations: list[ParsedRelation],
        constants: dict[str, tuple[str, str, int, bool, int, str]],
    ) -> None:
        kind = (
            "interface"
            if type_node.type == "interface_declaration"
            else ("enum" if type_node.type == "enum_declaration" else "class")
        )
        class_name = self._text(type_node.child_by_field_name("name"), source_bytes).strip()
        if not class_name:
            return

        # P2 #6: Preserve enclosing class name(s) in nested/inner class FQNs (com.example.Outer.Inner)
        fqcn_parts = [p for p in (package_name, *enclosing_classes, class_name) if p]
        fqcn = ".".join(fqcn_parts)

        superclass: str | None = None
        super_node = type_node.child_by_field_name("superclass")
        if super_node is not None:
            type_child = next((c for c in super_node.named_children), None)
            superclass = self._clean_type_name(self._text(type_child, source_bytes)) or None
            if superclass:
                relations.append(
                    ParsedRelation(
                        source_class=class_name,
                        source_fqcn=fqcn,
                        relation_type="extends",
                        target_symbol=superclass,
                    )
                )

        interfaces: list[str] = []
        iface_node = type_node.child_by_field_name("interfaces")
        if iface_node is not None:
            type_list = next((c for c in iface_node.named_children if c.type == "type_list"), iface_node)
            for item in type_list.named_children:
                iface_name = self._clean_type_name(self._text(item, source_bytes))
                if iface_name:
                    interfaces.append(iface_name)
                    relations.append(
                        ParsedRelation(
                            source_class=class_name,
                            source_fqcn=fqcn,
                            relation_type="implements",
                            target_symbol=iface_name,
                        )
                    )

        for imp in imports:
            if not imp.startswith(("java.", "javax.", "org.openqa.selenium.", "org.testng.", "org.junit.")):
                relations.append(
                    ParsedRelation(
                        source_class=class_name,
                        source_fqcn=fqcn,
                        relation_type="imports",
                        target_symbol=imp,
                    )
                )

        body_node = type_node.child_by_field_name("body")
        composed_types: list[str] = []
        field_var_types: dict[str, str] = {}
        is_test_class = False
        class_locators_count = 0

        if body_node is not None:
            # First pass over fields to populate field_var_types for receiver resolution
            for member in body_node.named_children:
                if member.type == "field_declaration":
                    type_field = self._clean_type_name(
                        self._text(member.child_by_field_name("type"), source_bytes)
                    )
                    modifiers_node = next(
                        (c for c in member.named_children if c.type == "modifiers"),
                        None,
                    )
                    mod_text = self._text(modifiers_node, source_bytes)
                    is_static_final = "static" in mod_text and "final" in mod_text

                    for decl in [c for c in member.named_children if c.type == "variable_declarator"]:
                        field_name = self._text(decl.child_by_field_name("name"), source_bytes).strip()
                        val_node = decl.child_by_field_name("value")
                        if not field_name:
                            continue
                        if type_field:
                            field_var_types[field_name] = type_field

                        findby_locs = self._extract_findby_annotations(
                            modifiers_node, source_bytes, class_name, fqcn, field_name
                        )
                        locators.extend(findby_locs)
                        class_locators_count += len(findby_locs)

                        by_locs = (
                            self._extract_by_invocations(val_node, source_bytes, class_name, fqcn, field_name)
                            if val_node is not None
                            else []
                        )
                        locators.extend(by_locs)
                        class_locators_count += len(by_locs)
                        for bl in by_locs:
                            if is_static_final:
                                constants[f"{fqcn}.{field_name}"] = (
                                    bl.strategy,
                                    bl.locator_value,
                                    bl.line_number,
                                    bl.is_parameterized,
                                    bl.parameter_count,
                                    fqcn,
                                )

                        if (
                            is_static_final
                            and type_field == "String"
                            and val_node is not None
                            and not by_locs
                        ):
                            extracted = self._extract_string_expr(val_node, source_bytes)
                            str_val = extracted["value"]
                            if str_val:
                                # P2 #4: Infer strategy accurately from constant name/value cues
                                strategy = self._infer_constant_strategy(field_name, str_val)
                                constants[f"{fqcn}.{field_name}"] = (
                                    strategy,
                                    str_val,
                                    member.start_point[0] + 1,
                                    bool(extracted["is_parameterized"]),
                                    int(extracted["param_count"]),
                                    fqcn,
                                )
                                if (
                                    _LOCATOR_CONST_NAME_RE.search(field_name)
                                    or str_val.startswith(("/", "(", ".//", "[data-", "#"))
                                ):
                                    locators.append(
                                        ParsedLocator(
                                            class_name=class_name,
                                            class_fqcn=fqcn,
                                            field_name=field_name,
                                            strategy=strategy,
                                            locator_value=str_val,
                                            raw_expression=str_val,
                                            source_kind="StringConstant",
                                            line_number=member.start_point[0] + 1,
                                            is_parameterized=bool(extracted["is_parameterized"]),
                                            parameter_count=int(extracted["param_count"]),
                                        )
                                    )
                                    class_locators_count += 1

                        if (
                            not findby_locs
                            and not by_locs
                            and type_field
                            and type_field not in _NON_COMPONENT_TYPES
                            and not is_static_final
                        ):
                            composed_types.append(type_field)
                            relations.append(
                                ParsedRelation(
                                    source_class=class_name,
                                    source_fqcn=fqcn,
                                    relation_type="composes",
                                    target_symbol=type_field,
                                )
                            )

            # Second pass over constructors, methods, and nested classes
            for member in body_node.named_children:
                if member.type == "constructor_declaration":
                    # P2 #5: Extract By.* locators, calls (e.g. PageFactory.initElements), and navigation cues
                    c_params = self._extract_parameters(
                        member.child_by_field_name("parameters"),
                        source_bytes,
                    )
                    c_param_types = ",".join(p.type_name for p in c_params)
                    c_flow_id = format_flow_id(flow_scope, fqcn, "<init>", c_param_types)
                    c_body = member.child_by_field_name("body")
                    if c_body is not None:
                        ctor_by_locs = self._extract_by_invocations(
                            c_body, source_bytes, class_name, fqcn, f"{class_name}<init>"
                        )
                        locators.extend(ctor_by_locs)
                        class_locators_count += len(ctor_by_locs)
                        ctor_var_types = {**field_var_types, **{p.name: p.type_name for p in c_params}}
                        self._collect_block_signals(
                            c_body,
                            source_bytes,
                            class_name=class_name,
                            class_fqcn=fqcn,
                            source_flow_id=c_flow_id,
                            var_types=ctor_var_types,
                            relations=relations,
                        )

                elif member.type == "method_declaration":
                    m_modifiers = next(
                        (c for c in member.named_children if c.type == "modifiers"),
                        None,
                    )
                    if "@Test" in self._text(m_modifiers, source_bytes):
                        is_test_class = True
                    m_name = self._text(member.child_by_field_name("name"), source_bytes).strip()
                    if not m_name:
                        continue
                    ret_type = (
                        self._clean_type_name(
                            self._text(member.child_by_field_name("type"), source_bytes)
                        )
                        or "void"
                    )
                    params = self._extract_parameters(
                        member.child_by_field_name("parameters"),
                        source_bytes,
                    )
                    param_types = ",".join(p.type_name for p in params)
                    flow_id = format_flow_id(flow_scope, fqcn, m_name, param_types)
                    sig_params = ", ".join(f"{p.type_name} {p.name}" for p in params)
                    signature = f"{m_name}({sig_params})"

                    doc = self._parse_javadoc(self._preceding_javadoc(member, source_bytes))
                    body_block = member.child_by_field_name("body")
                    method_by_locs = (
                        self._extract_by_invocations(body_block, source_bytes, class_name, fqcn, m_name)
                        if body_block is not None
                        else []
                    )
                    locators.extend(method_by_locs)
                    class_locators_count += len(method_by_locs)

                    method_var_types = {**field_var_types, **{p.name: p.type_name for p in params}}
                    body_nav, route_hints = self._collect_block_signals(
                        body_block,
                        source_bytes,
                        class_name=class_name,
                        class_fqcn=fqcn,
                        source_flow_id=flow_id,
                        var_types=method_var_types,
                        relations=relations,
                    )

                    navigates_to: str | None = None
                    if ret_type not in _NON_COMPONENT_TYPES and ret_type != "void":
                        if ret_type.endswith(("Page", "View", "Screen", "Component", "Dialog")):
                            navigates_to = ret_type
                    if navigates_to is None and body_nav is not None:
                        navigates_to = body_nav

                    methods.append(
                        ParsedMethod(
                            class_name=class_name,
                            class_fqcn=fqcn,
                            flow_id=flow_id,
                            method_name=m_name,
                            signature=signature,
                            return_type=ret_type,
                            parameters=params,
                            purpose=doc["purpose"],
                            preconditions=doc["preconditions"],
                            postconditions=doc["postconditions"],
                            side_effects=doc["side_effects"],
                            required_auth_state=doc["auth"],
                            navigates_to=navigates_to,
                            route_hints=tuple(route_hints),
                            start_line=member.start_point[0] + 1,
                            end_line=member.end_point[0] + 1,
                        )
                    )

                elif member.type in {"class_declaration", "interface_declaration", "enum_declaration"}:
                    self._parse_type_node(
                        member,
                        source_bytes,
                        package_name=package_name,
                        flow_scope=flow_scope,
                        enclosing_classes=(*enclosing_classes, class_name),
                        imports=imports,
                        classes=classes,
                        methods=methods,
                        locators=locators,
                        relations=relations,
                        constants=constants,
                    )

        is_page_object = (
            not is_test_class
            and (
                class_name.endswith(("Page", "Screen", "View"))
                or (superclass is not None and superclass.endswith(("Page", "BasePage")))
                or (class_locators_count > 0 and any(m.class_fqcn == fqcn for m in methods))
            )
        )
        is_component = (
            not is_test_class
            and not is_page_object
            and class_name.endswith(("Component", "Widget", "Panel", "Bar", "Modal", "Header", "Footer"))
        )
        classes.append(
            ParsedClass(
                class_name=class_name,
                fqcn=fqcn,
                kind=kind,
                superclass=superclass,
                interfaces=tuple(dict.fromkeys(interfaces)),
                imports=tuple(dict.fromkeys(imports)),
                composed_types=tuple(dict.fromkeys(composed_types)),
                is_page_object=is_page_object,
                is_component=is_component,
                is_test_class=is_test_class,
                start_line=type_node.start_point[0] + 1,
                end_line=type_node.end_point[0] + 1,
            )
        )

    def parse_file(
        self,
        rel_path: str,
        source_bytes: bytes,
        sha256: str,
    ) -> ParsedFileResult:
        tree = self._parser.parse(source_bytes)
        root = tree.root_node
        syntax_error = self._find_syntax_error(root)
        if syntax_error is not None:
            mod_root, src_root, _ = derive_module_and_source_root(rel_path, "")
            return ParsedFileResult(
                rel_path=rel_path,
                sha256=sha256,
                module_root=mod_root,
                source_root=src_root,
                parse_status="error",
                error_message=syntax_error,
            )

        package_name = ""
        imports: list[str] = []
        classes: list[ParsedClass] = []
        methods: list[ParsedMethod] = []
        locators: list[ParsedLocator] = []
        relations: list[ParsedRelation] = []
        constants: dict[str, tuple[str, str, int, bool, int, str]] = {}
        module_root, source_root, flow_scope = derive_module_and_source_root(rel_path, "")

        for child in root.named_children:
            if child.type == "package_declaration":
                ident = next(
                    (c for c in child.named_children if c.type in {"scoped_identifier", "identifier"}),
                    None,
                )
                package_name = self._text(ident, source_bytes).strip()
                module_root, source_root, flow_scope = derive_module_and_source_root(rel_path, package_name)
            elif child.type == "import_declaration":
                raw_imp = self._text(child, source_bytes).strip()
                cleaned = re.sub(r"^import\s+(?:static\s+)?", "", raw_imp).rstrip(";").strip()
                if cleaned:
                    imports.append(cleaned)
            elif child.type in {"class_declaration", "interface_declaration", "enum_declaration"}:
                self._parse_type_node(
                    child,
                    source_bytes,
                    package_name=package_name,
                    flow_scope=flow_scope,
                    enclosing_classes=(),
                    imports=imports,
                    classes=classes,
                    methods=methods,
                    locators=locators,
                    relations=relations,
                    constants=constants,
                )

        role = self._infer_layout_role(rel_path, classes, locators, methods)
        return ParsedFileResult(
            rel_path=rel_path,
            sha256=sha256,
            package_name=package_name,
            module_root=module_root,
            source_root=source_root,
            layout_role=role,
            parse_status="ok",
            classes=classes,
            methods=methods,
            locators=locators,
            relations=relations,
            constants=constants,
        )
