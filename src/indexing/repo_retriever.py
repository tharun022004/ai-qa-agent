from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Literal


_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


def sanitize_fts5_query(raw_query: str) -> str:
    """Tokenize and double-quote query terms so FTS5 never chokes on punctuation."""
    tokens = _TOKEN_RE.findall(raw_query or "")
    if not tokens:
        return ""
    unique_tokens = list(dict.fromkeys(tokens))[:24]
    quoted = ['"' + token.replace('"', '""') + '"' for token in unique_tokens]
    return " OR ".join(quoted)


@dataclass(frozen=True)
class MethodSearchHit:
    method_id: int
    flow_id: str
    class_name: str
    fqcn: str
    method_name: str
    signature: str
    return_type: str
    parameters: list[dict[str, str]]
    purpose: str
    preconditions: list[str]
    postconditions: list[str]
    side_effects: list[str]
    required_auth_state: str
    navigates_to: str | None
    route_hints: list[str]
    call_count: int
    rel_path: str
    score: float
    bm25_score: float
    module_root: str = ""
    source_root: str = ""
    is_stale: bool = False
    parse_status: str = "ok"
    last_parsed_sha: str | None = None
    latest_attempted_sha: str = ""


@dataclass(frozen=True)
class LocatorHit:
    locator_id: int
    class_name: str
    class_fqcn: str
    field_name: str
    strategy: str
    locator_value: str
    raw_expression: str
    is_parameterized: bool
    parameter_count: int
    resolved_from_constant: str | None
    source_kind: str
    rel_path: str
    line_number: int
    module_root: str = ""
    source_root: str = ""
    group_kind: str = "single"
    group_id: str | None = None
    group_index: int = 0
    inherited_from: str | None = None
    composed_via: str | None = None
    is_stale: bool = False


@dataclass(frozen=True)
class ClassCandidateInfo:
    fqcn: str
    class_name: str
    rel_path: str
    module_root: str = ""
    source_root: str = ""


@dataclass(frozen=True)
class ClassGraphSummary:
    class_name: str
    fqcn: str
    rel_path: str
    superclass: str | None
    module_root: str = ""
    source_root: str = ""
    interfaces: list[str] = field(default_factory=list)
    composed_types: list[str] = field(default_factory=list)
    navigates_to: list[str] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    is_stale: bool = False


@dataclass(frozen=True)
class ClassResolutionResult:
    status: Literal["resolved", "ambiguous", "not_found"]
    query: str
    fqcn: str | None = None
    module_root: str = ""
    source_root: str = ""
    rel_path: str | None = None
    candidate_fqcns: list[str] = field(default_factory=list)
    candidates: list[ClassCandidateInfo] = field(default_factory=list)
    summary: ClassGraphSummary | None = None
    locators: list[LocatorHit] = field(default_factory=list)


class RepoRetriever:
    """Deterministic multi-signal + SQLite FTS5 retriever over repo_index.sqlite."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()

    def _connect(self) -> sqlite3.Connection:
        if not self.db_path.is_file():
            raise FileNotFoundError(f"Repository index database not found: {self.db_path}")
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _freshness_clause(include_stale: bool) -> str:
        if include_stale:
            return "f.last_parsed_sha IS NOT NULL"
        return "f.parse_status = 'ok' AND f.latest_attempted_sha = f.last_parsed_sha"

    @staticmethod
    def _row_is_stale(row: sqlite3.Row) -> bool:
        return (
            str(row["parse_status"]) != "ok"
            or str(row["latest_attempted_sha"]) != str(row["last_parsed_sha"] or "")
        )

    def get_index_metadata(self) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM index_meta").fetchall()
        return {str(r["key"]): str(r["value"]) for r in rows}

    def get_file_status(self, rel_path: str) -> dict[str, str | None] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT rel_path, last_parsed_sha, latest_attempted_sha,
                       parse_status, error_message, pending_rename_path, layout_role,
                       module_root, source_root
                FROM files
                WHERE rel_path = ?
                """,
                (rel_path,),
            ).fetchone()
        if row is None:
            return None
        return {
            "rel_path": str(row["rel_path"]),
            "last_parsed_sha": row["last_parsed_sha"],
            "latest_attempted_sha": str(row["latest_attempted_sha"]),
            "parse_status": str(row["parse_status"]),
            "error_message": row["error_message"],
            "pending_rename_path": row["pending_rename_path"],
            "layout_role": str(row["layout_role"]),
            "module_root": str(row["module_root"] or ""),
            "source_root": str(row["source_root"] or ""),
        }

    def search_methods(
        self,
        query: str,
        *,
        route_hint: str | None = None,
        page_hint: str | None = None,
        required_params: Iterable[str] | None = None,
        auth_state: str | None = None,
        top_k: int = 5,
        include_stale: bool = False,
    ) -> list[MethodSearchHit]:
        limit = max(1, int(top_k))
        fts_query = sanitize_fts5_query(query)
        req_params = [p.strip().lower() for p in (required_params or ()) if p and p.strip()]
        query_tokens = [t.lower() for t in _TOKEN_RE.findall(query or "")]
        route_norm = (route_hint or "").strip().lower()
        page_norm = (page_hint or "").strip().lower()
        auth_norm = (auth_state or "").strip().lower()

        if not fts_query and not route_norm and not page_norm:
            return []

        fresh_sql = self._freshness_clause(include_stale)
        candidates_by_id: dict[int, tuple[sqlite3.Row, float]] = {}

        with self._connect() as conn:
            # P2 #10: Wide FTS5 pool unioned with direct route/page/name matches before reranking
            if fts_query:
                fts_rows = conn.execute(
                    f"""
                    SELECT
                        m.*,
                        c.class_name, c.fqcn, c.is_page_object, c.is_component,
                        f.rel_path, f.parse_status, f.last_parsed_sha, f.latest_attempted_sha,
                        bm25(methods_fts) AS raw_bm25
                    FROM methods_fts
                    JOIN methods m ON m.method_id = methods_fts.method_id
                    JOIN classes c ON c.class_id = m.class_id
                    JOIN files f ON f.file_id = m.file_id
                    WHERE methods_fts MATCH ? AND {fresh_sql}
                    ORDER BY raw_bm25 ASC
                    LIMIT ?
                    """,
                    (fts_query, max(limit * 25, 250)),
                ).fetchall()
                for row in fts_rows:
                    candidates_by_id[int(row["method_id"])] = (row, float(row["raw_bm25"] or 0.0))

            # Deterministic keyset pagination guarantees full coverage of all eligible
            # route_hint, page_hint, and exact-name candidates before multi-signal reranking.
            hint_clauses: list[str] = []
            hint_params: list[object] = []
            if route_norm:
                hint_clauses.append("LOWER(m.route_hints_json) LIKE ?")
                hint_params.append(f"%{route_norm}%")
            if page_norm:
                hint_clauses.append("LOWER(c.class_name) LIKE ? OR LOWER(c.fqcn) LIKE ?")
                hint_params.extend([f"%{page_norm}%", f"%{page_norm}%"])
            for tok in query_tokens[:6]:
                hint_clauses.append("LOWER(m.method_name) = ? OR LOWER(c.class_name) = ?")
                hint_params.extend([tok, tok])

            if hint_clauses:
                or_sql = " OR ".join(f"({c})" for c in hint_clauses)
                last_method_id = 0
                page_size = 500
                while True:
                    hint_rows = conn.execute(
                        f"""
                        SELECT
                            m.*,
                            c.class_name, c.fqcn, c.is_page_object, c.is_component,
                            f.rel_path, f.parse_status, f.last_parsed_sha, f.latest_attempted_sha,
                            0.0 AS raw_bm25
                        FROM methods m
                        JOIN classes c ON c.class_id = m.class_id
                        JOIN files f ON f.file_id = m.file_id
                        WHERE {fresh_sql} AND ({or_sql}) AND m.method_id > ?
                        ORDER BY m.method_id ASC
                        LIMIT ?
                        """,
                        (*hint_params, last_method_id, page_size),
                    ).fetchall()
                    if not hint_rows:
                        break
                    for row in hint_rows:
                        mid = int(row["method_id"])
                        if mid > last_method_id:
                            last_method_id = mid
                        if mid not in candidates_by_id:
                            candidates_by_id[mid] = (row, 0.0)
                    if len(hint_rows) < page_size:
                        break

        scored: list[MethodSearchHit] = []
        for row, raw_bm25 in candidates_by_id.values():
            params = json.loads(row["parameters_json"] or "[]")
            route_hints = json.loads(row["route_hints_json"] or "[]")
            preconditions = json.loads(row["preconditions_json"] or "[]")
            postconditions = json.loads(row["postconditions_json"] or "[]")
            side_effects = json.loads(row["side_effects_json"] or "[]")
            cls_name = str(row["class_name"])
            m_name = str(row["method_name"])
            fqcn = str(row["fqcn"])

            # 1. URL / route compatibility
            route_score = 0.0
            if route_norm:
                if any(route_norm in str(rh).lower() for rh in route_hints):
                    route_score = 3.0

            # 2. Page / component ownership
            page_score = 0.0
            if page_norm:
                if cls_name.lower() == page_norm or fqcn.lower() == page_norm:
                    page_score = 2.5
                elif page_norm in cls_name.lower() or page_norm in fqcn.lower():
                    page_score = 1.5
            elif int(row["is_page_object"] or 0):
                page_score = 0.25

            # 3. Method / class name match
            name_score = 0.0
            m_lower = m_name.lower()
            c_lower = cls_name.lower()
            for tok in query_tokens:
                if tok == m_lower:
                    name_score += 2.0
                elif tok in m_lower:
                    name_score += 0.8
                if tok == c_lower:
                    name_score += 1.0
                elif tok in c_lower:
                    name_score += 0.4

            # 4. Parameter compatibility
            param_score = 0.0
            if req_params:
                param_names = {str(p.get("name", "")).lower() for p in params}
                matched_params = sum(1 for rp in req_params if rp in param_names)
                if len(params) == len(req_params):
                    param_score += 1.0
                param_score += matched_params * 0.75

            # 5. FTS5 BM25 relevance (raw_bm25 is negative; more negative = better)
            bm25_component = max(0.0, -raw_bm25)

            # 6. Dependency / auth-state alignment
            auth_score = 0.0
            row_auth = str(row["required_auth_state"] or "").lower()
            if auth_norm and (auth_norm == row_auth or any(auth_norm in str(p).lower() for p in preconditions)):
                auth_score = 0.75

            # 7. Minor tie-breaker: call_count
            call_count = int(row["call_count"] or 0)
            tie_breaker = min(call_count, 100) * 1e-4

            total_score = round(
                route_score
                + page_score
                + name_score
                + param_score
                + bm25_component
                + auth_score
                + tie_breaker,
                6,
            )
            scored.append(
                MethodSearchHit(
                    method_id=int(row["method_id"]),
                    flow_id=str(row["flow_id"]),
                    class_name=cls_name,
                    fqcn=fqcn,
                    method_name=m_name,
                    signature=str(row["signature"]),
                    return_type=str(row["return_type"]),
                    parameters=params,
                    purpose=str(row["purpose"]),
                    preconditions=preconditions,
                    postconditions=postconditions,
                    side_effects=side_effects,
                    required_auth_state=str(row["required_auth_state"]),
                    navigates_to=row["navigates_to"],
                    route_hints=route_hints,
                    call_count=call_count,
                    rel_path=str(row["rel_path"]),
                    module_root=str(row["module_root"] or ""),
                    source_root=str(row["source_root"] or ""),
                    score=total_score,
                    bm25_score=round(bm25_component, 6),
                    is_stale=self._row_is_stale(row),
                    parse_status=str(row["parse_status"]),
                    last_parsed_sha=row["last_parsed_sha"],
                    latest_attempted_sha=str(row["latest_attempted_sha"]),
                )
            )

        scored.sort(key=lambda h: (-h.score, h.flow_id))
        return scored[:limit]

    def search_locators(
        self,
        query: str,
        *,
        class_name: str | None = None,
        strategy: str | None = None,
        top_k: int = 10,
        include_stale: bool = False,
    ) -> list[LocatorHit]:
        limit = max(1, int(top_k))
        fts_query = sanitize_fts5_query(query)
        if not fts_query:
            return []
        fresh_sql = self._freshness_clause(include_stale)
        filters = [f"locators_fts MATCH ? AND {fresh_sql}"]
        params: list[object] = [fts_query]
        if class_name:
            filters.append("(c.fqcn = ? OR c.class_name = ?)")
            params.extend([class_name, class_name])
        if strategy:
            filters.append("l.strategy = ?")
            params.append(strategy)
        params.append(limit)
        where_sql = " AND ".join(filters)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    l.*, c.class_name, c.fqcn, f.rel_path,
                    f.module_root, f.source_root,
                    f.parse_status, f.last_parsed_sha, f.latest_attempted_sha
                FROM locators_fts
                JOIN locators l ON l.locator_id = locators_fts.locator_id
                JOIN classes c ON c.class_id = l.class_id
                JOIN files f ON f.file_id = l.file_id
                WHERE {where_sql}
                ORDER BY bm25(locators_fts) ASC, l.locator_id ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()

        return [
            LocatorHit(
                locator_id=int(row["locator_id"]),
                class_name=str(row["class_name"]),
                class_fqcn=str(row["fqcn"]),
                field_name=str(row["field_name"]),
                strategy=str(row["strategy"]),
                locator_value=str(row["locator_value"]),
                raw_expression=str(row["raw_expression"]),
                is_parameterized=bool(row["is_parameterized"]),
                parameter_count=int(row["parameter_count"]),
                resolved_from_constant=row["resolved_from_constant"],
                source_kind=str(row["source_kind"]),
                rel_path=str(row["rel_path"]),
                line_number=int(row["line_number"]),
                module_root=str(row["module_root"] or ""),
                source_root=str(row["source_root"] or ""),
                group_kind=str(row["group_kind"]),
                group_id=row["group_id"],
                group_index=int(row["group_index"]),
                is_stale=self._row_is_stale(row),
            )
            for row in rows
        ]

    @staticmethod
    def _row_to_candidate(row: sqlite3.Row) -> ClassCandidateInfo:
        return ClassCandidateInfo(
            fqcn=str(row["fqcn"]),
            class_name=str(row["class_name"]),
            rel_path=str(row["rel_path"]),
            module_root=str(row["module_root"] or ""),
            source_root=str(row["source_root"] or ""),
        )

    @staticmethod
    def _lookup_class_row(
        conn: sqlite3.Connection,
        identifier: str,
        *,
        fresh_sql: str,
        prefer_imports: list[str] | None = None,
        prefer_package: str | None = None,
        module_root: str | None = None,
        source_root: str | None = None,
    ) -> tuple[sqlite3.Row | None, Literal["resolved", "ambiguous", "not_found"], list[ClassCandidateInfo]]:
        """Resolve a physical class declaration without ever guessing on duplicates.

        Applies identical duplicate-declaration protection across exact FQCN, explicit
        imports, same-package, wildcard imports, and simple-name lookups.
        """
        select_sql = """
            SELECT c.*, f.rel_path, f.package_name,
                   f.module_root, f.source_root,
                   f.parse_status, f.last_parsed_sha, f.latest_attempted_sha
            FROM classes c
            JOIN files f ON f.file_id = c.file_id
        """
        norm_mod = module_root.replace("\\", "/").strip("/") if module_root is not None else None
        norm_src = source_root.replace("\\", "/").strip("/") if source_root is not None else None

        def _decide(
            raw_rows: list[sqlite3.Row],
        ) -> tuple[sqlite3.Row | None, Literal["resolved", "ambiguous", "not_found"], list[ClassCandidateInfo]]:
            by_cid: dict[int, sqlite3.Row] = {int(r["class_id"]): r for r in raw_rows}
            ordered = sorted(
                by_cid.values(),
                key=lambda r: (str(r["fqcn"]), str(r["module_root"] or ""), str(r["source_root"] or ""), str(r["rel_path"])),
            )
            if norm_mod is not None:
                ordered = [r for r in ordered if str(r["module_root"] or "") == norm_mod]
            if norm_src is not None:
                ordered = [r for r in ordered if str(r["source_root"] or "") == norm_src]

            candidates = [RepoRetriever._row_to_candidate(r) for r in ordered]
            if len(ordered) == 1:
                return ordered[0], "resolved", candidates
            if len(ordered) > 1:
                return None, "ambiguous", candidates
            return None, "not_found", []

        def _fetch_for_fqcns(fqcn_list: list[str]) -> list[sqlite3.Row]:
            unique = list(dict.fromkeys(fqcn_list))
            if not unique:
                return []
            placeholders = ", ".join("?" for _ in unique)
            return conn.execute(
                f"{select_sql} WHERE c.fqcn IN ({placeholders}) AND {fresh_sql}",
                tuple(unique),
            ).fetchall()

        # 1) Exact FQCN lookup (NO LIMIT 1; detect duplicate declarations across modules)
        fqcn_rows = conn.execute(
            f"{select_sql} WHERE c.fqcn = ? AND {fresh_sql}",
            (identifier,),
        ).fetchall()
        if fqcn_rows:
            return _decide(fqcn_rows)

        # 2) Explicit single-type imports -> same-package -> wildcard imports
        explicit_fqcns: list[str] = []
        wildcard_fqcns: list[str] = []
        for imp in prefer_imports or ():
            if imp == identifier or (imp.endswith(f".{identifier}") and not imp.endswith(".*")):
                explicit_fqcns.append(imp)
            elif imp.endswith(".*"):
                wildcard_fqcns.append(f"{imp[:-2]}.{identifier}")

        if explicit_fqcns:
            explicit_rows = _fetch_for_fqcns(explicit_fqcns)
            if explicit_rows:
                return _decide(explicit_rows)

        if prefer_package:
            pkg_rows = _fetch_for_fqcns([f"{prefer_package}.{identifier}"])
            if pkg_rows:
                return _decide(pkg_rows)

        if wildcard_fqcns:
            wild_rows = _fetch_for_fqcns(wildcard_fqcns)
            if wild_rows:
                return _decide(wild_rows)

        # 3) Simple class_name lookup — refuse silent selection on duplicates
        simple_rows = conn.execute(
            f"{select_sql} WHERE c.class_name = ? AND {fresh_sql}",
            (identifier,),
        ).fetchall()
        return _decide(simple_rows)

    def _collect_locators_for_class_row(
        self,
        conn: sqlite3.Connection,
        root_row: sqlite3.Row,
        *,
        fresh_sql: str,
        include_inherited: bool = True,
        include_composed: bool = True,
    ) -> list[LocatorHit]:
        results: list[LocatorHit] = []
        visited_cids: set[int] = set()
        queue: list[tuple[sqlite3.Row, str | None, str | None]] = [(root_row, None, None)]

        def _resolve_related(
            target: str,
            pref_imports: list[str],
            pref_pkg: str,
            origin_mod: str,
            origin_src: str,
        ) -> sqlite3.Row | None:
            # Prefer declaring module first; only cross globally if globally unique
            row, status, _ = self._lookup_class_row(
                conn,
                target,
                fresh_sql=fresh_sql,
                prefer_imports=pref_imports,
                prefer_package=pref_pkg,
                module_root=origin_mod,
            )
            if status == "resolved" and row is not None:
                return row
            if status == "ambiguous":
                row_src, status_src, _ = self._lookup_class_row(
                    conn,
                    target,
                    fresh_sql=fresh_sql,
                    prefer_imports=pref_imports,
                    prefer_package=pref_pkg,
                    source_root=origin_src,
                )
                if status_src == "resolved" and row_src is not None:
                    return row_src
                return None
            # Not found in origin module -> allow global ONLY when unambiguous
            row_global, status_global, _ = self._lookup_class_row(
                conn,
                target,
                fresh_sql=fresh_sql,
                prefer_imports=pref_imports,
                prefer_package=pref_pkg,
            )
            if status_global == "resolved" and row_global is not None:
                return row_global
            return None

        while queue:
            cls_row, inherited_from, composed_via = queue.pop(0)
            cid = int(cls_row["class_id"])
            if cid in visited_cids:
                continue
            visited_cids.add(cid)

            fqcn = str(cls_row["fqcn"])
            mod_root = str(cls_row["module_root"] or "")
            src_root = str(cls_row["source_root"] or "")
            loc_rows = conn.execute(
                """
                SELECT * FROM locators
                WHERE class_id = ?
                ORDER BY line_number ASC, group_index ASC, locator_id ASC
                """,
                (cid,),
            ).fetchall()
            stale = self._row_is_stale(cls_row)
            for lrow in loc_rows:
                results.append(
                    LocatorHit(
                        locator_id=int(lrow["locator_id"]),
                        class_name=str(cls_row["class_name"]),
                        class_fqcn=fqcn,
                        field_name=str(lrow["field_name"]),
                        strategy=str(lrow["strategy"]),
                        locator_value=str(lrow["locator_value"]),
                        raw_expression=str(lrow["raw_expression"]),
                        is_parameterized=bool(lrow["is_parameterized"]),
                        parameter_count=int(lrow["parameter_count"]),
                        resolved_from_constant=lrow["resolved_from_constant"],
                        source_kind=str(lrow["source_kind"]),
                        rel_path=str(cls_row["rel_path"]),
                        line_number=int(lrow["line_number"]),
                        module_root=mod_root,
                        source_root=src_root,
                        group_kind=str(lrow["group_kind"]),
                        group_id=lrow["group_id"],
                        group_index=int(lrow["group_index"]),
                        inherited_from=inherited_from,
                        composed_via=composed_via,
                        is_stale=stale,
                    )
                )

            cls_imports = json.loads(cls_row["imports_json"] or "[]")
            cls_pkg = str(cls_row["package_name"] or "")
            if include_inherited and cls_row["superclass"]:
                sup_name = str(cls_row["superclass"])
                sup_row = _resolve_related(sup_name, cls_imports, cls_pkg, mod_root, src_root)
                if sup_row is not None:
                    queue.append((sup_row, sup_name, composed_via))
            if include_composed:
                for comp in json.loads(cls_row["composed_types_json"] or "[]"):
                    comp_name = str(comp)
                    comp_row = _resolve_related(comp_name, cls_imports, cls_pkg, mod_root, src_root)
                    if comp_row is not None:
                        queue.append((comp_row, inherited_from, comp_name))

        return results

    def lookup_class_locators(
        self,
        class_name: str,
        *,
        prefer_imports: list[str] | None = None,
        prefer_package: str | None = None,
        module_root: str | None = None,
        source_root: str | None = None,
        include_inherited: bool = True,
        include_composed: bool = True,
        include_stale: bool = False,
    ) -> ClassResolutionResult:
        """Resolve class and return locators together with explicit ambiguity diagnostics."""
        fresh_sql = self._freshness_clause(include_stale)
        with self._connect() as conn:
            cls_row, status, candidates = self._lookup_class_row(
                conn,
                class_name,
                fresh_sql=fresh_sql,
                prefer_imports=prefer_imports,
                prefer_package=prefer_package,
                module_root=module_root,
                source_root=source_root,
            )
            if status != "resolved" or cls_row is None:
                return ClassResolutionResult(
                    status=status,
                    query=class_name,
                    fqcn=None,
                    candidate_fqcns=list(dict.fromkeys(c.fqcn for c in candidates)),
                    candidates=candidates,
                    locators=[],
                )
            locs = self._collect_locators_for_class_row(
                conn,
                cls_row,
                fresh_sql=fresh_sql,
                include_inherited=include_inherited,
                include_composed=include_composed,
            )
            return ClassResolutionResult(
                status="resolved",
                query=class_name,
                fqcn=str(cls_row["fqcn"]),
                module_root=str(cls_row["module_root"] or ""),
                source_root=str(cls_row["source_root"] or ""),
                rel_path=str(cls_row["rel_path"]),
                candidate_fqcns=[str(cls_row["fqcn"])],
                candidates=candidates,
                locators=locs,
            )

    def get_class_locators(
        self,
        class_name: str,
        *,
        prefer_imports: list[str] | None = None,
        prefer_package: str | None = None,
        module_root: str | None = None,
        source_root: str | None = None,
        include_inherited: bool = True,
        include_composed: bool = True,
        include_stale: bool = False,
    ) -> list[LocatorHit]:
        """Return locators owned by class_name/FQCN; returns [] when missing or ambiguous."""
        res = self.lookup_class_locators(
            class_name,
            prefer_imports=prefer_imports,
            prefer_package=prefer_package,
            module_root=module_root,
            source_root=source_root,
            include_inherited=include_inherited,
            include_composed=include_composed,
            include_stale=include_stale,
        )
        return res.locators

    def _build_class_summary(self, conn: sqlite3.Connection, cls_row: sqlite3.Row) -> ClassGraphSummary:
        method_rows = conn.execute(
            "SELECT flow_id, navigates_to FROM methods WHERE class_id = ? ORDER BY start_line ASC",
            (int(cls_row["class_id"]),),
        ).fetchall()
        navs = list(dict.fromkeys(
            str(m["navigates_to"]) for m in method_rows if m["navigates_to"]
        ))
        return ClassGraphSummary(
            class_name=str(cls_row["class_name"]),
            fqcn=str(cls_row["fqcn"]),
            rel_path=str(cls_row["rel_path"]),
            superclass=cls_row["superclass"],
            module_root=str(cls_row["module_root"] or ""),
            source_root=str(cls_row["source_root"] or ""),
            interfaces=json.loads(cls_row["interfaces_json"] or "[]"),
            composed_types=json.loads(cls_row["composed_types_json"] or "[]"),
            navigates_to=navs,
            methods=[str(m["flow_id"]) for m in method_rows],
            is_stale=self._row_is_stale(cls_row),
        )

    def resolve_class(
        self,
        class_name: str,
        *,
        prefer_imports: list[str] | None = None,
        prefer_package: str | None = None,
        module_root: str | None = None,
        source_root: str | None = None,
        include_stale: bool = False,
    ) -> ClassResolutionResult:
        """Resolve a class name or FQCN explicitly, distinguishing ambiguous vs not_found."""
        fresh_sql = self._freshness_clause(include_stale)
        with self._connect() as conn:
            cls_row, status, candidates = self._lookup_class_row(
                conn,
                class_name,
                fresh_sql=fresh_sql,
                prefer_imports=prefer_imports,
                prefer_package=prefer_package,
                module_root=module_root,
                source_root=source_root,
            )
            if status != "resolved" or cls_row is None:
                return ClassResolutionResult(
                    status=status,
                    query=class_name,
                    fqcn=None,
                    candidate_fqcns=list(dict.fromkeys(c.fqcn for c in candidates)),
                    candidates=candidates,
                    summary=None,
                )
            summary = self._build_class_summary(conn, cls_row)
            return ClassResolutionResult(
                status="resolved",
                query=class_name,
                fqcn=summary.fqcn,
                module_root=summary.module_root,
                source_root=summary.source_root,
                rel_path=summary.rel_path,
                candidate_fqcns=[summary.fqcn],
                candidates=candidates,
                summary=summary,
            )

    def get_related_classes(
        self,
        class_name: str,
        *,
        prefer_imports: list[str] | None = None,
        prefer_package: str | None = None,
        module_root: str | None = None,
        source_root: str | None = None,
        include_stale: bool = False,
    ) -> ClassGraphSummary | None:
        res = self.resolve_class(
            class_name,
            prefer_imports=prefer_imports,
            prefer_package=prefer_package,
            module_root=module_root,
            source_root=source_root,
            include_stale=include_stale,
        )
        return res.summary

    @staticmethod
    def format_prompt_candidates(
        hits: Iterable[MethodSearchHit],
        *,
        max_chars: int = 2000,
    ) -> str:
        """Format compact bounded candidate metadata without exposing raw Java source."""
        lines: list[str] = []
        total_chars = 0
        for hit in hits:
            nav = f" -> {hit.navigates_to}" if hit.navigates_to else ""
            purpose = f" | {hit.purpose[:100]}" if hit.purpose else ""
            line = f"- {hit.class_name}.{hit.signature}: {hit.return_type}{nav}{purpose} [{hit.rel_path}]"
            if total_chars + len(line) + 1 > max_chars:
                break
            lines.append(line)
            total_chars += len(line) + 1
        return "\n".join(lines)
