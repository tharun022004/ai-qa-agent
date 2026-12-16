from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from src.indexing.java_parser import TreeSitterJavaParser
from src.indexing.parser_base import LanguageParser, ParsedFileResult


SCHEMA_VERSION = "1"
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
    ambiguous_renames: int = 0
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
                layout_role TEXT NOT NULL DEFAULT 'other',
                parse_status TEXT NOT NULL DEFAULT 'ok',
                error_message TEXT,
                indexed_commit_sha TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS classes (
                class_id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
                class_name TEXT NOT NULL,
                fqcn TEXT NOT NULL,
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
                is_parameterized INTEGER NOT NULL DEFAULT 0,
                parameter_count INTEGER NOT NULL DEFAULT 0,
                constant_ref TEXT,
                resolved_from_constant TEXT,
                source_kind TEXT NOT NULL,
                line_number INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS constants (
                const_id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
                class_name TEXT NOT NULL,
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
                source_method TEXT,
                relation_type TEXT NOT NULL,
                target_symbol TEXT NOT NULL,
                target_file_hint TEXT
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
        class_id_map: dict[str, int] = {}
        for cls in parsed.classes:
            cur = conn.execute(
                """
                INSERT INTO classes(
                    file_id, class_name, fqcn, kind, superclass,
                    interfaces_json, imports_json, composed_types_json,
                    is_page_object, is_component, is_test_class,
                    start_line, end_line
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_id,
                    cls.class_name,
                    cls.fqcn,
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
            class_id_map[cls.class_name] = class_id
            conn.execute(
                "INSERT INTO classes_fts(class_id, fqcn, class_name, package_name, layout_role) VALUES (?, ?, ?, ?, ?)",
                (class_id, cls.fqcn, cls.class_name, parsed.package_name, parsed.layout_role),
            )

        fallback_class_id = next(iter(class_id_map.values()), None)
        for method in parsed.methods:
            cid = class_id_map.get(method.class_name, fallback_class_id)
            if cid is None:
                continue
            params_payload = [
                {"type": p.type_name, "name": p.name}
                for p in method.parameters
            ]
            cur = conn.execute(
                """
                INSERT INTO methods(
                    class_id, file_id, flow_id, method_name, signature,
                    return_type, parameters_json, purpose,
                    preconditions_json, postconditions_json,
                    dependencies_json, side_effects_json,
                    required_auth_state, navigates_to, route_hints_json,
                    call_count, start_line, end_line
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    cid,
                    file_id,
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
            cid = class_id_map.get(loc.class_name, fallback_class_id)
            if cid is None:
                continue
            cur = conn.execute(
                """
                INSERT INTO locators(
                    file_id, class_id, field_name, strategy, locator_value,
                    is_parameterized, parameter_count, constant_ref,
                    resolved_from_constant, source_kind, line_number
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_id,
                    cid,
                    loc.field_name,
                    loc.strategy,
                    loc.locator_value,
                    int(loc.is_parameterized),
                    loc.parameter_count,
                    loc.constant_ref,
                    loc.resolved_from_constant,
                    loc.source_kind,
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

        for const_key, (strategy, val, line_no, is_param, p_count) in parsed.constants.items():
            cls_name = const_key.split(".", 1)[0]
            conn.execute(
                """
                INSERT INTO constants(
                    file_id, class_name, const_key, strategy, const_value,
                    is_parameterized, parameter_count, line_number
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (file_id, cls_name, const_key, strategy, val, int(is_param), p_count, line_no),
            )

        for rel in parsed.relations:
            conn.execute(
                """
                INSERT INTO relations(
                    source_file_id, source_class, source_method,
                    relation_type, target_symbol, target_file_hint
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    file_id,
                    rel.source_class,
                    rel.source_method,
                    rel.relation_type,
                    rel.target_symbol,
                    rel.target_file_hint,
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
                            size_bytes, mtime_ns, package_name, layout_role,
                            parse_status, error_message, indexed_commit_sha, updated_at
                        ) VALUES (?, NULL, ?, ?, ?, '', 'other', 'error', ?, ?, ?)
                        """,
                        (
                            rel_path,
                            sha256,
                            size_bytes,
                            mtime_ns,
                            parsed.error_message,
                            git_commit_sha,
                            now,
                        ),
                    )
                conn.commit()
                return

            if existing is not None:
                file_id = int(existing["file_id"])
                self._clear_parsed_children(conn, file_id)
                conn.execute(
                    """
                    UPDATE files
                    SET last_parsed_sha = ?, latest_attempted_sha = ?,
                        size_bytes = ?, mtime_ns = ?, package_name = ?,
                        layout_role = ?, parse_status = 'ok', error_message = NULL,
                        indexed_commit_sha = ?, updated_at = ?
                    WHERE file_id = ?
                    """,
                    (
                        sha256,
                        sha256,
                        size_bytes,
                        mtime_ns,
                        parsed.package_name,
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
                        size_bytes, mtime_ns, package_name, layout_role,
                        parse_status, error_message, indexed_commit_sha, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ok', NULL, ?, ?)
                    """,
                    (
                        rel_path,
                        sha256,
                        sha256,
                        size_bytes,
                        mtime_ns,
                        parsed.package_name,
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
    def _resolve_cross_file_constants_and_calls(conn: sqlite3.Connection) -> None:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            const_rows = conn.execute(
                "SELECT class_name, const_key, strategy, const_value, is_parameterized, parameter_count "
                "FROM constants c JOIN files f ON f.file_id = c.file_id WHERE f.parse_status = 'ok'"
            ).fetchall()
            by_full: dict[str, sqlite3.Row] = {}
            by_short: dict[str, list[sqlite3.Row]] = {}
            for row in const_rows:
                key = str(row["const_key"])
                by_full[key] = row
                short = key.split(".", 1)[-1]
                by_short.setdefault(short, []).append(row)

            loc_rows = conn.execute(
                """
                SELECT l.locator_id, c.class_name, l.constant_ref, l.strategy, l.locator_value
                FROM locators l
                JOIN classes c ON c.class_id = l.class_id
                JOIN files f ON f.file_id = l.file_id
                WHERE l.constant_ref IS NOT NULL AND f.parse_status = 'ok'
                """
            ).fetchall()

            for loc in loc_rows:
                ref = str(loc["constant_ref"] or "").strip()
                if not ref:
                    continue
                match: sqlite3.Row | None = None
                if ref in by_full:
                    match = by_full[ref]
                elif "." not in ref:
                    same_cls = f"{loc['class_name']}.{ref}"
                    if same_cls in by_full:
                        match = by_full[same_cls]
                    elif len(by_short.get(ref, [])) == 1:
                        match = by_short[ref][0]
                if match is None:
                    continue
                resolved_val = str(match["const_value"])
                resolved_key = str(match["const_key"])
                conn.execute(
                    """
                    UPDATE locators
                    SET locator_value = ?, is_parameterized = ?, parameter_count = ?,
                        resolved_from_constant = ?
                    WHERE locator_id = ?
                    """,
                    (
                        resolved_val,
                        int(match["is_parameterized"]),
                        int(match["parameter_count"]),
                        resolved_key,
                        int(loc["locator_id"]),
                    ),
                )
                conn.execute(
                    """
                    UPDATE locators_fts
                    SET locator_value = ?, resolved_from_constant = ?
                    WHERE locator_id = ?
                    """,
                    (resolved_val, resolved_key, int(loc["locator_id"])),
                )

            # Recompute method call_count deterministically from current valid call relations
            conn.execute("UPDATE methods SET call_count = 0")
            call_rows = conn.execute(
                """
                SELECT r.target_symbol, COUNT(*) AS cnt
                FROM relations r
                JOIN files f ON f.file_id = r.source_file_id
                WHERE r.relation_type = 'calls' AND f.parse_status = 'ok'
                GROUP BY r.target_symbol
                """
            ).fetchall()
            counts_by_name: dict[str, int] = {}
            for row in call_rows:
                sym = str(row["target_symbol"]).rsplit(".", 1)[-1]
                counts_by_name[sym] = counts_by_name.get(sym, 0) + int(row["cnt"])
            for method_name, cnt in counts_by_name.items():
                conn.execute(
                    "UPDATE methods SET call_count = ? WHERE method_name = ?",
                    (cnt, method_name),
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
                "SELECT file_id, rel_path, last_parsed_sha, latest_attempted_sha, parse_status FROM files"
            ).fetchall()
            db_by_path = {str(row["rel_path"]): row for row in db_rows}

            deleted_paths = sorted(set(db_by_path) - set(disk_files))
            added_paths = sorted(set(disk_files) - set(db_by_path))

            # Safeguard #5: Git rename detection first, then unique SHA-256 matching (never guess duplicates)
            git_renames = self._git_renames(old_sha, git_sha)
            detected_renames: dict[str, str] = {}
            matched_old: set[str] = set()
            matched_new: set[str] = set()

            for new_path in added_paths:
                old_candidate = git_renames.get(new_path)
                if old_candidate and old_candidate in deleted_paths and old_candidate not in matched_old:
                    detected_renames[new_path] = old_candidate
                    matched_old.add(old_candidate)
                    matched_new.add(new_path)

            remaining_deleted = [p for p in deleted_paths if p not in matched_old]
            remaining_added = [p for p in added_paths if p not in matched_new]

            deleted_by_sha: dict[str, list[str]] = {}
            for old_path in remaining_deleted:
                sha = str(db_by_path[old_path]["latest_attempted_sha"])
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

            stats.files_renamed = len(detected_renames)
            stats.renamed_pairs = sorted((old_p, new_p) for new_p, old_p in detected_renames.items())

            # Purge all missing/renamed-source rows atomically before inserting new targets
            for old_path in deleted_paths:
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    self._delete_file_subtree(conn, int(db_by_path[old_path]["file_id"]))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                if old_path not in matched_old:
                    stats.files_deleted += 1

            # Process additions and edits atomically per file
            for rel_path, (_, raw_bytes, sha256, size_bytes, mtime_ns) in disk_files.items():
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
                elif rel_path not in detected_renames:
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
