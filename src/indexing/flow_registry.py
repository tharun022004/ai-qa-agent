from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, field_validator, model_validator

from src.execution.policy_engine import PolicyEngine


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_UNSET = object()
_NO_CONCURRENCY_CHECK = object()
_TRANSITION_SENTINEL = object()
_STORE_LOCKS_GUARD = threading.Lock()
_STORE_LOCKS: dict[Path, threading.RLock] = {}


@dataclass(frozen=True)
class _AuditTransitionGrant:
    """Internal transition token certifying an audit append originated from FlowRegistryManager."""

    operation: Literal["verify_flow", "rebind_flow"]
    allowed_histories: dict[str, tuple["FlowApprovalAuditEntry", ...]]
    sentinel: object = _TRANSITION_SENTINEL


def _get_store_lock(path: Path) -> threading.RLock:
    resolved = path.resolve()
    with _STORE_LOCKS_GUARD:
        lock = _STORE_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _STORE_LOCKS[resolved] = lock
        return lock


class FlowRegistryError(ValueError):
    """Raised when config/flow_registry.json or verification inputs fail validation."""


def _validate_sha256_hex(value: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError("source_sha256 must be a 64-character lowercase hex SHA-256 digest")
    return value


def _split_csv_or_json_str_list(raw_json: str | None, field_name: str) -> list[str]:
    parsed = json.loads(raw_json or "[]")
    if not isinstance(parsed, list):
        raise ValueError(f"{field_name} must be a JSON array")
    result: list[str] = []
    for item in parsed:
        if not isinstance(item, str):
            raise ValueError(f"{field_name} elements must be strings")
        result.append(item)
    return result


def _norm_terms(values: list[str]) -> tuple[str, ...]:
    return tuple(sorted({item.strip() for item in values if item and item.strip()}))


class FlowExtractedEvidence(BaseModel):
    """Repository-derived Java signature & Javadoc evidence from repo_index.sqlite."""

    model_config = ConfigDict(extra="forbid")

    parameters: list[str] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    postconditions: list[str] = Field(default_factory=list)
    side_effects: list[str] = Field(default_factory=list)
    required_auth_state: str = ""
    extracted_sha256: str

    @field_validator("extracted_sha256")
    @classmethod
    def check_extracted_sha256(cls, value: str) -> str:
        return _validate_sha256_hex(value)


class FlowApprovalAuditEntry(BaseModel):
    """Immutable audit snapshot of a prior verified flow approval or rebinding source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["reverified", "rebound_from"]
    previous_flow_id: str = Field(min_length=1)
    previous_class_name: str = ""
    previous_fqcn: str = ""
    previous_module_root: str = ""
    previous_source_root: str = ""
    previous_method_name: str = ""
    previous_signature: str = Field(min_length=1)
    previous_source_file: str = Field(min_length=1)
    previous_source_sha256: str
    previous_preconditions: tuple[str, ...] = ()
    previous_inputs: tuple[str, ...] = ()
    previous_postconditions: tuple[str, ...] = ()
    previous_side_effects: tuple[str, ...] = ()
    previous_required_auth_state: str = ""
    previous_verified_by: str | None = None
    previous_verified_at: datetime | None = None
    archived_at: datetime

    @field_validator("previous_source_sha256")
    @classmethod
    def check_prev_sha256(cls, value: str) -> str:
        return _validate_sha256_hex(value)

    @model_validator(mode="after")
    def validate_previous_approver(self) -> "FlowApprovalAuditEntry":
        if (
            self.previous_verified_by is not None
            and not PolicyEngine.is_valid_human_approver(self.previous_verified_by)
        ):
            raise ValueError(
                "previous_verified_by cannot be empty or an LLM/agent/system identifier"
            )
        return self


class FlowRegistryEntry(BaseModel):
    """Human-reviewable verified flow contract persisted in config/flow_registry.json."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    flow_id: str = Field(min_length=1)
    class_name: str = Field(min_length=1)
    fqcn: str = Field(min_length=1)
    module_root: str = ""
    source_root: str = ""
    method_name: str = Field(min_length=1)
    signature: str = Field(min_length=1)
    source_file: str = Field(min_length=1)
    source_sha256: str
    preconditions: list[str] = Field(default_factory=list)
    inputs: list[str] = Field(default_factory=list)
    postconditions: list[str] = Field(default_factory=list)
    side_effects: list[str] = Field(default_factory=list)
    required_auth_state: str = ""
    verified: bool = False
    verified_by: str | None = None
    verified_at: datetime | None = None
    stale: bool = False
    rebound_from_flow_id: str | None = None
    approval_history: tuple[FlowApprovalAuditEntry, ...] = Field(default=(), frozen=True)
    extracted_evidence: FlowExtractedEvidence | None = None

    @field_validator("source_sha256")
    @classmethod
    def check_source_sha256(cls, value: str) -> str:
        return _validate_sha256_hex(value)

    @model_validator(mode="after")
    def validate_verification_guard(self) -> "FlowRegistryEntry":
        if self.verified_by is not None and not PolicyEngine.is_valid_human_approver(self.verified_by):
            raise ValueError(
                "verified_by cannot be empty or an LLM/agent/system identifier"
            )
        if self.verified:
            if not PolicyEngine.is_valid_human_approver(self.verified_by):
                raise ValueError("verified=True requires a valid human verified_by identifier")
            if self.verified_at is None:
                raise ValueError("verified=True requires verified_at timestamp")
        return self

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> "FlowRegistryEntry":
        """Preserve approval_history against unauthorized mutation via model_copy()."""
        if update and "approval_history" in update:
            raw_hist = update["approval_history"]
            if not isinstance(raw_hist, (tuple, list)):
                raise FlowRegistryError("approval_history must be an immutable sequence of audit entries")
            validated_hist = tuple(
                FlowApprovalAuditEntry.model_validate(item) for item in raw_hist
            )
            if validated_hist != self.approval_history:
                raise FlowRegistryError(
                    "Audit history integrity violation: approval_history cannot be removed, rewritten, "
                    "or fabricated via model_copy(); use FlowRegistryManager.verify_flow() or rebind_flow()"
                )
            safe_update = dict(update)
            safe_update["approval_history"] = validated_hist
            return super().model_copy(update=safe_update, deep=deep)
        return super().model_copy(update=update, deep=deep)

    def with_appended_audit(
        self,
        audit_entry: FlowApprovalAuditEntry,
        **other_updates: Any,
    ) -> "FlowRegistryEntry":
        """Reject unauthenticated direct audit appends outside FlowRegistryManager transitions."""
        raise FlowRegistryError(
            "Audit provenance violation: arbitrary audit entries cannot be appended directly; "
            "use FlowRegistryManager.verify_flow() or FlowRegistryManager.rebind_flow()"
        )


class FlowRegistryDocument(BaseModel):
    """Top-level schema for config/flow_registry.json."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"] = "1"
    flows: list[FlowRegistryEntry] = Field(default_factory=list)
    _loaded_sha256: str | None = PrivateAttr(default=None)
    _was_loaded: bool = PrivateAttr(default=False)

    @model_validator(mode="after")
    def validate_unique_flow_ids(self) -> "FlowRegistryDocument":
        seen: set[str] = set()
        for entry in self.flows:
            if entry.flow_id in seen:
                raise ValueError(f"Duplicate flow_id in flow registry: {entry.flow_id!r}")
            seen.add(entry.flow_id)
        return self


@dataclass(frozen=True)
class FlowSeedReport:
    registry_path: str
    db_path: str
    total_clean_methods: int = 0
    drafts_added: int = 0
    drafts_refreshed: int = 0
    verified_preserved: int = 0
    verified_marked_stale: int = 0
    drafts_pruned: int = 0
    skipped_malformed: int = 0
    skipped_records: list[dict[str, str]] = field(default_factory=list)
    total_flows: int = 0
    stale_flow_ids: list[str] = field(default_factory=list)


class FlowMatchCriteria(BaseModel):
    """Exact business contract criteria required for Tier 1 compile-time flow reuse."""

    model_config = ConfigDict(extra="forbid")

    preconditions: list[str] = Field(default_factory=list)
    inputs: list[str] = Field(default_factory=list)
    postconditions: list[str] = Field(default_factory=list)
    side_effects: list[str] = Field(default_factory=list)
    required_auth_state: str = ""
    flow_id: str | None = None
    class_name: str | None = None
    fqcn: str | None = None
    method_name: str | None = None


class FlowMatchResult(BaseModel):
    """Explicit match outcome from match_verified_flow()."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["matched", "no_match", "ambiguous"]
    entry: FlowRegistryEntry | None = None
    candidate_flow_ids: list[str] = Field(default_factory=list)
    rejected_reasons: dict[str, str] = Field(default_factory=dict)


class FlowRegistryStore:
    """Safe, deterministic JSON reader and atomic writer for config/flow_registry.json.

    Uses optimistic SHA-256 baseline verification alongside atomic temp-file replacement
    and an in-process per-path RLock so stale read-modify-write races raise
    `FlowRegistryError` instead of silently overwriting concurrent updates.
    (Cross-process concurrent replacement within the brief os.replace window without an
    external lock file remains an explicit limitation on Windows.)
    """

    @staticmethod
    def load(path: str | Path) -> FlowRegistryDocument:
        registry_path = Path(path)
        if not registry_path.exists():
            doc = FlowRegistryDocument()
            doc._loaded_sha256 = None
            doc._was_loaded = True
            return doc
        if registry_path.is_dir():
            raise FlowRegistryError(f"Flow registry path is a directory: {registry_path}")
        try:
            raw_bytes = registry_path.read_bytes()
            raw_text = raw_bytes.decode("utf-8")
            payload = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise FlowRegistryError(
                f"Failed to read malformed flow registry JSON at {registry_path}: {exc}"
            ) from exc
        try:
            doc = FlowRegistryDocument.model_validate(payload)
        except ValidationError as exc:
            raise FlowRegistryError(
                f"Invalid flow registry schema in {registry_path}: {exc}"
            ) from exc
        doc._loaded_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        doc._was_loaded = True
        return doc

    @staticmethod
    def save(
        path: str | Path,
        document: FlowRegistryDocument,
        *,
        expected_sha256: str | None | object = _UNSET,
        _transition_grant: _AuditTransitionGrant | None = None,
    ) -> Path:
        registry_path = Path(path)
        validated = FlowRegistryDocument.model_validate(document.model_dump())
        canonical = FlowRegistryDocument(
            schema_version=validated.schema_version,
            flows=sorted(validated.flows, key=lambda entry: entry.flow_id),
        )
        serialized = canonical.model_dump_json(indent=2) + "\n"
        registry_path.parent.mkdir(parents=True, exist_ok=True)

        if expected_sha256 is not _UNSET:
            baseline_check = expected_sha256
        elif document._was_loaded:
            baseline_check = document._loaded_sha256
        else:
            baseline_check = _NO_CONCURRENCY_CHECK

        lock = _get_store_lock(registry_path)
        tmp_path: str | None = None
        canonical_by_id = {entry.flow_id: entry for entry in canonical.flows}
        with lock:
            if registry_path.exists():
                if registry_path.is_dir():
                    raise FlowRegistryError(f"Flow registry path is a directory: {registry_path}")
                raw_disk = registry_path.read_bytes()
                current_sha256: str | None = hashlib.sha256(raw_disk).hexdigest()
            else:
                raw_disk = None
                current_sha256 = None

            if baseline_check is not _NO_CONCURRENCY_CHECK and current_sha256 != baseline_check:
                raise FlowRegistryError(
                    f"Concurrent modification detected for {registry_path}: "
                    "registry changed on disk since load"
                )

            disk_map: dict[str, FlowRegistryEntry] = {}
            if raw_disk is not None:
                try:
                    disk_doc = FlowRegistryDocument.model_validate(json.loads(raw_disk.decode("utf-8")))
                except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
                    raise FlowRegistryError(
                        f"Refusing to overwrite invalid flow registry at {registry_path}: {exc}"
                    ) from exc
                disk_map = {disk_entry.flow_id: disk_entry for disk_entry in disk_doc.flows}
                for disk_entry in disk_doc.flows:
                    if not disk_entry.approval_history and not disk_entry.verified:
                        continue
                    next_entry = canonical_by_id.get(disk_entry.flow_id)
                    if next_entry is None:
                        raise FlowRegistryError(
                            f"Audit history integrity violation: cannot drop historical or verified entry {disk_entry.flow_id!r}"
                        )
                    prior_len = len(disk_entry.approval_history)
                    is_authorized_rebind_target = (
                        _transition_grant is not None
                        and isinstance(_transition_grant, _AuditTransitionGrant)
                        and _transition_grant.sentinel is _TRANSITION_SENTINEL
                        and _transition_grant.operation == "rebind_flow"
                        and _transition_grant.allowed_histories.get(disk_entry.flow_id)
                        == next_entry.approval_history
                    )
                    if is_authorized_rebind_target:
                        if not next_entry.approval_history or not _is_ordered_subsequence(
                            disk_entry.approval_history, next_entry.approval_history[:-1]
                        ):
                            raise FlowRegistryError(
                                f"Audit history integrity violation on {disk_entry.flow_id!r}: "
                                "existing approval_history entries cannot be removed or reordered"
                            )
                    elif (
                        len(next_entry.approval_history) < prior_len
                        or next_entry.approval_history[:prior_len] != disk_entry.approval_history
                    ):
                        raise FlowRegistryError(
                            f"Audit history integrity violation on {disk_entry.flow_id!r}: "
                            "existing approval_history entries cannot be removed or rewritten"
                        )

            for next_entry in canonical.flows:
                disk_entry = disk_map.get(next_entry.flow_id)
                prior_hist = disk_entry.approval_history if disk_entry is not None else ()
                if len(next_entry.approval_history) > len(prior_hist):
                    _validate_appended_audit_provenance(
                        next_entry=next_entry,
                        prior_hist=prior_hist,
                        disk_entry=disk_entry,
                        disk_map=disk_map,
                        canonical_by_id=canonical_by_id,
                        transition_grant=_transition_grant,
                    )

            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=registry_path.parent,
                    prefix=f".{registry_path.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as tmp_file:
                    tmp_path = tmp_file.name
                    tmp_file.write(serialized)
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())
                os.replace(tmp_path, registry_path)
                tmp_path = None
            except OSError as exc:
                raise FlowRegistryError(
                    f"Failed to write flow registry atomically to {registry_path}: {exc}"
                ) from exc
            finally:
                if tmp_path is not None and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass

        new_sha = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        document._loaded_sha256 = new_sha
        document._was_loaded = True
        return registry_path


_CLEAN_METHOD_SQL = """
    SELECT
        m.flow_id,
        m.class_fqcn,
        m.module_root,
        m.source_root,
        m.method_name,
        m.signature,
        m.parameters_json,
        m.preconditions_json,
        m.postconditions_json,
        m.side_effects_json,
        m.required_auth_state,
        c.class_name,
        f.rel_path,
        f.last_parsed_sha
    FROM methods m
    JOIN classes c ON c.class_id = m.class_id
    JOIN files f ON f.file_id = m.file_id
    WHERE f.parse_status = 'ok'
      AND f.last_parsed_sha IS NOT NULL
      AND f.latest_attempted_sha = f.last_parsed_sha
      AND m.method_name != '<init>'
"""


def _extract_row_evidence(row: sqlite3.Row) -> tuple[list[str], list[str], list[str], list[str], str, FlowExtractedEvidence]:
    params_raw = json.loads(row["parameters_json"] or "[]")
    if not isinstance(params_raw, list):
        raise ValueError("parameters_json must be a JSON array")
    inputs: list[str] = []
    for param in params_raw:
        if not isinstance(param, dict):
            raise ValueError("parameters_json entries must be JSON objects")
        p_name = param.get("name")
        if not isinstance(p_name, str) or not p_name.strip():
            raise ValueError("parameters_json entry is missing a non-empty parameter name")
        inputs.append(p_name.strip())

    preconditions = _split_csv_or_json_str_list(row["preconditions_json"], "preconditions_json")
    postconditions = _split_csv_or_json_str_list(row["postconditions_json"], "postconditions_json")
    side_effects = _split_csv_or_json_str_list(row["side_effects_json"], "side_effects_json")
    raw_auth = row["required_auth_state"]
    if raw_auth is not None and not isinstance(raw_auth, str):
        raise ValueError("required_auth_state must be a string")
    required_auth = raw_auth or ""
    sha = _validate_sha256_hex(str(row["last_parsed_sha"] or ""))
    for col in ("class_name", "class_fqcn", "method_name", "signature", "rel_path"):
        val = row[col]
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"{col} must be a non-empty string")

    evidence = FlowExtractedEvidence(
        parameters=inputs,
        preconditions=preconditions,
        postconditions=postconditions,
        side_effects=side_effects,
        required_auth_state=required_auth,
        extracted_sha256=sha,
    )
    return inputs, preconditions, postconditions, side_effects, required_auth, evidence


def _build_audit_entry(
    previous: FlowRegistryEntry,
    *,
    action: Literal["reverified", "rebound_from"],
    archived_at: datetime,
) -> FlowApprovalAuditEntry:
    return FlowApprovalAuditEntry(
        action=action,
        previous_flow_id=previous.flow_id,
        previous_class_name=previous.class_name,
        previous_fqcn=previous.fqcn,
        previous_module_root=previous.module_root,
        previous_source_root=previous.source_root,
        previous_method_name=previous.method_name,
        previous_signature=previous.signature,
        previous_source_file=previous.source_file,
        previous_source_sha256=previous.source_sha256,
        previous_preconditions=tuple(previous.preconditions),
        previous_inputs=tuple(previous.inputs),
        previous_postconditions=tuple(previous.postconditions),
        previous_side_effects=tuple(previous.side_effects),
        previous_required_auth_state=previous.required_auth_state,
        previous_verified_by=previous.verified_by,
        previous_verified_at=previous.verified_at,
        archived_at=archived_at,
    )


def _historical_snapshot_conflict_field(
    candidate: FlowApprovalAuditEntry,
    reference: FlowApprovalAuditEntry,
) -> str | None:
    """Return the first disagreeing historical snapshot field between two same-identity audit snapshots."""
    if candidate.previous_flow_id != reference.previous_flow_id:
        return "previous_flow_id"
    # Populated-or-required identity/contract comparisons
    for field_name in (
        "previous_class_name",
        "previous_fqcn",
        "previous_method_name",
    ):
        c_val = getattr(candidate, field_name)
        r_val = getattr(reference, field_name)
        if (c_val or r_val) and c_val != r_val:
            return field_name
    for root_field in ("previous_module_root", "previous_source_root"):
        c_root = getattr(candidate, root_field)
        r_root = getattr(reference, root_field)
        if c_root != "" and r_root != "" and c_root != r_root:
            return root_field
    for strict_field in (
        "previous_signature",
        "previous_source_file",
        "previous_source_sha256",
        "previous_preconditions",
        "previous_inputs",
        "previous_postconditions",
        "previous_side_effects",
        "previous_required_auth_state",
        "previous_verified_by",
        "previous_verified_at",
    ):
        if getattr(candidate, strict_field) != getattr(reference, strict_field):
            return strict_field
    return None


def _is_ordered_subsequence(
    subseq: tuple[FlowApprovalAuditEntry, ...],
    full_seq: tuple[FlowApprovalAuditEntry, ...],
) -> bool:
    """Return True iff subseq appears within full_seq in strict non-decreasing order."""
    if len(subseq) > len(full_seq):
        return False
    cursor = 0
    for item in subseq:
        matched = False
        for idx in range(cursor, len(full_seq)):
            if full_seq[idx] == item:
                cursor = idx + 1
                matched = True
                break
        if not matched:
            return False
    return True


def _validate_appended_audit_provenance(
    *,
    next_entry: FlowRegistryEntry,
    prior_hist: tuple[FlowApprovalAuditEntry, ...],
    disk_entry: FlowRegistryEntry | None,
    disk_map: dict[str, FlowRegistryEntry],
    canonical_by_id: dict[str, FlowRegistryEntry],
    transition_grant: _AuditTransitionGrant | None,
) -> None:
    """Ensure newly appended approval_history entries originate from a validated verify_flow or rebind_flow."""
    if (
        transition_grant is None
        or not isinstance(transition_grant, _AuditTransitionGrant)
        or transition_grant.sentinel is not _TRANSITION_SENTINEL
        or transition_grant.allowed_histories.get(next_entry.flow_id) != next_entry.approval_history
    ):
        raise FlowRegistryError(
            f"Audit provenance violation on {next_entry.flow_id!r}: new approval_history entries "
            "may only be generated by FlowRegistryManager.verify_flow() or FlowRegistryManager.rebind_flow()"
        )

    if (
        not next_entry.verified
        or next_entry.stale
        or not PolicyEngine.is_valid_human_approver(next_entry.verified_by)
        or next_entry.verified_at is None
    ):
        raise FlowRegistryError(
            f"Audit provenance violation on {next_entry.flow_id!r}: audit append requires a valid human approval"
        )

    added = next_entry.approval_history[len(prior_hist):]
    for audit_item in added:
        if (
            not PolicyEngine.is_valid_human_approver(audit_item.previous_verified_by)
            or audit_item.previous_verified_at is None
        ):
            raise FlowRegistryError(
                f"Audit provenance violation on {next_entry.flow_id!r}: "
                "appended audit entry must reference a human-verified snapshot"
            )

    if transition_grant.operation == "verify_flow":
        if (
            disk_entry is None
            or not disk_entry.verified
            or len(added) != 1
            or added[0].action != "reverified"
            or added[0] != _build_audit_entry(
                disk_entry, action="reverified", archived_at=next_entry.verified_at
            )
        ):
            raise FlowRegistryError(
                f"Audit provenance violation on {next_entry.flow_id!r}: "
                "re-verification audit entry does not match the prior verified snapshot"
            )
        return

    # rebind_flow transition provenance
    rebound_from = next_entry.rebound_from_flow_id
    if not rebound_from or rebound_from == next_entry.flow_id:
        raise FlowRegistryError(
            f"Audit provenance violation on {next_entry.flow_id!r}: missing valid rebound_from_flow_id"
        )
    old_disk = disk_map.get(rebound_from)
    if (
        old_disk is None
        or not old_disk.verified
        or not old_disk.stale
        or canonical_by_id.get(rebound_from) != old_disk
    ):
        raise FlowRegistryError(
            f"Audit provenance violation on {next_entry.flow_id!r}: "
            "rebind requires preserving an existing verified stale source entry"
        )
    expected_tail = _build_audit_entry(
        old_disk, action="rebound_from", archived_at=next_entry.verified_at
    )
    if next_entry.approval_history[-1] != expected_tail:
        raise FlowRegistryError(
            f"Audit provenance violation on {next_entry.flow_id!r}: "
            "final rebound_from audit entry does not match old source snapshot"
        )
    if next_entry.approval_history[:-1] != old_disk.approval_history:
        raise FlowRegistryError(
            f"Audit provenance violation on {next_entry.flow_id!r}: "
            "rebound audit history must match authoritative source history chronology"
        )
    if prior_hist and not _is_ordered_subsequence(prior_hist, next_entry.approval_history[:-1]):
        raise FlowRegistryError(
            f"Audit provenance violation on {next_entry.flow_id!r}: "
            "existing target audit history is not preserved in authoritative order"
        )
    for hist_item in next_entry.approval_history:
        if (
            not PolicyEngine.is_valid_human_approver(hist_item.previous_verified_by)
            or hist_item.previous_verified_at is None
        ):
            raise FlowRegistryError(
                f"Audit provenance violation on {next_entry.flow_id!r}: "
                "all historical audit entries must reference human-verified snapshots"
            )


def _require_explicit_contract(
    *,
    preconditions: list[str] | None,
    inputs: list[str] | None,
    postconditions: list[str] | None,
    side_effects: list[str] | None,
    required_auth_state: str | None,
    action_label: str,
) -> tuple[list[str], list[str], list[str], list[str], str]:
    missing = [
        name
        for name, val in (
            ("preconditions", preconditions),
            ("inputs", inputs),
            ("postconditions", postconditions),
            ("side_effects", side_effects),
            ("required_auth_state", required_auth_state),
        )
        if val is None
    ]
    if missing:
        raise FlowRegistryError(
            f"Cannot {action_label}: explicit human confirmation required for {', '.join(missing)}"
        )
    return (
        list(preconditions),  # type: ignore[arg-type]
        list(inputs),  # type: ignore[arg-type]
        list(postconditions),  # type: ignore[arg-type]
        list(side_effects),  # type: ignore[arg-type]
        str(required_auth_state),
    )


class FlowRegistryManager:
    """Seeds drafts from repo_index.sqlite, tracks source drift, and records human verifications."""

    @staticmethod
    def _load_clean_methods(db_path: str | Path) -> dict[str, sqlite3.Row]:
        sqlite_path = Path(db_path)
        if not sqlite_path.is_file():
            raise FileNotFoundError(f"Repository index database not found: {sqlite_path}")
        with sqlite3.connect(str(sqlite_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(f"{_CLEAN_METHOD_SQL} ORDER BY m.flow_id ASC").fetchall()

        by_flow_id: dict[str, sqlite3.Row] = {}
        for row in rows:
            fid = str(row["flow_id"])
            if fid in by_flow_id:
                raise FlowRegistryError(
                    f"Duplicate clean flow_id found in repository index: {fid!r}"
                )
            by_flow_id[fid] = row
        return by_flow_id

    @classmethod
    def seed_from_index(
        cls,
        db_path: str | Path,
        registry_path: str | Path,
    ) -> FlowSeedReport:
        clean_by_id = cls._load_clean_methods(db_path)
        existing_doc = FlowRegistryStore.load(registry_path)
        existing_by_id = {entry.flow_id: entry for entry in existing_doc.flows}

        drafts_added = 0
        drafts_refreshed = 0
        verified_preserved = 0
        verified_marked_stale = 0
        drafts_pruned = 0
        skipped_malformed = 0
        skipped_records: list[dict[str, str]] = []
        valid_clean_ids: set[str] = set()
        next_entries: list[FlowRegistryEntry] = []

        for fid, row in clean_by_id.items():
            try:
                inputs, pre, post, side, auth, evidence = _extract_row_evidence(row)
            except (json.JSONDecodeError, TypeError, ValueError, ValidationError) as exc:
                skipped_malformed += 1
                skipped_records.append(
                    {
                        "flow_id": fid,
                        "source_file": str(row["rel_path"] or ""),
                        "reason": str(exc),
                    }
                )
                continue

            valid_clean_ids.add(fid)
            existing = existing_by_id.get(fid)
            if existing is None:
                next_entries.append(
                    FlowRegistryEntry(
                        flow_id=fid,
                        class_name=str(row["class_name"]),
                        fqcn=str(row["class_fqcn"]),
                        module_root=str(row["module_root"] or ""),
                        source_root=str(row["source_root"] or ""),
                        method_name=str(row["method_name"]),
                        signature=str(row["signature"]),
                        source_file=str(row["rel_path"]),
                        source_sha256=evidence.extracted_sha256,
                        preconditions=pre,
                        inputs=inputs,
                        postconditions=post,
                        side_effects=side,
                        required_auth_state=auth,
                        verified=False,
                        verified_by=None,
                        verified_at=None,
                        stale=False,
                        extracted_evidence=evidence,
                    )
                )
                drafts_added += 1
            elif not existing.verified:
                next_entries.append(
                    FlowRegistryEntry(
                        flow_id=fid,
                        class_name=str(row["class_name"]),
                        fqcn=str(row["class_fqcn"]),
                        module_root=str(row["module_root"] or ""),
                        source_root=str(row["source_root"] or ""),
                        method_name=str(row["method_name"]),
                        signature=str(row["signature"]),
                        source_file=str(row["rel_path"]),
                        source_sha256=evidence.extracted_sha256,
                        preconditions=pre,
                        inputs=inputs,
                        postconditions=post,
                        side_effects=side,
                        required_auth_state=auth,
                        verified=False,
                        verified_by=None,
                        verified_at=None,
                        stale=False,
                        rebound_from_flow_id=existing.rebound_from_flow_id,
                        approval_history=tuple(existing.approval_history),
                        extracted_evidence=evidence,
                    )
                )
                drafts_refreshed += 1
            else:
                drifted = (
                    evidence.extracted_sha256 != existing.source_sha256
                    or str(row["signature"]) != existing.signature
                    or str(row["rel_path"]) != existing.source_file
                    or str(row["class_fqcn"]) != existing.fqcn
                    or str(row["module_root"] or "") != existing.module_root
                    or str(row["source_root"] or "") != existing.source_root
                )
                # One-way drift ratchet: once stale=True, never auto-clear even if reverted
                next_stale = existing.stale or drifted
                next_entries.append(
                    existing.model_copy(
                        update={
                            "stale": next_stale,
                            "extracted_evidence": evidence,
                        }
                    )
                )
                if next_stale:
                    verified_marked_stale += 1
                else:
                    verified_preserved += 1

        for existing in existing_doc.flows:
            if existing.flow_id in valid_clean_ids:
                continue
            if existing.verified:
                # Missing, deleted, signature-changed, errored, or malformed in index -> mark stale
                next_entries.append(existing.model_copy(update={"stale": True}))
                verified_marked_stale += 1
            else:
                drafts_pruned += 1

        updated_doc = FlowRegistryDocument(schema_version="1", flows=next_entries)
        saved_path = FlowRegistryStore.save(
            registry_path,
            updated_doc,
            expected_sha256=existing_doc._loaded_sha256,
        )
        stale_ids = sorted(entry.flow_id for entry in next_entries if entry.stale)
        return FlowSeedReport(
            registry_path=str(saved_path),
            db_path=str(Path(db_path).resolve()),
            total_clean_methods=len(clean_by_id),
            drafts_added=drafts_added,
            drafts_refreshed=drafts_refreshed,
            verified_preserved=verified_preserved,
            verified_marked_stale=verified_marked_stale,
            drafts_pruned=drafts_pruned,
            skipped_malformed=skipped_malformed,
            skipped_records=skipped_records,
            total_flows=len(next_entries),
            stale_flow_ids=stale_ids,
        )

    @classmethod
    def verify_flow(
        cls,
        registry_path: str | Path,
        db_path: str | Path,
        flow_id: str,
        *,
        verified_by: str,
        verified_at: datetime | None = None,
        preconditions: list[str] | None = None,
        inputs: list[str] | None = None,
        postconditions: list[str] | None = None,
        side_effects: list[str] | None = None,
        required_auth_state: str | None = None,
    ) -> FlowRegistryEntry:
        if not PolicyEngine.is_valid_human_approver(verified_by):
            raise FlowRegistryError(
                "Human verification rejected: verified_by cannot be empty or an LLM/agent/system identity"
            )

        clean_by_id = cls._load_clean_methods(db_path)
        row = clean_by_id.get(flow_id)
        if row is None:
            raise FlowRegistryError(
                f"Cannot verify flow {flow_id!r}: not cleanly indexed in {db_path}"
            )

        try:
            ext_inputs, ext_pre, ext_post, ext_side, ext_auth, evidence = _extract_row_evidence(row)
        except (json.JSONDecodeError, TypeError, ValueError, ValidationError) as exc:
            raise FlowRegistryError(
                f"Cannot verify flow {flow_id!r}: malformed repository evidence ({exc})"
            ) from exc

        doc = FlowRegistryStore.load(registry_path)
        existing_map = {entry.flow_id: entry for entry in doc.flows}
        existing = existing_map.get(flow_id)

        ts = verified_at or datetime.now(timezone.utc)
        history = list(existing.approval_history) if existing else []

        if existing is not None and existing.stale:
            conf_pre, conf_inputs, conf_post, conf_side, conf_auth = _require_explicit_contract(
                preconditions=preconditions,
                inputs=inputs,
                postconditions=postconditions,
                side_effects=side_effects,
                required_auth_state=required_auth_state,
                action_label=f"re-verify stale flow {flow_id!r}",
            )
            if existing.verified:
                history.append(_build_audit_entry(existing, action="reverified", archived_at=ts))
        else:
            if existing is not None and existing.verified:
                history.append(_build_audit_entry(existing, action="reverified", archived_at=ts))
            conf_pre = list(
                preconditions if preconditions is not None else (existing.preconditions if existing else ext_pre)
            )
            conf_inputs = list(
                inputs if inputs is not None else (existing.inputs if existing else ext_inputs)
            )
            conf_post = list(
                postconditions if postconditions is not None else (existing.postconditions if existing else ext_post)
            )
            conf_side = list(
                side_effects if side_effects is not None else (existing.side_effects if existing else ext_side)
            )
            conf_auth = (
                required_auth_state
                if required_auth_state is not None
                else (existing.required_auth_state if existing else ext_auth)
            )

        verified_entry = FlowRegistryEntry(
            flow_id=flow_id,
            class_name=str(row["class_name"]),
            fqcn=str(row["class_fqcn"]),
            module_root=str(row["module_root"] or ""),
            source_root=str(row["source_root"] or ""),
            method_name=str(row["method_name"]),
            signature=str(row["signature"]),
            source_file=str(row["rel_path"]),
            source_sha256=evidence.extracted_sha256,
            preconditions=conf_pre,
            inputs=conf_inputs,
            postconditions=conf_post,
            side_effects=conf_side,
            required_auth_state=conf_auth,
            verified=True,
            verified_by=verified_by.strip(),
            verified_at=ts,
            stale=False,
            rebound_from_flow_id=existing.rebound_from_flow_id if existing else None,
            approval_history=tuple(history),
            extracted_evidence=evidence,
        )
        existing_map[flow_id] = verified_entry
        grant = (
            _AuditTransitionGrant(
                operation="verify_flow",
                allowed_histories={flow_id: verified_entry.approval_history},
            )
            if len(verified_entry.approval_history) > (len(existing.approval_history) if existing else 0)
            else None
        )
        FlowRegistryStore.save(
            registry_path,
            FlowRegistryDocument(schema_version="1", flows=list(existing_map.values())),
            expected_sha256=doc._loaded_sha256,
            _transition_grant=grant,
        )
        return verified_entry

    @classmethod
    def rebind_flow(
        cls,
        registry_path: str | Path,
        db_path: str | Path,
        old_flow_id: str,
        new_flow_id: str,
        *,
        verified_by: str,
        verified_at: datetime | None = None,
        preconditions: list[str] | None = None,
        inputs: list[str] | None = None,
        postconditions: list[str] | None = None,
        side_effects: list[str] | None = None,
        required_auth_state: str | None = None,
    ) -> FlowRegistryEntry:
        """Explicitly re-bind a previously verified, stale flow to a new clean repository flow_id.

        Preserves the original verified+stale entry verbatim in the registry so historical
        identities are never deleted or overwritten.
        """
        if not PolicyEngine.is_valid_human_approver(verified_by):
            raise FlowRegistryError(
                "Human re-binding rejected: verified_by cannot be empty or an LLM/agent/system identity"
            )

        conf_pre, conf_inputs, conf_post, conf_side, conf_auth = _require_explicit_contract(
            preconditions=preconditions,
            inputs=inputs,
            postconditions=postconditions,
            side_effects=side_effects,
            required_auth_state=required_auth_state,
            action_label=f"rebind flow {old_flow_id!r} -> {new_flow_id!r}",
        )

        if old_flow_id == new_flow_id:
            raise FlowRegistryError(
                f"Cannot rebind flow {old_flow_id!r} to identical flow_id; use verify_flow() to re-verify in place"
            )

        doc = FlowRegistryStore.load(registry_path)
        existing_map = {entry.flow_id: entry for entry in doc.flows}
        old_entry = existing_map.get(old_flow_id)
        if old_entry is None:
            raise FlowRegistryError(f"Cannot rebind flow {old_flow_id!r}: entry does not exist in registry")
        if not old_entry.verified:
            raise FlowRegistryError(
                f"Cannot rebind flow {old_flow_id!r}: old flow must be previously human-verified (verified=True)"
            )
        if not old_entry.stale:
            raise FlowRegistryError(
                f"Cannot rebind flow {old_flow_id!r}: old flow must be marked stale before re-binding"
            )

        conflicting = existing_map.get(new_flow_id)
        old_lineage = {old_flow_id, *(a.previous_flow_id for a in old_entry.approval_history)}
        if old_entry.rebound_from_flow_id:
            old_lineage.add(old_entry.rebound_from_flow_id)

        merged_history: list[FlowApprovalAuditEntry] = []
        if conflicting is not None:
            if conflicting.verified:
                raise FlowRegistryError(
                    f"Ambiguous rebind target {new_flow_id!r}: an independently verified flow already exists"
                )
            if conflicting.rebound_from_flow_id and conflicting.rebound_from_flow_id != old_flow_id:
                raise FlowRegistryError(
                    f"Conflicting rebind lineage on target {new_flow_id!r}: "
                    f"already linked from {conflicting.rebound_from_flow_id!r}"
                )
            if conflicting.approval_history:
                target_lineage = {a.previous_flow_id for a in conflicting.approval_history}
                if not target_lineage.issubset(old_lineage):
                    raise FlowRegistryError(
                        f"Conflicting approval history lineage on target {new_flow_id!r}"
                    )
                # Validate against ONLY already-established audit events in old_entry.approval_history
                # (never invent synthetic audit events from old_entry itself).
                established_events = set(old_entry.approval_history)
                old_by_flow_id: dict[str, list[FlowApprovalAuditEntry]] = {}
                for old_audit in old_entry.approval_history:
                    old_by_flow_id.setdefault(old_audit.previous_flow_id, []).append(old_audit)
                old_current_snapshot = _build_audit_entry(
                    old_entry,
                    action="rebound_from",
                    archived_at=old_entry.verified_at or datetime.now(timezone.utc),
                )

                old_by_key = {
                    (a.action, a.previous_flow_id, a.archived_at): a
                    for a in old_entry.approval_history
                }
                seen_target_keys: dict[tuple[str, str, datetime], FlowApprovalAuditEntry] = {}
                seen_target_verifications: dict[tuple[str, datetime | None], FlowApprovalAuditEntry] = {}
                seen_target_events: set[FlowApprovalAuditEntry] = set()
                order_cursor = 0
                for target_audit in conflicting.approval_history:
                    if (
                        not PolicyEngine.is_valid_human_approver(target_audit.previous_verified_by)
                        or target_audit.previous_verified_at is None
                    ):
                        raise FlowRegistryError(
                            f"Irreconcilable approval history snapshot on target {new_flow_id!r}: "
                            "missing valid human verification provenance"
                        )
                    if target_audit in seen_target_events:
                        raise FlowRegistryError(
                            f"Duplicate approval history event on target {new_flow_id!r}: "
                            f"{target_audit.action!r} at {target_audit.archived_at.isoformat()} for "
                            f"{target_audit.previous_flow_id!r}"
                        )
                    seen_target_events.add(target_audit)
                    key = (target_audit.action, target_audit.previous_flow_id, target_audit.archived_at)
                    existing_target_key = seen_target_keys.get(key)
                    if existing_target_key is not None and _historical_snapshot_conflict_field(target_audit, existing_target_key) is not None:
                        raise FlowRegistryError(
                            f"Irreconcilable internal approval history conflict on target {new_flow_id!r}"
                        )
                    seen_target_keys[key] = target_audit

                    ver_key = (target_audit.previous_flow_id, target_audit.previous_verified_at)
                    existing_ver = seen_target_verifications.get(ver_key)
                    if existing_ver is not None and _historical_snapshot_conflict_field(target_audit, existing_ver) is not None:
                        raise FlowRegistryError(
                            f"Irreconcilable internal approval history conflict on target {new_flow_id!r}"
                        )
                    seen_target_verifications[ver_key] = target_audit

                    prior_match = old_by_key.get(key)
                    if prior_match is not None and prior_match != target_audit:
                        raise FlowRegistryError(
                            f"Irreconcilable approval history snapshot conflict on target {new_flow_id!r} "
                            f"for {target_audit.previous_flow_id!r}"
                        )

                    # First ensure the historical snapshot itself does not disagree with known snapshots
                    snapshot_refs = list(old_by_flow_id.get(target_audit.previous_flow_id, ()))
                    if target_audit.previous_flow_id == old_entry.flow_id:
                        snapshot_refs.append(old_current_snapshot)
                    if not snapshot_refs or not any(
                        _historical_snapshot_conflict_field(target_audit, ref) is None
                        for ref in snapshot_refs
                    ):
                        raise FlowRegistryError(
                            f"Irreconcilable approval history snapshot conflict on target {new_flow_id!r} "
                            f"for {target_audit.previous_flow_id!r}"
                        )

                    # Even when a historical snapshot matches, the specific audit event (action, archived_at,
                    # previous_flow_id, full snapshot) must match an already established event in old_entry.approval_history.
                    if target_audit not in established_events:
                        raise FlowRegistryError(
                            f"Unproven approval history event on target {new_flow_id!r}: "
                            f"{target_audit.action!r} at {target_audit.archived_at.isoformat()} for "
                            f"{target_audit.previous_flow_id!r} does not match an established audit record"
                        )

                    # Enforce strictly preserved chronological subsequence of old_entry.approval_history
                    matched_idx = None
                    for idx in range(order_cursor, len(old_entry.approval_history)):
                        if old_entry.approval_history[idx] == target_audit:
                            matched_idx = idx
                            break
                    if matched_idx is None:
                        raise FlowRegistryError(
                            f"Out-of-order approval history event on target {new_flow_id!r}: "
                            f"target history must be a chronological subsequence of {old_flow_id!r}"
                        )
                    order_cursor = matched_idx + 1

        for other in doc.flows:
            if other.rebound_from_flow_id == old_flow_id:
                raise FlowRegistryError(
                    f"Ambiguous rebind source {old_flow_id!r}: already bound to {other.flow_id!r}"
                )

        clean_by_id = cls._load_clean_methods(db_path)
        row = clean_by_id.get(new_flow_id)
        if row is None:
            raise FlowRegistryError(
                f"Cannot rebind to {new_flow_id!r}: exact target flow_id does not exist in clean repository index"
            )

        try:
            _, _, _, _, _, evidence = _extract_row_evidence(row)
        except (json.JSONDecodeError, TypeError, ValueError, ValidationError) as exc:
            raise FlowRegistryError(
                f"Cannot rebind to {new_flow_id!r}: malformed repository evidence ({exc})"
            ) from exc

        ts = verified_at or datetime.now(timezone.utc)
        # Construct merged historical sequence in the authoritative order of old_entry.approval_history
        merged_history = []
        seen_audits: set[FlowApprovalAuditEntry] = set()
        for item in old_entry.approval_history:
            if item not in seen_audits:
                merged_history.append(item)
                seen_audits.add(item)
        new_audit = _build_audit_entry(old_entry, action="rebound_from", archived_at=ts)
        if new_audit not in seen_audits:
            merged_history.append(new_audit)
        history = tuple(merged_history)

        rebound_entry = FlowRegistryEntry(
            flow_id=new_flow_id,
            class_name=str(row["class_name"]),
            fqcn=str(row["class_fqcn"]),
            module_root=str(row["module_root"] or ""),
            source_root=str(row["source_root"] or ""),
            method_name=str(row["method_name"]),
            signature=str(row["signature"]),
            source_file=str(row["rel_path"]),
            source_sha256=evidence.extracted_sha256,
            preconditions=conf_pre,
            inputs=conf_inputs,
            postconditions=conf_post,
            side_effects=conf_side,
            required_auth_state=conf_auth,
            verified=True,
            verified_by=verified_by.strip(),
            verified_at=ts,
            stale=False,
            rebound_from_flow_id=old_entry.flow_id,
            approval_history=history,
            extracted_evidence=evidence,
        )

        # Preserve old_entry (verified=True, stale=True) and add/promote new_flow_id separately
        existing_map[old_flow_id] = old_entry
        existing_map[new_flow_id] = rebound_entry

        grant = _AuditTransitionGrant(
            operation="rebind_flow",
            allowed_histories={new_flow_id: rebound_entry.approval_history},
        )
        FlowRegistryStore.save(
            registry_path,
            FlowRegistryDocument(schema_version="1", flows=list(existing_map.values())),
            expected_sha256=doc._loaded_sha256,
            _transition_grant=grant,
        )
        return rebound_entry


def match_verified_flow(
    document: FlowRegistryDocument,
    criteria: FlowMatchCriteria,
) -> FlowMatchResult:
    """Strictly match a human-verified, non-stale flow by business contract criteria."""
    req_pre = _norm_terms(criteria.preconditions)
    req_inputs = _norm_terms(criteria.inputs)
    req_post = _norm_terms(criteria.postconditions)
    req_side = _norm_terms(criteria.side_effects)
    req_auth = criteria.required_auth_state.strip().lower()

    eligible: list[FlowRegistryEntry] = []
    rejected: dict[str, str] = {}

    for entry in document.flows:
        if criteria.flow_id and entry.flow_id != criteria.flow_id:
            continue
        if criteria.fqcn and entry.fqcn != criteria.fqcn:
            continue
        if criteria.class_name and entry.class_name != criteria.class_name:
            continue
        if criteria.method_name and entry.method_name != criteria.method_name:
            continue

        if not entry.verified:
            rejected[entry.flow_id] = "unverified"
            continue
        if entry.stale:
            rejected[entry.flow_id] = "stale"
            continue
        if (
            _norm_terms(entry.preconditions) != req_pre
            or _norm_terms(entry.inputs) != req_inputs
            or _norm_terms(entry.postconditions) != req_post
            or _norm_terms(entry.side_effects) != req_side
            or entry.required_auth_state.strip().lower() != req_auth
        ):
            rejected[entry.flow_id] = "contract_mismatch"
            continue
        eligible.append(entry)

    if len(eligible) == 1:
        matched = eligible[0]
        return FlowMatchResult(
            status="matched",
            entry=matched,
            candidate_flow_ids=[matched.flow_id],
            rejected_reasons=rejected,
        )
    if len(eligible) > 1:
        return FlowMatchResult(
            status="ambiguous",
            entry=None,
            candidate_flow_ids=sorted(item.flow_id for item in eligible),
            rejected_reasons=rejected,
        )
    return FlowMatchResult(
        status="no_match",
        entry=None,
        candidate_flow_ids=[],
        rejected_reasons=rejected,
    )
