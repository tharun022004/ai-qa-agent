from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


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
    is_stale: bool = False
    parse_status: str = "ok"
    last_parsed_sha: str | None = None
    latest_attempted_sha: str = ""


@dataclass(frozen=True)
class LocatorHit:
    locator_id: int
    class_name: str
    field_name: str
    strategy: str
    locator_value: str
    is_parameterized: bool
    parameter_count: int
    resolved_from_constant: str | None
    source_kind: str
    rel_path: str
    line_number: int
    inherited_from: str | None = None
    composed_via: str | None = None
    is_stale: bool = False


@dataclass(frozen=True)
class ClassGraphSummary:
    class_name: str
    fqcn: str
    rel_path: str
    superclass: str | None
    interfaces: list[str] = field(default_factory=list)
    composed_types: list[str] = field(default_factory=list)
    navigates_to: list[str] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    is_stale: bool = False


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
                       parse_status, error_message, layout_role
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
            "layout_role": str(row["layout_role"]),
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
        if not fts_query and not route_hint and not page_hint:
            return []

        fresh_sql = self._freshness_clause(include_stale)
        with self._connect() as conn:
            if fts_query:
                rows = conn.execute(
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
                    (fts_query, max(limit * 6, 30)),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT
                        m.*,
                        c.class_name, c.fqcn, c.is_page_object, c.is_component,
                        f.rel_path, f.parse_status, f.last_parsed_sha, f.latest_attempted_sha,
                        0.0 AS raw_bm25
                    FROM methods m
                    JOIN classes c ON c.class_id = m.class_id
                    JOIN files f ON f.file_id = m.file_id
                    WHERE {fresh_sql}
                    LIMIT ?
                    """,
                    (max(limit * 6, 30),),
                ).fetchall()

        scored: list[MethodSearchHit] = []
        route_norm = (route_hint or "").strip().lower()
        page_norm = (page_hint or "").strip().lower()
        auth_norm = (auth_state or "").strip().lower()

        for row in rows:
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
                elif page_norm in cls_name.lower():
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
            raw_bm25 = float(row["raw_bm25"] or 0.0)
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
            filters.append("c.class_name = ?")
            params.append(class_name)
        if strategy:
            filters.append("l.strategy = ?")
            params.append(strategy)
        params.append(limit)
        where_sql = " AND ".join(filters)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    l.*, c.class_name, f.rel_path,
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
                field_name=str(row["field_name"]),
                strategy=str(row["strategy"]),
                locator_value=str(row["locator_value"]),
                is_parameterized=bool(row["is_parameterized"]),
                parameter_count=int(row["parameter_count"]),
                resolved_from_constant=row["resolved_from_constant"],
                source_kind=str(row["source_kind"]),
                rel_path=str(row["rel_path"]),
                line_number=int(row["line_number"]),
                is_stale=self._row_is_stale(row),
            )
            for row in rows
        ]

    def get_class_locators(
        self,
        class_name: str,
        *,
        include_inherited: bool = True,
        include_composed: bool = True,
        include_stale: bool = False,
    ) -> list[LocatorHit]:
        """Return locators owned by class_name plus inherited BasePage & composed components."""
        fresh_sql = self._freshness_clause(include_stale)
        results: list[LocatorHit] = []
        visited: set[str] = set()
        queue: list[tuple[str, str | None, str | None]] = [(class_name, None, None)]

        with self._connect() as conn:
            while queue:
                current_cls, inherited_from, composed_via = queue.pop(0)
                if not current_cls or current_cls in visited:
                    continue
                visited.add(current_cls)

                cls_row = conn.execute(
                    f"""
                    SELECT c.class_id, c.class_name, c.superclass, c.composed_types_json,
                           f.rel_path, f.parse_status, f.last_parsed_sha, f.latest_attempted_sha
                    FROM classes c
                    JOIN files f ON f.file_id = c.file_id
                    WHERE c.class_name = ? AND {fresh_sql}
                    LIMIT 1
                    """,
                    (current_cls,),
                ).fetchone()
                if cls_row is None:
                    continue

                loc_rows = conn.execute(
                    """
                    SELECT * FROM locators
                    WHERE class_id = ?
                    ORDER BY line_number ASC, locator_id ASC
                    """,
                    (int(cls_row["class_id"]),),
                ).fetchall()
                stale = self._row_is_stale(cls_row)
                for lrow in loc_rows:
                    results.append(
                        LocatorHit(
                            locator_id=int(lrow["locator_id"]),
                            class_name=str(cls_row["class_name"]),
                            field_name=str(lrow["field_name"]),
                            strategy=str(lrow["strategy"]),
                            locator_value=str(lrow["locator_value"]),
                            is_parameterized=bool(lrow["is_parameterized"]),
                            parameter_count=int(lrow["parameter_count"]),
                            resolved_from_constant=lrow["resolved_from_constant"],
                            source_kind=str(lrow["source_kind"]),
                            rel_path=str(cls_row["rel_path"]),
                            line_number=int(lrow["line_number"]),
                            inherited_from=inherited_from,
                            composed_via=composed_via,
                            is_stale=stale,
                        )
                    )

                if include_inherited and cls_row["superclass"]:
                    queue.append((str(cls_row["superclass"]), str(cls_row["superclass"]), composed_via))
                if include_composed:
                    for comp in json.loads(cls_row["composed_types_json"] or "[]"):
                        queue.append((str(comp), inherited_from, str(comp)))
        return results

    def get_related_classes(
        self,
        class_name: str,
        *,
        include_stale: bool = False,
    ) -> ClassGraphSummary | None:
        fresh_sql = self._freshness_clause(include_stale)
        with self._connect() as conn:
            cls_row = conn.execute(
                f"""
                SELECT c.*, f.rel_path, f.parse_status, f.last_parsed_sha, f.latest_attempted_sha
                FROM classes c
                JOIN files f ON f.file_id = c.file_id
                WHERE c.class_name = ? AND {fresh_sql}
                LIMIT 1
                """,
                (class_name,),
            ).fetchone()
            if cls_row is None:
                return None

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
            interfaces=json.loads(cls_row["interfaces_json"] or "[]"),
            composed_types=json.loads(cls_row["composed_types_json"] or "[]"),
            navigates_to=navs,
            methods=[str(m["flow_id"]) for m in method_rows],
            is_stale=self._row_is_stale(cls_row),
        )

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
