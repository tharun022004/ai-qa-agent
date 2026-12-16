from __future__ import annotations

import re
from typing import Any

import tree_sitter_java as tsjava
from tree_sitter import Language, Node, Parser

from src.indexing.parser_base import (
    LayoutRole,
    ParsedClass,
    ParsedFileResult,
    ParsedLocator,
    ParsedMethod,
    ParsedParameter,
    ParsedRelation,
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
_LOCATOR_CONST_NAME_RE = re.compile(r"(?:XPATH|CSS|SELECTOR|LOCATOR|BY|ID|BTN|INPUT|LINK)$", re.I)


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
            if left["const_ref"] is None and right["const_ref"] is None and not left["is_parameterized"] and not right["is_parameterized"]:
                # Check if both sides were pure string literals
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
                "param_count": max(1, left["param_count"] + right["param_count"] + (1 if not left["value"] else 0) + (1 if not right["value"] else 0)),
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

    def _extract_findby_annotations(
        self,
        modifiers_node: Node | None,
        source: bytes,
        class_name: str,
        field_name: str,
    ) -> list[ParsedLocator]:
        if modifiers_node is None:
            return []
        locators: list[ParsedLocator] = []
        annotations: list[Node] = []
        stack = [modifiers_node]
        while stack:
            cur = stack.pop()
            if cur.type == "annotation":
                annotations.append(cur)
            stack.extend(reversed(cur.children))

        for ann in annotations:
            name_node = ann.child_by_field_name("name")
            ann_name = self._text(name_node, source).split(".")[-1]
            if ann_name != "FindBy":
                continue
            args_node = ann.child_by_field_name("arguments")
            if args_node is None:
                continue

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
                continue

            extracted = self._extract_string_expr(expr_node, source)
            const_ref = extracted["const_ref"]
            value = extracted["value"] or (const_ref or "")
            locators.append(
                ParsedLocator(
                    class_name=class_name,
                    field_name=field_name,
                    strategy=strategy,
                    locator_value=value,
                    source_kind="@FindBy",
                    line_number=ann.start_point[0] + 1,
                    is_parameterized=bool(extracted["is_parameterized"]),
                    parameter_count=int(extracted["param_count"]),
                    constant_ref=const_ref,
                )
            )
        return locators

    def _extract_by_invocations(
        self,
        root: Node,
        source: bytes,
        class_name: str,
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
                        extracted = self._extract_string_expr(args_node.named_children[0], source)
                        const_ref = extracted["const_ref"]
                        value = extracted["value"] or (const_ref or "")
                        found.append(
                            ParsedLocator(
                                class_name=class_name,
                                field_name=field_name,
                                strategy=strategy,
                                locator_value=value,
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
            return ParsedFileResult(
                rel_path=rel_path,
                sha256=sha256,
                parse_status="error",
                error_message=syntax_error,
            )

        package_name = ""
        imports: list[str] = []
        classes: list[ParsedClass] = []
        methods: list[ParsedMethod] = []
        locators: list[ParsedLocator] = []
        relations: list[ParsedRelation] = []
        constants: dict[str, tuple[str, str, int, bool, int]] = {}

        for child in root.named_children:
            if child.type == "package_declaration":
                ident = next(
                    (c for c in child.named_children if c.type in {"scoped_identifier", "identifier"}),
                    None,
                )
                package_name = self._text(ident, source_bytes).strip()
            elif child.type == "import_declaration":
                raw_imp = self._text(child, source_bytes).strip()
                cleaned = re.sub(r"^import\s+(?:static\s+)?", "", raw_imp).rstrip(";").strip()
                if cleaned:
                    imports.append(cleaned)

        type_nodes: list[Node] = []
        stack = [root]
        while stack:
            node = stack.pop()
            if node.type in {"class_declaration", "interface_declaration", "enum_declaration"}:
                type_nodes.append(node)
            stack.extend(reversed(node.children))

        for type_node in type_nodes:
            kind = (
                "interface"
                if type_node.type == "interface_declaration"
                else ("enum" if type_node.type == "enum_declaration" else "class")
            )
            class_name = self._text(type_node.child_by_field_name("name"), source_bytes).strip()
            if not class_name:
                continue
            fqcn = f"{package_name}.{class_name}" if package_name else class_name

            superclass: str | None = None
            super_node = type_node.child_by_field_name("superclass")
            if super_node is not None:
                type_child = next((c for c in super_node.named_children), None)
                superclass = self._clean_type_name(self._text(type_child, source_bytes)) or None
                if superclass:
                    relations.append(
                        ParsedRelation(
                            source_class=class_name,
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
                                relation_type="implements",
                                target_symbol=iface_name,
                            )
                        )

            for imp in imports:
                if not imp.startswith(("java.", "javax.", "org.openqa.selenium.", "org.testng.", "org.junit.")):
                    relations.append(
                        ParsedRelation(
                            source_class=class_name,
                            relation_type="imports",
                            target_symbol=imp,
                        )
                    )

            body_node = type_node.child_by_field_name("body")
            composed_types: list[str] = []
            is_test_class = False
            class_locators_count = 0

            if body_node is not None:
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

                            findby_locs = self._extract_findby_annotations(
                                modifiers_node, source_bytes, class_name, field_name
                            )
                            locators.extend(findby_locs)
                            class_locators_count += len(findby_locs)

                            by_locs = (
                                self._extract_by_invocations(val_node, source_bytes, class_name, field_name)
                                if val_node is not None
                                else []
                            )
                            locators.extend(by_locs)
                            class_locators_count += len(by_locs)
                            for bl in by_locs:
                                if is_static_final:
                                    constants[f"{class_name}.{field_name}"] = (
                                        bl.strategy,
                                        bl.locator_value,
                                        bl.line_number,
                                        bl.is_parameterized,
                                        bl.parameter_count,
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
                                    strategy = (
                                        "xpath"
                                        if (str_val.startswith(("/", "(")) or "xpath" in field_name.lower())
                                        else ("css" if "css" in field_name.lower() else "xpath")
                                    )
                                    constants[f"{class_name}.{field_name}"] = (
                                        strategy,
                                        str_val,
                                        member.start_point[0] + 1,
                                        bool(extracted["is_parameterized"]),
                                        int(extracted["param_count"]),
                                    )
                                    if _LOCATOR_CONST_NAME_RE.search(field_name) or str_val.startswith(("/", "(", "[data-", "#")):
                                        locators.append(
                                            ParsedLocator(
                                                class_name=class_name,
                                                field_name=field_name,
                                                strategy=strategy,
                                                locator_value=str_val,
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
                                        relation_type="composes",
                                        target_symbol=type_field,
                                    )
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
                        flow_id = f"{class_name}.{m_name}({param_types})"
                        sig_params = ", ".join(f"{p.type_name} {p.name}" for p in params)
                        signature = f"{m_name}({sig_params})"

                        doc = self._parse_javadoc(self._preceding_javadoc(member, source_bytes))
                        body_block = member.child_by_field_name("body")
                        method_by_locs = (
                            self._extract_by_invocations(body_block, source_bytes, class_name, m_name)
                            if body_block is not None
                            else []
                        )
                        locators.extend(method_by_locs)
                        class_locators_count += len(method_by_locs)

                        navigates_to: str | None = None
                        if ret_type not in _NON_COMPONENT_TYPES and ret_type != "void":
                            if ret_type.endswith(("Page", "View", "Screen", "Component", "Dialog")):
                                navigates_to = ret_type

                        route_hints: list[str] = []
                        if body_block is not None:
                            b_stack = [body_block]
                            while b_stack:
                                bnode = b_stack.pop()
                                if bnode.type == "object_creation_expression":
                                    created = self._clean_type_name(
                                        self._text(bnode.child_by_field_name("type"), source_bytes)
                                    )
                                    if created and created.endswith(("Page", "View", "Screen")):
                                        navigates_to = navigates_to or created
                                elif bnode.type == "method_invocation":
                                    inv_name = self._text(bnode.child_by_field_name("name"), source_bytes)
                                    inv_obj = self._text(bnode.child_by_field_name("object"), source_bytes)
                                    if inv_name:
                                        target_sym = f"{inv_obj}.{inv_name}" if inv_obj else inv_name
                                        relations.append(
                                            ParsedRelation(
                                                source_class=class_name,
                                                source_method=flow_id,
                                                relation_type="calls",
                                                target_symbol=target_sym,
                                            )
                                        )
                                elif bnode.type == "string_literal":
                                    lit = self._unquote_string(self._text(bnode, source_bytes))
                                    if _ROUTE_RE.match(lit):
                                        route_hints.append(lit)
                                b_stack.extend(reversed(bnode.children))

                        if navigates_to:
                            relations.append(
                                ParsedRelation(
                                    source_class=class_name,
                                    source_method=flow_id,
                                    relation_type="navigates_to",
                                    target_symbol=navigates_to,
                                )
                            )

                        methods.append(
                            ParsedMethod(
                                class_name=class_name,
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
                                route_hints=tuple(dict.fromkeys(route_hints)),
                                start_line=member.start_point[0] + 1,
                                end_line=member.end_point[0] + 1,
                            )
                        )

            is_page_object = (
                not is_test_class
                and (
                    class_name.endswith(("Page", "Screen", "View"))
                    or (superclass is not None and superclass.endswith(("Page", "BasePage")))
                    or (class_locators_count > 0 and any(m.class_name == class_name for m in methods))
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

        role = self._infer_layout_role(rel_path, classes, locators, methods)
        return ParsedFileResult(
            rel_path=rel_path,
            sha256=sha256,
            package_name=package_name,
            layout_role=role,
            parse_status="ok",
            classes=classes,
            methods=methods,
            locators=locators,
            relations=relations,
            constants=constants,
        )
