from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from src.indexing.java_parser import TreeSitterJavaParser
from src.indexing.parser_base import (
    LanguageParser,
    ParsedFileResult,
    derive_module_and_source_root,
)


SCHEMA_VERSION = "3"
DEFAULT_IGNORE_DIRS = frozenset({
    ".git",
    ".idea",
    ".vscode",
    ".gradle",
    "target",
    "build",
    "out",
    "node_modules",
    "__pycache__",
})


_GENERIC_IDENTIFIERS: frozenset[str] = frozenset({
    "main", "tostring", "equals", "hashcode", "compareto", "clone",
    "get", "set", "run", "open", "close", "save", "init", "click",
    "submit", "reset", "clear", "load", "build", "render", "update",
    "delete", "create", "find", "check", "verify", "setup", "teardown",
    "execute", "apply", "cancel", "confirm", "back", "next", "done",
    "btn", "button", "input", "label", "title", "header", "footer",
    "driver", "page", "wait", "element", "elements",
})
_GENERIC_LOCATOR_VALUES: frozenset[str] = frozenset({
    "div", "span", "body", "html", "form", "input", "button", "submit",
    "save", "open", "close", "cancel", "confirm", "header", "footer",
})


@dataclass
class IndexStats:
    repo_root: str
    db_path: str
    git_branch: str | None = None
    git_commit_sha: str | None = None
    total_files_scanned: int = 0
    files_added: int = 0
    files_updated: int = 0
    files_unchanged: int = 0
    files_deleted: int = 0
    files_renamed: int = 0
    renamed_pairs: list[tuple[str, str]] = field(default_factory=list)
    failed_renames: list[tuple[str, str]] = field(default_factory=list)
    ambiguous_renames: int = 0
    ambiguous_rename_candidates: list[dict[str, object]] = field(default_factory=list)
    files_errored: int = 0
    recovered_from_interrupted_run: bool = False
    branch_or_commit_changed: bool = False
    schema_rebuilt: bool = False


class RepoIndexer:
    """Incremental tree-sitter-java + SQLite FTS5 repository indexer."""

    def __init__(
        self,
        repo_root: str | Path,
        db_path: str | Path = "logs/repo_index.sqlite",
        *,
        parser: LanguageParser | None = None,
        ignore_dirs: Iterable[str] | None = None,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.db_path = Path(db_path).resolve()
        self.parser: LanguageParser = parser or TreeSitterJavaParser()
        self.ignore_dirs = frozenset(ignore_dirs) if ignore_dirs is not None else DEFAULT_IGNORE_DIRS

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        return conn

    @staticmethod
    def _create_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS index_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS files (
                file_id INTEGER PRIMARY KEY AUTOINCREMENT,
                rel_path TEXT UNIQUE NOT NULL,
                last_parsed_sha TEXT,
                latest_attempted_sha TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                package_name TEXT NOT NULL DEFAULT '',
                module_root TEXT NOT NULL DEFAULT '',
                source_root TEXT NOT NULL DEFAULT '',
                layout_role TEXT NOT NULL DEFAULT 'other',
                parse_status TEXT NOT NULL DEFAULT 'ok',
                error_message TEXT,
                pending_rename_path TEXT,
                indexed_commit_sha TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS classes (
                class_id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
                class_name TEXT NOT NULL,
                fqcn TEXT NOT NULL,
                module_root TEXT NOT NULL DEFAULT '',
                source_root TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'class',
                superclass TEXT,
                interfaces_json TEXT NOT NULL DEFAULT '[]',
                imports_json TEXT NOT NULL DEFAULT '[]',
                composed_types_json TEXT NOT NULL DEFAULT '[]',
                is_page_object INTEGER NOT NULL DEFAULT 0,
                is_component INTEGER NOT NULL DEFAULT 0,
                is_test_class INTEGER NOT NULL DEFAULT 0,
                start_line INTEGER NOT NULL,
                end_line INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS methods (
                method_id INTEGER PRIMARY KEY AUTOINCREMENT,
                class_id INTEGER NOT NULL REFERENCES classes(class_id) ON DELETE CASCADE,
                file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
                class_fqcn TEXT NOT NULL,
                module_root TEXT NOT NULL DEFAULT '',
                source_root TEXT NOT NULL DEFAULT '',
                flow_id TEXT NOT NULL,
                method_name TEXT NOT NULL,
                signature TEXT NOT NULL,
                return_type TEXT NOT NULL DEFAULT 'void',
                parameters_json TEXT NOT NULL DEFAULT '[]',
                purpose TEXT NOT NULL DEFAULT '',
                preconditions_json TEXT NOT NULL DEFAULT '[]',
                postconditions_json TEXT NOT NULL DEFAULT '[]',
                dependencies_json TEXT NOT NULL DEFAULT '[]',
                side_effects_json TEXT NOT NULL DEFAULT '[]',
                required_auth_state TEXT NOT NULL DEFAULT '',
                navigates_to TEXT,
                route_hints_json TEXT NOT NULL DEFAULT '[]',
                call_count INTEGER NOT NULL DEFAULT 0,
                start_line INTEGER NOT NULL,
                end_line INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS locators (
                locator_id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
                class_id INTEGER NOT NULL REFERENCES classes(class_id) ON DELETE CASCADE,
                field_name TEXT NOT NULL,
                strategy TEXT NOT NULL,
                locator_value TEXT NOT NULL,
                raw_expression TEXT NOT NULL DEFAULT '',
                is_parameterized INTEGER NOT NULL DEFAULT 0,
                parameter_count INTEGER NOT NULL DEFAULT 0,
                raw_is_parameterized INTEGER NOT NULL DEFAULT 0,
                raw_parameter_count INTEGER NOT NULL DEFAULT 0,
                constant_ref TEXT,
                resolved_from_constant TEXT,
                source_kind TEXT NOT NULL,
                group_kind TEXT NOT NULL DEFAULT 'single',
                group_id TEXT,
                group_index INTEGER NOT NULL DEFAULT 0,
                line_number INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS constants (
                const_id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
                class_name TEXT NOT NULL,
                class_fqcn TEXT NOT NULL,
                const_key TEXT NOT NULL,
                strategy TEXT NOT NULL,
                const_value TEXT NOT NULL,
                is_parameterized INTEGER NOT NULL DEFAULT 0,
                parameter_count INTEGER NOT NULL DEFAULT 0,
                line_number INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS relations (
                relation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
                source_class TEXT NOT NULL,
                source_fqcn TEXT NOT NULL,
                source_method TEXT,
                relation_type TEXT NOT NULL,
                target_symbol TEXT NOT NULL,
                target_file_hint TEXT,
                receiver_type TEXT,
                arg_count INTEGER
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS methods_fts USING fts5(
                method_id UNINDEXED,
                flow_id,
                class_name,
                method_name,
                signature,
                purpose,
                preconditions,
                postconditions,
                parameters,
                tokenize='unicode61'
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS locators_fts USING fts5(
                locator_id UNINDEXED,
                class_name,
                field_name,
                strategy,
                locator_value,
                resolved_from_constant,
                tokenize='unicode61'
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS classes_fts USING fts5(
                class_id UNINDEXED,
                fqcn,
                class_name,
                package_name,
                layout_role,
                tokenize='unicode61'
            );
            """
        )

    @staticmethod
    def _drop_all(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            DROP TABLE IF EXISTS methods_fts;
            DROP TABLE IF EXISTS locators_fts;
            DROP TABLE IF EXISTS classes_fts;
            DROP TABLE IF EXISTS relations;
            DROP TABLE IF EXISTS constants;
            DROP TABLE IF EXISTS locators;
            DROP TABLE IF EXISTS methods;
            DROP TABLE IF EXISTS classes;
            DROP TABLE IF EXISTS files;
            DROP TABLE IF EXISTS index_meta;
            """
        )

    @staticmethod
    def _get_meta(conn: sqlite3.Connection) -> dict[str, str]:
        try:
            rows = conn.execute("SELECT key, value FROM index_meta").fetchall()
        except sqlite3.OperationalError:
            return {}
        return {str(row["key"]): str(row["value"]) for row in rows}

    @staticmethod
    def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO index_meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def _git_context(self) -> tuple[str | None, str | None]:
        if not (self.repo_root / ".git").exists():
            return None, None
        sha_proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=self.repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        branch_proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=self.repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        sha = sha_proc.stdout.strip() if sha_proc.returncode == 0 else None
        branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else None
        return sha or None, branch or None

    def _git_renames(
        self,
        old_sha: str | None,
        new_sha: str | None,
    ) -> dict[str, str]:
        """Return new_rel_path -> old_rel_path from Git rename detection."""
        if not (self.repo_root / ".git").exists():
            return {}
        renames: dict[str, str] = {}

        commands: list[list[str]] = []
        if old_sha and new_sha and old_sha != new_sha:
            commands.append(
                ["git", "diff", "--name-status", "-M", "--find-renames", old_sha, new_sha]
            )
        commands.append(["git", "diff", "--cached", "--name-status", "-M", "--find-renames"])

        for cmd in commands:
            proc = subprocess.run(
                cmd,
                cwd=self.repo_root,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                continue
            for line in proc.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) >= 3 and parts[0].startswith("R"):
                    old_path = parts[1].replace("\\", "/").strip()
                    new_path = parts[2].replace("\\", "/").strip()
                    if old_path and new_path:
                        renames[new_path] = old_path
        return renames

    @staticmethod
    def _is_distinctive_identifier(sym: str) -> bool:
        s = (sym or "").strip()
        if len(s) < 4:
            return False
        return s.lower() not in _GENERIC_IDENTIFIERS

    @staticmethod
    def _is_distinctive_locator_value(val: str) -> bool:
        v = (val or "").strip()
        if len(v) < 4:
            return False
        return v.lower() not in _GENERIC_LOCATOR_VALUES and v.lower() not in _GENERIC_IDENTIFIERS

    @staticmethod
    def _detect_unstaged_renames(
        conn: sqlite3.Connection,
        *,
        db_by_path: dict[str, sqlite3.Row],
        deleted_paths: list[str],
        added_paths: list[str],
        disk_files: dict[str, tuple[Path, bytes, str, int, int]],
    ) -> tuple[dict[str, str], int, list[dict[str, object]]]:
        """Conservatively match unstaged/edited renames via rarity-weighted multi-signal evidence.

        Design invariants:
        - Directory and package similarity carry ZERO independent weight and cannot justify a rename.
        - A single shared method/symbol (including common boilerplate like `save`, `open`, `close`)
          is never accepted as sufficient evidence.
        - Requires >= 2 distinctive matched symbols AND either >= 2 independent structural categories
          (methods, locator_fields, locator_values, constants) or >= 2 distinctive symbols in the sole
          available category of a single-category file, plus rarity-weighted recall >= 0.25 (or >= 4
          distinctive symbols for large refactored classes).
        - Ties and near-ties (>= 0.85 * top_score) are rejected and exposed in diagnostics.
        """
        clean_filter = (
            "f.parse_status = 'ok' "
            "AND f.last_parsed_sha IS NOT NULL "
            "AND f.latest_attempted_sha = f.last_parsed_sha"
        )
        n_docs_row = conn.execute(
            f"SELECT COUNT(*) FROM files f WHERE {clean_filter}"
        ).fetchone()
        n_docs = max(1, int(n_docs_row[0]) if n_docs_row else 1)

        # Repository-wide document frequency (DF) per (category, symbol) from clean files only
        df: dict[tuple[str, str], int] = {}
        for cat, query in (
            (
                "method",
                f"""
                SELECT DISTINCT m.file_id, m.method_name AS sym
                FROM methods m
                JOIN files f ON f.file_id = m.file_id
                WHERE m.method_name != '<init>' AND {clean_filter}
                """,
            ),
            (
                "loc_field",
                f"""
                SELECT DISTINCT l.file_id, l.field_name AS sym
                FROM locators l
                JOIN files f ON f.file_id = l.file_id
                WHERE l.field_name != '' AND {clean_filter}
                """,
            ),
            (
                "loc_val",
                f"""
                SELECT DISTINCT l.file_id, l.locator_value AS sym
                FROM locators l
                JOIN files f ON f.file_id = l.file_id
                WHERE l.locator_value != '' AND {clean_filter}
                """,
            ),
            (
                "const",
                f"""
                SELECT DISTINCT c.file_id, c.const_key AS sym
                FROM constants c
                JOIN files f ON f.file_id = c.file_id
                WHERE c.const_key != '' AND {clean_filter}
                """,
            ),
        ):
            for r in conn.execute(query).fetchall():
                sym = str(r["sym"] or "")
                if cat == "const":
                    sym = sym.rsplit(".", 1)[-1]
                if sym:
                    df[(cat, sym)] = df.get((cat, sym), 0) + 1

        def _rarity(cat: str, sym: str, distinctive: bool) -> float:
            if not distinctive:
                return 0.1
            return math.log(1.0 + (n_docs + 1.0) / (df.get((cat, sym), 1) + 1.0))

        old_features: dict[str, tuple[set[str], set[str], set[str], set[str], float, int]] = {}
        for old_p in deleted_paths:
            row = db_by_path[old_p]
            fid = int(row["file_id"])
            methods = {
                str(r["method_name"])
                for r in conn.execute("SELECT method_name FROM methods WHERE file_id = ?", (fid,)).fetchall()
                if r["method_name"] and str(r["method_name"]) != "<init>"
            }
            loc_rows = conn.execute(
                "SELECT field_name, locator_value FROM locators WHERE file_id = ?",
                (fid,),
            ).fetchall()
            loc_fields = {str(r["field_name"]) for r in loc_rows if r["field_name"]}
            loc_values = {
                str(r["locator_value"])
                for r in loc_rows
                if r["locator_value"] and len(str(r["locator_value"])) >= 4
            }
            consts = {
                str(r["const_key"]).rsplit(".", 1)[-1]
                for r in conn.execute("SELECT const_key FROM constants WHERE file_id = ?", (fid,)).fetchall()
                if r["const_key"]
            }

            dist_cats = 0
            total_rarity = 0.0
            for cat, syms, pred in (
                ("method", methods, RepoIndexer._is_distinctive_identifier),
                ("loc_field", loc_fields, RepoIndexer._is_distinctive_identifier),
                ("loc_val", loc_values, RepoIndexer._is_distinctive_locator_value),
                ("const", consts, RepoIndexer._is_distinctive_identifier),
            ):
                cat_has_dist = False
                for s in syms:
                    is_dist = pred(s)
                    if is_dist:
                        cat_has_dist = True
                        total_rarity += _rarity(cat, s, True)
                if cat_has_dist:
                    dist_cats += 1
            old_features[old_p] = (methods, loc_fields, loc_values, consts, max(total_rarity, 1e-6), dist_cats)

        new_features: dict[str, tuple[str, set[str]]] = {}
        tok_re = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
        for new_p in added_paths:
            text = disk_files[new_p][1].decode("utf-8", errors="replace")
            tokens = set(tok_re.findall(text))
            new_features[new_p] = (text, tokens)

        scores: dict[tuple[str, str], float] = {}
        for old_p, (methods, loc_fields, loc_values, consts, total_rarity, old_dist_cats) in old_features.items():
            for new_p, (text, tokens) in new_features.items():
                matched_dist_cats = 0
                distinctive_keys: set[tuple[str, str]] = set()
                matched_rarity = 0.0

                for cat, old_set, is_loc_val, pred in (
                    ("method", methods, False, RepoIndexer._is_distinctive_identifier),
                    ("loc_field", loc_fields, False, RepoIndexer._is_distinctive_identifier),
                    ("loc_val", loc_values, True, RepoIndexer._is_distinctive_locator_value),
                    ("const", consts, False, RepoIndexer._is_distinctive_identifier),
                ):
                    matched_syms = {v for v in old_set if v in text} if is_loc_val else (old_set & tokens)
                    cat_dist = False
                    for sym in matched_syms:
                        if pred(sym):
                            cat_dist = True
                            distinctive_keys.add((cat, sym))
                            matched_rarity += _rarity(cat, sym, True)
                        else:
                            matched_rarity += _rarity(cat, sym, False)
                    if cat_dist:
                        matched_dist_cats += 1

                # Multi-signal gate: never match generic boilerplate or a single symbol
                if len(distinctive_keys) < 2:
                    continue
                if matched_dist_cats < 2 and not (old_dist_cats == 1 and len(distinctive_keys) >= 2):
                    continue
                recall = matched_rarity / total_rarity
                if recall < 0.25 and len(distinctive_keys) < 4:
                    continue

                # Score combines rarity-weighted overlap and recall balance (no dir/package credit)
                scores[(old_p, new_p)] = matched_rarity * (1.0 + min(1.0, recall))

        ambiguous_diagnostics: list[dict[str, object]] = []
        ambiguous_old: set[str] = set()
        ambiguous_new: set[str] = set()

        best_for_old: dict[str, str] = {}
        for old_p in deleted_paths:
            cands = sorted(
                [(new_p, sc) for (op, new_p), sc in scores.items() if op == old_p],
                key=lambda item: (-item[1], item[0]),
            )
            if not cands:
                continue
            top_score = cands[0][1]
            if len(cands) > 1 and cands[1][1] >= 0.85 * top_score:
                tied = [np for np, sc in cands if sc >= 0.85 * top_score]
                ambiguous_old.add(old_p)
                ambiguous_new.update(tied)
                ambiguous_diagnostics.append(
                    {
                        "reason": "ambiguous_symbol_overlap",
                        "deleted_paths": [old_p],
                        "added_candidates": sorted(tied),
                    }
                )
            else:
                best_for_old[old_p] = cands[0][0]

        best_for_new: dict[str, str] = {}
        for new_p in added_paths:
            cands = sorted(
                [(old_p, sc) for (old_p, np), sc in scores.items() if np == new_p],
                key=lambda item: (-item[1], item[0]),
            )
            if not cands:
                continue
            top_score = cands[0][1]
            if len(cands) > 1 and cands[1][1] >= 0.85 * top_score:
                tied = [op for op, sc in cands if sc >= 0.85 * top_score]
                ambiguous_new.add(new_p)
                ambiguous_old.update(tied)
                ambiguous_diagnostics.append(
                    {
                        "reason": "ambiguous_symbol_overlap",
                        "deleted_paths": sorted(tied),
                        "added_candidates": [new_p],
                    }
                )
            else:
                best_for_new[new_p] = cands[0][0]

        renames: dict[str, str] = {}
        for new_p, old_p in best_for_new.items():
            if new_p in ambiguous_new or old_p in ambiguous_old:
                continue
            if best_for_old.get(old_p) == new_p:
                renames[new_p] = old_p

        return renames, len(ambiguous_diagnostics), ambiguous_diagnostics

    def _scan_source_files(self) -> dict[str, tuple[Path, bytes, str, int, int]]:
        discovered: dict[str, tuple[Path, bytes, str, int, int]] = {}
        if not self.repo_root.is_dir():
            raise FileNotFoundError(f"Repository root does not exist: {self.repo_root}")

        for path in sorted(self.repo_root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(self.repo_root)
            if any(part in self.ignore_dirs for part in rel.parts[:-1]):
                continue
            rel_posix = rel.as_posix()
            if not self.parser.supports_file(rel_posix):
                continue
            raw_bytes = path.read_bytes()
            sha = hashlib.sha256(raw_bytes).hexdigest()
            stat = path.stat()
            discovered[rel_posix] = (path, raw_bytes, sha, int(stat.st_size), int(stat.st_mtime_ns))
        return discovered

    @staticmethod
    def _delete_fts_for_file(conn: sqlite3.Connection, file_id: int) -> None:
        conn.execute(
            "DELETE FROM methods_fts WHERE method_id IN (SELECT method_id FROM methods WHERE file_id = ?)",
            (file_id,),
        )
        conn.execute(
            "DELETE FROM locators_fts WHERE locator_id IN (SELECT locator_id FROM locators WHERE file_id = ?)",
            (file_id,),
        )
        conn.execute(
            "DELETE FROM classes_fts WHERE class_id IN (SELECT class_id FROM classes WHERE file_id = ?)",
            (file_id,),
        )

    @staticmethod
    def _delete_file_subtree(conn: sqlite3.Connection, file_id: int) -> None:
        RepoIndexer._delete_fts_for_file(conn, file_id)
        conn.execute("DELETE FROM files WHERE file_id = ?", (file_id,))

    @staticmethod
    def _insert_parsed_content(
        conn: sqlite3.Connection,
        file_id: int,
        parsed: ParsedFileResult,
    ) -> None:
        # Derive module_root / source_root consistently even for synthetic ParsedFileResult objects
        mod_root, src_root, _ = derive_module_and_source_root(parsed.rel_path, parsed.package_name)
        if parsed.module_root:
            mod_root = parsed.module_root
        if parsed.source_root:
            src_root = parsed.source_root

        # P2 #7: Key class_id_map by (file_id, fqcn) instead of simple class_name
        class_id_map: dict[tuple[int, str], int] = {}
        for cls in parsed.classes:
            cur = conn.execute(
                """
                INSERT INTO classes(
                    file_id, class_name, fqcn, module_root, source_root, kind, superclass,
                    interfaces_json, imports_json, composed_types_json,
                    is_page_object, is_component, is_test_class,
                    start_line, end_line
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_id,
                    cls.class_name,
                    cls.fqcn,
                    mod_root,
                    src_root,
                    cls.kind,
                    cls.superclass,
                    json.dumps(list(cls.interfaces)),
                    json.dumps(list(cls.imports)),
                    json.dumps(list(cls.composed_types)),
                    int(cls.is_page_object),
                    int(cls.is_component),
                    int(cls.is_test_class),
                    cls.start_line,
                    cls.end_line,
                ),
            )
            class_id = int(cur.lastrowid)
            class_id_map[(file_id, cls.fqcn)] = class_id
            conn.execute(
                "INSERT INTO classes_fts(class_id, fqcn, class_name, package_name, layout_role) VALUES (?, ?, ?, ?, ?)",
                (class_id, cls.fqcn, cls.class_name, parsed.package_name, parsed.layout_role),
            )

        # P2 #7 + exact ownership: never attach unmatched methods/locators to fallback classes
        for method in parsed.methods:
            cid = class_id_map.get((file_id, method.class_fqcn))
            if cid is None:
                continue
            params_payload = [
                {"type": p.type_name, "name": p.name}
                for p in method.parameters
            ]
            cur = conn.execute(
                """
                INSERT INTO methods(
                    class_id, file_id, class_fqcn, module_root, source_root,
                    flow_id, method_name, signature,
                    return_type, parameters_json, purpose,
                    preconditions_json, postconditions_json,
                    dependencies_json, side_effects_json,
                    required_auth_state, navigates_to, route_hints_json,
                    call_count, start_line, end_line
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    cid,
                    file_id,
                    method.class_fqcn,
                    mod_root,
                    src_root,
                    method.flow_id,
                    method.method_name,
                    method.signature,
                    method.return_type,
                    json.dumps(params_payload),
                    method.purpose,
                    json.dumps(list(method.preconditions)),
                    json.dumps(list(method.postconditions)),
                    json.dumps(list(method.dependencies)),
                    json.dumps(list(method.side_effects)),
                    method.required_auth_state,
                    method.navigates_to,
                    json.dumps(list(method.route_hints)),
                    method.start_line,
                    method.end_line,
                ),
            )
            method_id = int(cur.lastrowid)
            params_text = " ".join(f"{p.type_name} {p.name}" for p in method.parameters)
            conn.execute(
                """
                INSERT INTO methods_fts(
                    method_id, flow_id, class_name, method_name, signature,
                    purpose, preconditions, postconditions, parameters
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    method_id,
                    method.flow_id,
                    method.class_name,
                    method.method_name,
                    method.signature,
                    method.purpose,
                    " ".join(method.preconditions),
                    " ".join(method.postconditions),
                    params_text,
                ),
            )

        for loc in parsed.locators:
            cid = class_id_map.get((file_id, loc.class_fqcn))
            if cid is None:
                continue
            raw_expr = loc.raw_expression or loc.locator_value
            cur = conn.execute(
                """
                INSERT INTO locators(
                    file_id, class_id, field_name, strategy, locator_value,
                    raw_expression, is_parameterized, parameter_count,
                    raw_is_parameterized, raw_parameter_count,
                    constant_ref, resolved_from_constant, source_kind,
                    group_kind, group_id, group_index, line_number
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_id,
                    cid,
                    loc.field_name,
                    loc.strategy,
                    loc.locator_value,
                    raw_expr,
                    int(loc.is_parameterized),
                    loc.parameter_count,
                    int(loc.is_parameterized),
                    loc.parameter_count,
                    loc.constant_ref,
                    loc.resolved_from_constant,
                    loc.source_kind,
                    loc.group_kind,
                    loc.group_id,
                    loc.group_index,
                    loc.line_number,
                ),
            )
            locator_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO locators_fts(
                    locator_id, class_name, field_name, strategy,
                    locator_value, resolved_from_constant
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    locator_id,
                    loc.class_name,
                    loc.field_name,
                    loc.strategy,
                    loc.locator_value,
                    loc.resolved_from_constant or "",
                ),
            )

        for const_key, (strategy, val, line_no, is_param, p_count, cls_fqcn) in parsed.constants.items():
            cls_simple = cls_fqcn.rsplit(".", 1)[-1]
            conn.execute(
                """
                INSERT INTO constants(
                    file_id, class_name, class_fqcn, const_key, strategy, const_value,
                    is_parameterized, parameter_count, line_number
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (file_id, cls_simple, cls_fqcn, const_key, strategy, val, int(is_param), p_count, line_no),
            )

        for rel in parsed.relations:
            conn.execute(
                """
                INSERT INTO relations(
                    source_file_id, source_class, source_fqcn, source_method,
                    relation_type, target_symbol, target_file_hint,
                    receiver_type, arg_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_id,
                    rel.source_class,
                    rel.source_fqcn,
                    rel.source_method,
                    rel.relation_type,
                    rel.target_symbol,
                    rel.target_file_hint,
                    rel.receiver_type,
                    rel.arg_count,
                ),
            )

    @staticmethod
    def _clear_parsed_children(conn: sqlite3.Connection, file_id: int) -> None:
        RepoIndexer._delete_fts_for_file(conn, file_id)
        for table, col in (
            ("relations", "source_file_id"),
            ("constants", "file_id"),
            ("locators", "file_id"),
            ("methods", "file_id"),
            ("classes", "file_id"),
        ):
            conn.execute(f"DELETE FROM {table} WHERE {col} = ?", (file_id,))

    def _upsert_file_atomic(
        self,
        conn: sqlite3.Connection,
        *,
        rel_path: str,
        sha256: str,
        size_bytes: int,
        mtime_ns: int,
        parsed: ParsedFileResult,
        git_commit_sha: str | None,
        replace_old_file_id: int | None = None,
    ) -> None:
        """Persist one file atomically; preserve last-known-good snapshot on syntax error."""
        now = datetime.now(timezone.utc).isoformat()
        conn.execute("BEGIN IMMEDIATE;")
        try:
            existing = conn.execute(
                "SELECT file_id, last_parsed_sha FROM files WHERE rel_path = ?",
                (rel_path,),
            ).fetchone()

            if parsed.parse_status == "error":
                # Safeguard #3: preserve last-known-good snapshot, track latest_attempted_sha separately
                if existing is not None:
                    conn.execute(
                        """
                        UPDATE files
                        SET latest_attempted_sha = ?, size_bytes = ?, mtime_ns = ?,
                            parse_status = 'error', error_message = ?,
                            indexed_commit_sha = ?, updated_at = ?
                        WHERE file_id = ?
                        """,
                        (
                            sha256,
                            size_bytes,
                            mtime_ns,
                            parsed.error_message,
                            git_commit_sha,
                            now,
                            int(existing["file_id"]),
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO files(
                            rel_path, last_parsed_sha, latest_attempted_sha,
                            size_bytes, mtime_ns, package_name, module_root, source_root, layout_role,
                            parse_status, error_message, pending_rename_path,
                            indexed_commit_sha, updated_at
                        ) VALUES (?, NULL, ?, ?, ?, '', ?, ?, 'other', 'error', ?, NULL, ?, ?)
                        """,
                        (
                            rel_path,
                            sha256,
                            size_bytes,
                            mtime_ns,
                            parsed.module_root or derive_module_and_source_root(rel_path, "")[0],
                            parsed.source_root or derive_module_and_source_root(rel_path, "")[1],
                            parsed.error_message,
                            git_commit_sha,
                            now,
                        ),
                    )
                conn.commit()
                return

            if replace_old_file_id is not None:
                self._delete_file_subtree(conn, replace_old_file_id)

            mod_root, src_root, _ = derive_module_and_source_root(rel_path, parsed.package_name)
            if parsed.module_root:
                mod_root = parsed.module_root
            if parsed.source_root:
                src_root = parsed.source_root

            if existing is not None:
                file_id = int(existing["file_id"])
                self._clear_parsed_children(conn, file_id)
                conn.execute(
                    """
                    UPDATE files
                    SET last_parsed_sha = ?, latest_attempted_sha = ?,
                        size_bytes = ?, mtime_ns = ?, package_name = ?,
                        module_root = ?, source_root = ?,
                        layout_role = ?, parse_status = 'ok', error_message = NULL,
                        pending_rename_path = NULL,
                        indexed_commit_sha = ?, updated_at = ?
                    WHERE file_id = ?
                    """,
                    (
                        sha256,
                        sha256,
                        size_bytes,
                        mtime_ns,
                        parsed.package_name,
                        mod_root,
                        src_root,
                        parsed.layout_role,
                        git_commit_sha,
                        now,
                        file_id,
                    ),
                )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO files(
                        rel_path, last_parsed_sha, latest_attempted_sha,
                        size_bytes, mtime_ns, package_name, module_root, source_root, layout_role,
                        parse_status, error_message, pending_rename_path,
                        indexed_commit_sha, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ok', NULL, NULL, ?, ?)
                    """,
                    (
                        rel_path,
                        sha256,
                        sha256,
                        size_bytes,
                        mtime_ns,
                        parsed.package_name,
                        mod_root,
                        src_root,
                        parsed.layout_role,
                        git_commit_sha,
                        now,
                    ),
                )
                file_id = int(cur.lastrowid)

            self._insert_parsed_content(conn, file_id, parsed)
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    @staticmethod
    def _record_failed_rename_atomic(
        conn: sqlite3.Connection,
        *,
        old_file_id: int,
        new_rel_path: str,
        new_sha: str,
        size_bytes: int,
        mtime_ns: int,
        error_message: str | None,
        git_commit_sha: str | None,
    ) -> None:
        """P1 #1: Preserve old valid snapshot while recording failed rename attempt."""
        now = datetime.now(timezone.utc).isoformat()
        conn.execute("BEGIN IMMEDIATE;")
        try:
            conn.execute(
                """
                UPDATE files
                SET latest_attempted_sha = ?, size_bytes = ?, mtime_ns = ?,
                    parse_status = 'error', error_message = ?,
                    pending_rename_path = ?, indexed_commit_sha = ?, updated_at = ?
                WHERE file_id = ?
                """,
                (
                    new_sha,
                    size_bytes,
                    mtime_ns,
                    f"Failed rename to {new_rel_path}: {error_message or 'syntax error'}",
                    new_rel_path,
                    git_commit_sha,
                    now,
                    old_file_id,
                ),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    @staticmethod
    def _pick_unique_in_module(
        rows: list[sqlite3.Row],
        *,
        source_module_root: str,
    ) -> sqlite3.Row | None:
        if not rows:
            return None
        same_mod = [r for r in rows if str(r["module_root"] or "") == source_module_root]
        if len(same_mod) == 1:
            return same_mod[0]
        if len(same_mod) > 1:
            return None
        if len(rows) == 1:
            return rows[0]
        return None

    @staticmethod
    def _resolve_target_class_id(
        symbol: str,
        *,
        source_pkg: str,
        source_module_root: str,
        source_imports: list[str],
        classes_by_fqcn: dict[str, list[sqlite3.Row]],
        classes_by_simple: dict[str, list[sqlite3.Row]],
    ) -> int | None:
        if not symbol:
            return None
        if symbol in classes_by_fqcn:
            picked = RepoIndexer._pick_unique_in_module(
                classes_by_fqcn[symbol], source_module_root=source_module_root
            )
            return int(picked["class_id"]) if picked is not None else None

        explicit_rows: list[sqlite3.Row] = []
        wildcard_rows: list[sqlite3.Row] = []
        for imp in source_imports:
            if imp.endswith(f".{symbol}") and not imp.endswith(".*") and imp in classes_by_fqcn:
                explicit_rows.extend(classes_by_fqcn[imp])
            elif imp.endswith(".*"):
                candidate = f"{imp[:-2]}.{symbol}"
                if candidate in classes_by_fqcn:
                    wildcard_rows.extend(classes_by_fqcn[candidate])

        if explicit_rows:
            picked = RepoIndexer._pick_unique_in_module(
                explicit_rows, source_module_root=source_module_root
            )
            return int(picked["class_id"]) if picked is not None else None

        if source_pkg:
            same_pkg = f"{source_pkg}.{symbol}"
            if same_pkg in classes_by_fqcn:
                picked = RepoIndexer._pick_unique_in_module(
                    classes_by_fqcn[same_pkg], source_module_root=source_module_root
                )
                return int(picked["class_id"]) if picked is not None else None

        if wildcard_rows:
            picked = RepoIndexer._pick_unique_in_module(
                wildcard_rows, source_module_root=source_module_root
            )
            return int(picked["class_id"]) if picked is not None else None

        picked = RepoIndexer._pick_unique_in_module(
            classes_by_simple.get(symbol, []), source_module_root=source_module_root
        )
        return int(picked["class_id"]) if picked is not None else None

    @staticmethod
    def _resolve_cross_file_constants_and_calls(conn: sqlite3.Connection) -> None:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            valid_filter = "f.parse_status = 'ok' AND f.latest_attempted_sha = f.last_parsed_sha"

            const_rows = conn.execute(
                f"""
                SELECT c.class_name, c.class_fqcn, c.const_key, c.strategy, c.const_value,
                       c.is_parameterized, c.parameter_count, f.module_root
                FROM constants c
                JOIN files f ON f.file_id = c.file_id
                WHERE {valid_filter}
                """
            ).fetchall()

            by_fqcn_const: dict[str, list[sqlite3.Row]] = {}
            by_simple_const: dict[str, list[sqlite3.Row]] = {}
            by_short: dict[str, list[sqlite3.Row]] = {}
            for row in const_rows:
                full_key = str(row["const_key"])
                const_field = full_key.rsplit(".", 1)[-1]
                simple_key = f"{row['class_name']}.{const_field}"
                by_fqcn_const.setdefault(full_key, []).append(row)
                by_simple_const.setdefault(simple_key, []).append(row)
                by_short.setdefault(const_field, []).append(row)

            # P1 #2: Recompute ALL constant-backed locators from raw_expression and clear stale values
            loc_rows = conn.execute(
                f"""
                SELECT l.locator_id, l.field_name, l.strategy,
                       l.raw_expression, l.raw_is_parameterized, l.raw_parameter_count,
                       l.constant_ref, c.class_name, c.fqcn, c.imports_json, f.package_name, f.module_root
                FROM locators l
                JOIN classes c ON c.class_id = l.class_id
                JOIN files f ON f.file_id = l.file_id
                WHERE l.constant_ref IS NOT NULL AND {valid_filter}
                """
            ).fetchall()

            for loc in loc_rows:
                ref = str(loc["constant_ref"] or "").strip()
                imports = json.loads(loc["imports_json"] or "[]")
                pkg = str(loc["package_name"] or "")
                loc_mod = str(loc["module_root"] or "")
                match: sqlite3.Row | None = None

                if ref in by_fqcn_const:
                    match = RepoIndexer._pick_unique_in_module(by_fqcn_const[ref], source_module_root=loc_mod)
                elif "." in ref:
                    cls_part, const_part = ref.rsplit(".", 1)
                    explicit_const: list[sqlite3.Row] = []
                    wildcard_const: list[sqlite3.Row] = []
                    for imp in imports:
                        if imp.endswith(f".{cls_part}") and not imp.endswith(".*"):
                            explicit_const.extend(by_fqcn_const.get(f"{imp}.{const_part}", []))
                        elif imp.endswith(".*"):
                            wildcard_const.extend(by_fqcn_const.get(f"{imp[:-2]}.{cls_part}.{const_part}", []))
                    if explicit_const:
                        match = RepoIndexer._pick_unique_in_module(explicit_const, source_module_root=loc_mod)
                    if match is None and pkg:
                        match = RepoIndexer._pick_unique_in_module(
                            by_fqcn_const.get(f"{pkg}.{cls_part}.{const_part}", []),
                            source_module_root=loc_mod,
                        )
                    if match is None and wildcard_const:
                        match = RepoIndexer._pick_unique_in_module(wildcard_const, source_module_root=loc_mod)
                    if match is None:
                        match = RepoIndexer._pick_unique_in_module(
                            by_simple_const.get(ref, []), source_module_root=loc_mod
                        )
                else:
                    same_cls = f"{loc['fqcn']}.{ref}"
                    if same_cls in by_fqcn_const:
                        match = RepoIndexer._pick_unique_in_module(by_fqcn_const[same_cls], source_module_root=loc_mod)
                    else:
                        imp_matches: list[sqlite3.Row] = []
                        for imp in imports:
                            if imp.endswith(f".{ref}"):
                                imp_matches.extend(by_fqcn_const.get(imp, []))
                        if imp_matches:
                            match = RepoIndexer._pick_unique_in_module(imp_matches, source_module_root=loc_mod)
                        if match is None:
                            match = RepoIndexer._pick_unique_in_module(by_short.get(ref, []), source_module_root=loc_mod)

                if match is not None:
                    resolved_val = str(match["const_value"])
                    resolved_key = f"{match['class_name']}.{str(match['const_key']).rsplit('.', 1)[-1]}"
                    is_param = int(match["is_parameterized"])
                    param_count = int(match["parameter_count"])
                else:
                    # Constant was deleted, renamed, or source broken -> clear stale resolution
                    resolved_val = str(loc["raw_expression"])
                    resolved_key = None
                    is_param = int(loc["raw_is_parameterized"])
                    param_count = int(loc["raw_parameter_count"])

                conn.execute(
                    """
                    UPDATE locators
                    SET locator_value = ?, is_parameterized = ?, parameter_count = ?,
                        resolved_from_constant = ?
                    WHERE locator_id = ?
                    """,
                    (resolved_val, is_param, param_count, resolved_key, int(loc["locator_id"])),
                )
                conn.execute(
                    "DELETE FROM locators_fts WHERE locator_id = ?",
                    (int(loc["locator_id"]),),
                )
                conn.execute(
                    """
                    INSERT INTO locators_fts(
                        locator_id, class_name, field_name, strategy,
                        locator_value, resolved_from_constant
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(loc["locator_id"]),
                        str(loc["class_name"]),
                        str(loc["field_name"]),
                        str(loc["strategy"]),
                        resolved_val,
                        resolved_key or "",
                    ),
                )

            # P2 #8: Physical class_id & receiver-scoped call_count attribution
            conn.execute("UPDATE methods SET call_count = 0")
            class_rows = conn.execute(
                f"""
                SELECT c.class_id, c.class_name, c.fqcn, c.superclass, c.imports_json,
                       f.package_name, f.module_root
                FROM classes c
                JOIN files f ON f.file_id = c.file_id
                WHERE {valid_filter}
                """
            ).fetchall()
            classes_by_id: dict[int, sqlite3.Row] = {int(r["class_id"]): r for r in class_rows}
            classes_by_fqcn: dict[str, list[sqlite3.Row]] = {}
            classes_by_simple: dict[str, list[sqlite3.Row]] = {}
            for r in class_rows:
                classes_by_fqcn.setdefault(str(r["fqcn"]), []).append(r)
                classes_by_simple.setdefault(str(r["class_name"]), []).append(r)

            method_rows = conn.execute(
                f"""
                SELECT m.method_id, m.class_id, m.method_name, m.parameters_json
                FROM methods m
                JOIN files f ON f.file_id = m.file_id
                WHERE {valid_filter}
                """
            ).fetchall()
            methods_by_cid_and_name: dict[tuple[int, str], list[tuple[int, int]]] = {}
            for mr in method_rows:
                pcount = len(json.loads(mr["parameters_json"] or "[]"))
                methods_by_cid_and_name.setdefault(
                    (int(mr["class_id"]), str(mr["method_name"])), []
                ).append((int(mr["method_id"]), pcount))

            call_rows = conn.execute(
                f"""
                SELECT r.source_fqcn, r.target_symbol, r.receiver_type, r.arg_count,
                       c.imports_json, f.package_name, f.module_root
                FROM relations r
                JOIN files f ON f.file_id = r.source_file_id
                LEFT JOIN classes c ON c.file_id = f.file_id AND c.fqcn = r.source_fqcn
                WHERE r.relation_type = 'calls' AND {valid_filter}
                """
            ).fetchall()

            counts_by_method_id: dict[int, int] = {}
            for crow in call_rows:
                receiver = crow["receiver_type"]
                if not receiver:
                    continue
                src_imports = json.loads(crow["imports_json"] or "[]") if crow["imports_json"] else []
                src_pkg = str(crow["package_name"] or "")
                src_mod = str(crow["module_root"] or "")
                target_cid = RepoIndexer._resolve_target_class_id(
                    str(receiver),
                    source_pkg=src_pkg,
                    source_module_root=src_mod,
                    source_imports=src_imports,
                    classes_by_fqcn=classes_by_fqcn,
                    classes_by_simple=classes_by_simple,
                )
                if target_cid is None:
                    continue

                m_name = str(crow["target_symbol"]).rsplit(".", 1)[-1]
                arg_count = crow["arg_count"]

                # Walk inheritance chain (cycle-guarded by physical class_id)
                visited: set[int] = set()
                cur_cid: int | None = target_cid
                matched_ids: list[int] = []
                while cur_cid is not None and cur_cid not in visited:
                    visited.add(cur_cid)
                    candidates = methods_by_cid_and_name.get((cur_cid, m_name), [])
                    if candidates:
                        if arg_count is not None:
                            exact = [mid for mid, pc in candidates if pc == int(arg_count)]
                            if exact:
                                matched_ids = exact
                                break
                        if len(candidates) == 1:
                            matched_ids = [candidates[0][0]]
                            break
                    cls_meta = classes_by_id.get(cur_cid)
                    if cls_meta is None or not cls_meta["superclass"]:
                        break
                    cur_cid = RepoIndexer._resolve_target_class_id(
                        str(cls_meta["superclass"]),
                        source_pkg=str(cls_meta["package_name"] or ""),
                        source_module_root=str(cls_meta["module_root"] or ""),
                        source_imports=json.loads(cls_meta["imports_json"] or "[]"),
                        classes_by_fqcn=classes_by_fqcn,
                        classes_by_simple=classes_by_simple,
                    )

                for mid in matched_ids:
                    counts_by_method_id[mid] = counts_by_method_id.get(mid, 0) + 1

            for mid, cnt in counts_by_method_id.items():
                conn.execute(
                    "UPDATE methods SET call_count = ? WHERE method_id = ?",
                    (cnt, mid),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def index(self) -> IndexStats:
        git_sha, git_branch = self._git_context()
        stats = IndexStats(
            repo_root=str(self.repo_root),
            db_path=str(self.db_path),
            git_branch=git_branch,
            git_commit_sha=git_sha,
        )

        with self._connect() as conn:
            meta = self._get_meta(conn)
            if (
                not meta
                or meta.get("schema_version") != SCHEMA_VERSION
                or meta.get("parser_version") != self.parser.parser_version
            ):
                if meta:
                    stats.schema_rebuilt = True
                conn.execute("BEGIN IMMEDIATE;")
                self._drop_all(conn)
                self._create_schema(conn)
                self._set_meta(conn, "schema_version", SCHEMA_VERSION)
                self._set_meta(conn, "parser_version", self.parser.parser_version)
                self._set_meta(conn, "repo_root", str(self.repo_root))
                conn.commit()
                meta = self._get_meta(conn)

            if meta.get("build_state") == "in_progress":
                stats.recovered_from_interrupted_run = True

            old_sha = meta.get("git_commit_sha")
            old_branch = meta.get("git_branch")
            if (old_sha and git_sha and old_sha != git_sha) or (old_branch and git_branch and old_branch != git_branch):
                stats.branch_or_commit_changed = True

            conn.execute("BEGIN IMMEDIATE;")
            self._set_meta(conn, "build_state", "in_progress")
            conn.commit()

            disk_files = self._scan_source_files()
            stats.total_files_scanned = len(disk_files)

            db_rows = conn.execute(
                "SELECT file_id, rel_path, last_parsed_sha, latest_attempted_sha, parse_status, pending_rename_path FROM files"
            ).fetchall()
            db_by_path = {str(row["rel_path"]): row for row in db_rows}

            deleted_paths = sorted(set(db_by_path) - set(disk_files))
            added_paths = sorted(set(disk_files) - set(db_by_path))

            # Safeguard #5 + P1 #1: Detect renames (pending recovery -> Git -> unique SHA-256)
            git_renames = self._git_renames(old_sha, git_sha)
            detected_renames: dict[str, str] = {}
            matched_old: set[str] = set()
            matched_new: set[str] = set()

            # 0) Carry forward any prior failed rename whose replacement file is still on disk
            for old_path in deleted_paths:
                pending_target = db_by_path[old_path]["pending_rename_path"]
                if (
                    pending_target
                    and str(pending_target) in added_paths
                    and str(pending_target) not in matched_new
                ):
                    detected_renames[str(pending_target)] = old_path
                    matched_old.add(old_path)
                    matched_new.add(str(pending_target))

            # 1) Git rename detection
            for new_path in added_paths:
                if new_path in matched_new:
                    continue
                old_candidate = git_renames.get(new_path)
                if old_candidate and old_candidate in deleted_paths and old_candidate not in matched_old:
                    detected_renames[new_path] = old_candidate
                    matched_old.add(old_candidate)
                    matched_new.add(new_path)

            # 2) Unique SHA-256 matching (refuse ambiguous duplicate-content matches)
            remaining_deleted = [p for p in deleted_paths if p not in matched_old]
            remaining_added = [p for p in added_paths if p not in matched_new]

            deleted_by_sha: dict[str, list[str]] = {}
            for old_path in remaining_deleted:
                sha = str(db_by_path[old_path]["last_parsed_sha"] or db_by_path[old_path]["latest_attempted_sha"])
                deleted_by_sha.setdefault(sha, []).append(old_path)

            added_by_sha: dict[str, list[str]] = {}
            for new_path in remaining_added:
                sha = disk_files[new_path][2]
                added_by_sha.setdefault(sha, []).append(new_path)

            for sha, new_candidates in added_by_sha.items():
                old_candidates = deleted_by_sha.get(sha, [])
                if not old_candidates:
                    continue
                if len(old_candidates) == 1 and len(new_candidates) == 1:
                    old_p = old_candidates[0]
                    new_p = new_candidates[0]
                    detected_renames[new_p] = old_p
                    matched_old.add(old_p)
                    matched_new.add(new_p)
                else:
                    stats.ambiguous_renames += len(new_candidates)
                    stats.ambiguous_rename_candidates.append(
                        {
                            "reason": "duplicate_sha256",
                            "deleted_paths": sorted(old_candidates),
                            "added_candidates": sorted(new_candidates),
                        }
                    )
                    matched_old.update(old_candidates)
                    matched_new.update(new_candidates)

            # 3) Conservative unstaged rename detection via rarity-weighted multi-signal overlap
            unstaged_deleted = [p for p in deleted_paths if p not in matched_old]
            unstaged_added = [p for p in added_paths if p not in matched_new]
            if unstaged_deleted and unstaged_added:
                unstaged_renames, unstaged_ambiguous, unstaged_diags = self._detect_unstaged_renames(
                    conn,
                    db_by_path=db_by_path,
                    deleted_paths=unstaged_deleted,
                    added_paths=unstaged_added,
                    disk_files=disk_files,
                )
                stats.ambiguous_renames += unstaged_ambiguous
                stats.ambiguous_rename_candidates.extend(unstaged_diags)
                for new_p, old_p in unstaged_renames.items():
                    detected_renames[new_p] = old_p
                    matched_old.add(old_p)
                    matched_new.add(new_p)

            # Re-enable truly ambiguous SHA-deleted paths to be purged as deletions (not renames)
            for sha, new_candidates in added_by_sha.items():
                old_candidates = deleted_by_sha.get(sha, [])
                if old_candidates and (len(old_candidates) > 1 or len(new_candidates) > 1):
                    for old_p in old_candidates:
                        if old_p not in detected_renames.values():
                            matched_old.discard(old_p)

            # Purge ONLY truly deleted files (NOT matched rename sources!)
            for old_path in deleted_paths:
                if old_path in matched_old:
                    continue
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    self._delete_file_subtree(conn, int(db_by_path[old_path]["file_id"]))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                stats.files_deleted += 1

            # P1 #1: Parse renamed replacements BEFORE removing old records
            for new_path, old_path in sorted(detected_renames.items()):
                _, raw_bytes, sha256, size_bytes, mtime_ns = disk_files[new_path]
                old_row = db_by_path[old_path]
                old_file_id = int(old_row["file_id"])
                parsed = self.parser.parse_file(new_path, raw_bytes, sha256)
                if parsed.parse_status == "error":
                    self._record_failed_rename_atomic(
                        conn,
                        old_file_id=old_file_id,
                        new_rel_path=new_path,
                        new_sha=sha256,
                        size_bytes=size_bytes,
                        mtime_ns=mtime_ns,
                        error_message=parsed.error_message,
                        git_commit_sha=git_sha,
                    )
                    stats.files_errored += 1
                    stats.failed_renames.append((old_path, new_path))
                else:
                    self._upsert_file_atomic(
                        conn,
                        rel_path=new_path,
                        sha256=sha256,
                        size_bytes=size_bytes,
                        mtime_ns=mtime_ns,
                        parsed=parsed,
                        git_commit_sha=git_sha,
                        replace_old_file_id=old_file_id,
                    )
                    stats.files_renamed += 1
                    stats.renamed_pairs.append((old_path, new_path))

            # Process non-rename additions and edits atomically per file
            for rel_path, (_, raw_bytes, sha256, size_bytes, mtime_ns) in disk_files.items():
                if rel_path in detected_renames:
                    continue
                existing = db_by_path.get(rel_path)
                if existing is not None:
                    same_parsed = str(existing["last_parsed_sha"] or "") == sha256
                    same_attempt = str(existing["latest_attempted_sha"]) == sha256
                    if (
                        same_parsed
                        and same_attempt
                        and str(existing["parse_status"]) == "ok"
                        and not stats.recovered_from_interrupted_run
                    ):
                        stats.files_unchanged += 1
                        continue
                    if same_attempt and str(existing["parse_status"]) == "error" and not stats.recovered_from_interrupted_run:
                        stats.files_errored += 1
                        continue

                parsed = self.parser.parse_file(rel_path, raw_bytes, sha256)
                self._upsert_file_atomic(
                    conn,
                    rel_path=rel_path,
                    sha256=sha256,
                    size_bytes=size_bytes,
                    mtime_ns=mtime_ns,
                    parsed=parsed,
                    git_commit_sha=git_sha,
                )
                if parsed.parse_status == "error":
                    stats.files_errored += 1
                elif existing is not None:
                    stats.files_updated += 1
                else:
                    stats.files_added += 1

            self._resolve_cross_file_constants_and_calls(conn)

            conn.execute("BEGIN IMMEDIATE;")
            self._set_meta(conn, "build_state", "clean")
            self._set_meta(conn, "repo_root", str(self.repo_root))
            self._set_meta(conn, "git_branch", git_branch or "")
            self._set_meta(conn, "git_commit_sha", git_sha or "")
            self._set_meta(conn, "last_indexed_at", datetime.now(timezone.utc).isoformat())
            conn.commit()

        return stats
