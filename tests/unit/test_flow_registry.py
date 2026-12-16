from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

import main as cli_main
from src.compiler.compiler import Compiler
from src.compiler.ir_builder import IRBuilder, build_test_workflow_ir
from src.indexing import (
    FlowMatchCriteria,
    FlowRegistryDocument,
    FlowRegistryEntry,
    FlowRegistryError,
    FlowRegistryManager,
    FlowRegistryStore,
    RepoIndexer,
    match_verified_flow,
)
from src.models.action_log import (
    AssertionRecord,
    LocatorMetadata,
    VerifiedActionStep,
    WorkflowExecutionLog,
)
from src.models.ir import IRReusedFlow
from src.models.workflow import WorkflowInput


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sample_verified_log(
    *,
    test_name: str = "standard_login_test",
    page_url: str = "https://example.test/login",
    fill_refs: tuple[str, str] | None = ("USERNAME", "PASSWORD"),
    expected_text: str = "Dashboard",
) -> WorkflowExecutionLog:
    user_locator = LocatorMetadata(
        type="id",
        value="username" if fill_refs else "pay-now",
        stability_score="HIGH",
        rule_tier=1,
    )
    now = datetime.now(timezone.utc)
    if fill_refs is not None:
        pass_locator = LocatorMetadata(
            type="id",
            value="password",
            stability_score="HIGH",
            rule_tier=1,
        )
        steps = [
            VerifiedActionStep(
                step_id=1,
                snapshot_id="snap_1",
                page_url=page_url,
                action="fill",
                locator=user_locator,
                value_ref=fill_refs[0],
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            ),
            VerifiedActionStep(
                step_id=2,
                snapshot_id="snap_1",
                page_url=page_url,
                action="fill",
                locator=pass_locator,
                value_ref=fill_refs[1],
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            ),
        ]
        assert_step_id = 2
    else:
        steps = [
            VerifiedActionStep(
                step_id=1,
                snapshot_id="snap_1",
                page_url=page_url,
                action="click",
                locator=user_locator,
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            )
        ]
        assert_step_id = 1
    assertion = AssertionRecord(
        step_id=assert_step_id,
        cmd="assert_text",
        operator="contains",
        expected=expected_text,
        actual=expected_text,
        passed=True,
        locator=user_locator,
        page_url=page_url,
    )
    return WorkflowExecutionLog(
        execution_id="exec_001",
        test_name=test_name,
        status="COMPLETE",
        start_url=page_url,
        steps=steps,
        assertions=[assertion],
    )


def test_auto_seed_draft_entries_from_clean_index_only(tmp_path: Path, monkeypatch):
    repo = tmp_path / "seed_repo"
    db = tmp_path / "repo_index.sqlite"
    registry = tmp_path / "config/flow_registry.json"

    _write(
        repo / "src/main/java/com/acme/pages/LoginPage.java",
        """
        package com.acme.pages;
        import org.openqa.selenium.WebDriver;

        public class LoginPage {
            public LoginPage(WebDriver driver) {}

            /**
             * Sign in to portal.
             * @precondition login_page_visible
             * @postcondition dashboard_visible
             * @sideEffect authenticated_session_created
             * @auth anonymous
             */
            public void login(String username, String password) {}

            public void openHelp(String topic) {}
        }
        """,
    )
    _write(
        repo / "src/main/java/com/acme/pages/BrokenPage.java",
        "package com.acme.pages; public class BrokenPage { public void brokenMethod( ",
    )

    stats = RepoIndexer(repo, db).index()
    assert stats.files_added == 1
    assert stats.files_errored == 1

    report = FlowRegistryManager.seed_from_index(db, registry)
    assert report.total_clean_methods == 2
    assert report.drafts_added == 2
    assert report.total_flows == 2

    doc = FlowRegistryStore.load(registry)
    assert [entry.flow_id for entry in doc.flows] == sorted(entry.flow_id for entry in doc.flows)

    by_method = {entry.method_name: entry for entry in doc.flows}
    assert set(by_method) == {"login", "openHelp"}  # <init> constructor excluded

    login_entry = by_method["login"]
    assert login_entry.verified is False
    assert login_entry.verified_by is None
    assert login_entry.verified_at is None
    assert login_entry.stale is False
    assert login_entry.inputs == ["username", "password"]
    assert login_entry.preconditions == ["login_page_visible"]
    assert login_entry.postconditions == ["dashboard_visible"]
    assert login_entry.side_effects == ["authenticated_session_created"]
    assert login_entry.required_auth_state == "anonymous"

    # Missing Javadoc metadata must NEVER be invented
    help_entry = by_method["openHelp"]
    assert help_entry.verified is False
    assert help_entry.inputs == ["topic"]
    assert help_entry.preconditions == []
    assert help_entry.postconditions == []
    assert help_entry.side_effects == []
    assert help_entry.required_auth_state == ""

    # Verify CLI `--seed-registry` flag on `main.py index` works cleanly
    cli_registry = tmp_path / "cli_registry.json"
    monkeypatch.setattr(
        sys,
        "argv",
        ["main.py", "index", str(repo), "--db", str(db), "--seed-registry", str(cli_registry)],
    )
    assert cli_main.main() == 0
    assert len(FlowRegistryStore.load(cli_registry).flows) == 2


def test_preserve_verified_metadata_and_one_way_stale_drift(tmp_path: Path):
    repo = tmp_path / "drift_repo"
    db = tmp_path / "repo_index.sqlite"
    registry = tmp_path / "config/flow_registry.json"

    login_src = """
        package com.acme;
        public class AuthPage {
            /**
             * @precondition login_visible
             * @postcondition home_visible
             */
            public void login(String user, String pass) {}
            public void tempDraftMethod() {}
        }
    """
    login_file = _write(repo / "src/com/acme/AuthPage.java", login_src)
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)

    verified = FlowRegistryManager.verify_flow(
        registry,
        db,
        "com.acme.AuthPage.login(String,String)",
        verified_by="qa.alice",
        preconditions=["login_visible", "tenant_selected"],
        postconditions=["home_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
    )
    assert verified.verified is True
    assert verified.stale is False

    # 1) Mutate source SHA -> re-index + re-seed marks verified entry stale while keeping human fields
    _write(
        login_file,
        login_src + "\n// edited comment changing SHA\n",
    )
    RepoIndexer(repo, db).index()
    report_drift = FlowRegistryManager.seed_from_index(db, registry)
    assert report_drift.verified_marked_stale == 1
    doc_drifted = FlowRegistryStore.load(registry)
    login_entry = next(e for e in doc_drifted.flows if e.flow_id == "com.acme.AuthPage.login(String,String)")
    assert login_entry.stale is True
    assert login_entry.verified is True
    assert login_entry.verified_by == "qa.alice"
    assert login_entry.preconditions == ["login_visible", "tenant_selected"]
    assert login_entry.side_effects == ["authenticated_session_created"]

    # 2) Reverting source file to original SHA must NOT auto-clear stale on rebuild!
    _write(login_file, login_src)
    RepoIndexer(repo, db).index()
    report_reverted = FlowRegistryManager.seed_from_index(db, registry)
    assert report_reverted.verified_marked_stale == 1
    assert next(
        e for e in FlowRegistryStore.load(registry).flows if e.flow_id == "com.acme.AuthPage.login(String,String)"
    ).stale is True

    # 3) Approver-only verify_flow() MUST NOT clear stale; partial contract must also fail!
    with pytest.raises(FlowRegistryError):
        FlowRegistryManager.verify_flow(
            registry,
            db,
            "com.acme.AuthPage.login(String,String)",
            verified_by="qa.bob",
        )
    with pytest.raises(FlowRegistryError):
        FlowRegistryManager.verify_flow(
            registry,
            db,
            "com.acme.AuthPage.login(String,String)",
            verified_by="qa.bob",
            preconditions=["login_visible", "tenant_selected"],
            inputs=["user", "pass"],
            postconditions=["home_visible"],
            side_effects=["authenticated_session_created"],
            # missing required_auth_state
        )

    # Explicit human confirmation of ALL 5 contract fields clears stale and archives prior approval history
    reverified = FlowRegistryManager.verify_flow(
        registry,
        db,
        "com.acme.AuthPage.login(String,String)",
        verified_by="qa.bob",
        preconditions=["login_visible", "tenant_selected"],
        inputs=["user", "pass"],
        postconditions=["home_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
    )
    assert reverified.stale is False
    assert reverified.verified_by == "qa.bob"
    assert reverified.preconditions == ["login_visible", "tenant_selected"]
    assert len(reverified.approval_history) == 1
    assert reverified.approval_history[0].action == "reverified"
    assert reverified.approval_history[0].previous_verified_by == "qa.alice"
    assert reverified.approval_history[0].previous_preconditions == ("login_visible", "tenant_selected")

    # 4) Syntax error on verified file also triggers stale without deleting verified record
    _write(login_file, "package com.acme; public class AuthPage { broken(")
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    doc_broken = FlowRegistryStore.load(registry)
    by_id = {e.flow_id: e for e in doc_broken.flows}
    assert by_id["com.acme.AuthPage.login(String,String)"].stale is True
    assert "com.acme.AuthPage.tempDraftMethod()" not in by_id  # unverified draft pruned cleanly

    # 5) Method deletion keeps verified flow in registry marked stale
    _write(
        login_file,
        """
        package com.acme;
        public class AuthPage {
            public void otherHelper() {}
        }
        """,
    )
    RepoIndexer(repo, db).index()
    del_report = FlowRegistryManager.seed_from_index(db, registry)
    assert "com.acme.AuthPage.login(String,String)" in del_report.stale_flow_ids
    doc_deleted = FlowRegistryStore.load(registry)
    assert next(
        e for e in doc_deleted.flows if e.flow_id == "com.acme.AuthPage.login(String,String)"
    ).stale is True


def test_rejects_non_human_approvers(tmp_path: Path):
    repo = tmp_path / "approver_repo"
    db = tmp_path / "repo_index.sqlite"
    registry = tmp_path / "config/flow_registry.json"

    f = _write(
        repo / "src/com/acme/HelperPage.java",
        "package com.acme; public class HelperPage { public void submit() {} }",
    )
    sha = _sha256_file(f)
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)

    for bad_id in ("", "llm", "llm:gpt-4", "agent-runner", "model_default", "assistant:bot", "system"):
        with pytest.raises(ValidationError):
            FlowRegistryEntry(
                flow_id="com.acme.HelperPage.submit()",
                class_name="HelperPage",
                fqcn="com.acme.HelperPage",
                method_name="submit",
                signature="submit()",
                source_file="src/com/acme/HelperPage.java",
                source_sha256=sha,
                verified=True,
                verified_by=bad_id,
                verified_at=datetime.now(timezone.utc),
            )
        with pytest.raises(FlowRegistryError):
            FlowRegistryManager.verify_flow(
                registry,
                db,
                "com.acme.HelperPage.submit()",
                verified_by=bad_id,
            )

    # Cannot verify non-existent flow
    with pytest.raises(FlowRegistryError):
        FlowRegistryManager.verify_flow(
            registry,
            db,
            "com.acme.HelperPage.missing()",
            verified_by="qa.alice",
        )


def test_malformed_json_duplicate_flow_ids_and_atomic_write(tmp_path: Path, monkeypatch):
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(FlowRegistryError):
        FlowRegistryStore.load(bad_json)

    sha = "a" * 64
    entry_a = FlowRegistryEntry(
        flow_id="com.acme.BPage.b()",
        class_name="BPage",
        fqcn="com.acme.BPage",
        method_name="b",
        signature="b()",
        source_file="src/com/acme/BPage.java",
        source_sha256=sha,
    )
    entry_b = entry_a.model_copy(update={"flow_id": "com.acme.APage.a()"})

    dup_json = tmp_path / "dup.json"
    dup_json.write_text(
        json.dumps({"schema_version": "1", "flows": [entry_a.model_dump(mode="json"), entry_a.model_dump(mode="json")]}),
        encoding="utf-8",
    )
    with pytest.raises(FlowRegistryError):
        FlowRegistryStore.load(dup_json)

    # Extra unknown field rejected by extra="forbid"
    with pytest.raises(ValidationError):
        FlowRegistryEntry.model_validate({**entry_a.model_dump(mode="json"), "unexpected": 123})

    # Canonical sorting by flow_id on save
    out_json = tmp_path / "flows.json"
    FlowRegistryStore.save(out_json, FlowRegistryDocument(flows=[entry_a, entry_b]))
    loaded = FlowRegistryStore.load(out_json)
    assert [e.flow_id for e in loaded.flows] == ["com.acme.APage.a()", "com.acme.BPage.b()"]
    before_bytes = out_json.read_bytes()

    # Failed atomic replace leaves existing file intact and cleans up temp file
    def _boom(src, dst):
        raise OSError("simulated disk error")

    monkeypatch.setattr("src.indexing.flow_registry.os.replace", _boom)
    with pytest.raises(FlowRegistryError):
        FlowRegistryStore.save(out_json, FlowRegistryDocument(flows=[entry_b]))
    assert out_json.read_bytes() == before_bytes
    leftover_tmps = list(tmp_path.glob(".flows.json.*.tmp"))
    assert leftover_tmps == []

    # Repository baseline config/flow_registry.json loads cleanly
    repo_registry = Path(__file__).resolve().parents[2] / "config" / "flow_registry.json"
    assert FlowRegistryStore.load(repo_registry).schema_version == "1"


def test_source_sha256_uses_file_sha256_not_git_commit_sha(tmp_path: Path):
    repo = tmp_path / "git_sha_repo"
    db = tmp_path / "repo_index.sqlite"
    registry = tmp_path / "config/flow_registry.json"
    repo.mkdir()

    def git(*args: str) -> str:
        proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
        return proc.stdout.strip()

    git("init")
    git("config", "user.email", "qa@example.com")
    git("config", "user.name", "QA")

    java_file = _write(
        repo / "src/com/acme/CartPage.java",
        "package com.acme; public class CartPage { public void addItem(String sku) {} }",
    )
    expected_sha256 = _sha256_file(java_file)
    git("add", ".")
    git("commit", "-m", "initial")

    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    verified = FlowRegistryManager.verify_flow(
        registry,
        db,
        "com.acme.CartPage.addItem(String)",
        verified_by="qa.alice",
    )
    assert verified.source_sha256 == expected_sha256
    assert verified.source_sha256 != git("rev-parse", "HEAD")

    # New Git commit on an unrelated file changes HEAD SHA without changing CartPage's file SHA-256 -> NOT stale
    _write(repo / "README.md", "docs update\n")
    git("add", "README.md")
    git("commit", "-m", "docs")
    RepoIndexer(repo, db).index()
    report = FlowRegistryManager.seed_from_index(db, registry)
    assert report.verified_preserved == 1
    assert report.verified_marked_stale == 0

    # Also verify a mismatched latest_attempted_sha != last_parsed_sha in SQLite triggers stale
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE files SET latest_attempted_sha = 'bad_attempt_sha' WHERE rel_path = 'src/com/acme/CartPage.java'"
        )
        conn.commit()
    stale_report = FlowRegistryManager.seed_from_index(db, registry)
    assert stale_report.verified_marked_stale == 1


def test_ir_builder_tier1_flow_reuse_and_ambiguity_safety(tmp_path: Path):
    sha = "b" * 64
    now = datetime.now(timezone.utc)
    log = _sample_verified_log()

    # Backward compatibility with flow_registry=None
    default_ir = build_test_workflow_ir(log)
    assert default_ir.reused_flows == []

    base_entry = FlowRegistryEntry(
        flow_id="com.acme.LoginPage.login(String,String)",
        class_name="LoginPage",
        fqcn="com.acme.LoginPage",
        method_name="login",
        signature="login(String username, String password)",
        source_file="src/main/java/com/acme/LoginPage.java",
        source_sha256=sha,
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    criteria = FlowMatchCriteria(
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
    )

    # 1) Verified, non-stale, exact match -> reused cleanly in IR
    ir_reused = IRBuilder().build(
        log,
        flow_registry=FlowRegistryDocument(flows=[base_entry]),
        flow_criteria=criteria,
    )
    assert len(ir_reused.reused_flows) == 1
    assert ir_reused.reused_flows[0].flow_id == "com.acme.LoginPage.login(String,String)"
    assert ir_reused.reused_flows[0].source_sha256 == sha

    # 2) Unverified or stale or mismatched contract -> refused (reused_flows=[])
    unverified = base_entry.model_copy(update={"verified": False})
    stale = base_entry.model_copy(update={"stale": True})
    mismatch_side_effect = base_entry.model_copy(update={"side_effects": ["authenticated_session_created", "audit_email"]})
    mismatch_auth = base_entry.model_copy(update={"required_auth_state": "admin"})

    for candidate in (unverified, stale, mismatch_side_effect, mismatch_auth):
        doc = FlowRegistryDocument(flows=[candidate])
        assert match_verified_flow(doc, criteria).status == "no_match"
        ir_blocked = IRBuilder().build(log, flow_registry=doc, flow_criteria=criteria)
        assert ir_blocked.reused_flows == []

    # 3) Ambiguous multi-match -> explicit "ambiguous", never picks first, refuses auto-reuse in IRBuilder
    second_match = base_entry.model_copy(
        update={
            "flow_id": "module-b::com.acme.LoginPage.login(String,String)",
            "module_root": "module-b",
            "source_root": "module-b/src/main/java",
            "source_file": "module-b/src/main/java/com/acme/LoginPage.java",
        }
    )
    amb_doc = FlowRegistryDocument(flows=[base_entry, second_match])
    amb_result = match_verified_flow(amb_doc, criteria)
    assert amb_result.status == "ambiguous"
    assert amb_result.entry is None
    assert amb_result.candidate_flow_ids == [
        "com.acme.LoginPage.login(String,String)",
        "module-b::com.acme.LoginPage.login(String,String)",
    ]
    ir_amb = IRBuilder().build(log, flow_registry=amb_doc, flow_criteria=criteria)
    assert ir_amb.reused_flows == []


def test_explicit_flow_rebinding_transitions_and_guards(tmp_path: Path):
    repo = tmp_path / "rebind_repo"
    db = tmp_path / "repo_index.sqlite"
    registry = tmp_path / "config/flow_registry.json"

    cart_v1 = _write(
        repo / "src/main/java/com/acme/legacy/OldCartPage.java",
        """
        package com.acme.legacy;
        public class OldCartPage {
            public void submitOrder(String cartId) {}
        }
        """,
    )
    _write(
        repo / "src/main/java/com/acme/OtherVerifiedPage.java",
        "package com.acme; public class OtherVerifiedPage { public void noop() {} }",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    FlowRegistryManager.verify_flow(
        registry,
        db,
        "com.acme.legacy.OldCartPage.submitOrder(String)",
        verified_by="qa.alice",
        preconditions=["cart_ready"],
        inputs=["cartId"],
        postconditions=["order_submitted"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )
    FlowRegistryManager.verify_flow(
        registry,
        db,
        "com.acme.OtherVerifiedPage.noop()",
        verified_by="qa.alice",
    )

    # Cannot rebind a non-stale flow
    with pytest.raises(FlowRegistryError):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            "com.acme.legacy.OldCartPage.submitOrder(String)",
            "com.acme.OtherVerifiedPage.noop()",
            verified_by="qa.bob",
            preconditions=["cart_ready"],
            inputs=["cartId"],
            postconditions=["order_submitted"],
            side_effects=["order_created"],
            required_auth_state="authenticated",
        )

    # 1) Signature change -> new flow_id; seeding NEVER auto-rebinds!
    _write(
        cart_v1,
        """
        package com.acme.legacy;
        public class OldCartPage {
            public void submitOrder(String cartId, boolean express) {}
        }
        """,
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    sig_doc = {e.flow_id: e for e in FlowRegistryStore.load(registry).flows}
    assert sig_doc["com.acme.legacy.OldCartPage.submitOrder(String)"].stale is True
    assert sig_doc["com.acme.legacy.OldCartPage.submitOrder(String,boolean)"].verified is False

    # Rebind guards: reject non-human approver, missing contract field, missing target, verified conflict
    with pytest.raises(FlowRegistryError):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            "com.acme.legacy.OldCartPage.submitOrder(String)",
            "com.acme.legacy.OldCartPage.submitOrder(String,boolean)",
            verified_by="llm:gpt-4",
            preconditions=["cart_ready"],
            inputs=["cartId", "express"],
            postconditions=["order_submitted"],
            side_effects=["order_created"],
            required_auth_state="authenticated",
        )
    with pytest.raises(FlowRegistryError):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            "com.acme.legacy.OldCartPage.submitOrder(String)",
            "com.acme.legacy.OldCartPage.submitOrder(String,boolean)",
            verified_by="qa.bob",
            preconditions=["cart_ready"],
            inputs=["cartId", "express"],
            postconditions=["order_submitted"],
            side_effects=None,
            required_auth_state="authenticated",
        )
    with pytest.raises(FlowRegistryError):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            "com.acme.legacy.OldCartPage.submitOrder(String)",
            "com.acme.OtherVerifiedPage.noop()",  # already independently verified -> ambiguous conflict
            verified_by="qa.bob",
            preconditions=["cart_ready"],
            inputs=["cartId"],
            postconditions=["order_submitted"],
            side_effects=["order_created"],
            required_auth_state="authenticated",
        )

    rebound_sig = FlowRegistryManager.rebind_flow(
        registry,
        db,
        "com.acme.legacy.OldCartPage.submitOrder(String)",
        "com.acme.legacy.OldCartPage.submitOrder(String,boolean)",
        verified_by="qa.bob",
        preconditions=["cart_ready"],
        inputs=["cartId", "express"],
        postconditions=["order_submitted"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )
    assert rebound_sig.verified is True
    assert rebound_sig.stale is False
    assert rebound_sig.rebound_from_flow_id == "com.acme.legacy.OldCartPage.submitOrder(String)"
    assert len(rebound_sig.approval_history) == 1
    assert rebound_sig.approval_history[0].action == "rebound_from"
    assert rebound_sig.approval_history[0].previous_flow_id == "com.acme.legacy.OldCartPage.submitOrder(String)"
    assert rebound_sig.approval_history[0].previous_class_name == "OldCartPage"
    assert rebound_sig.approval_history[0].previous_fqcn == "com.acme.legacy.OldCartPage"
    assert rebound_sig.approval_history[0].previous_method_name == "submitOrder"
    assert rebound_sig.approval_history[0].previous_inputs == ("cartId",)
    assert rebound_sig.approval_history[0].previous_verified_by == "qa.alice"

    # P1: Old entry MUST remain in the registry as verified=True, stale=True
    after_sig_doc = {e.flow_id: e for e in FlowRegistryStore.load(registry).flows}
    assert "com.acme.legacy.OldCartPage.submitOrder(String)" in after_sig_doc
    preserved_old = after_sig_doc["com.acme.legacy.OldCartPage.submitOrder(String)"]
    assert preserved_old.verified is True
    assert preserved_old.stale is True
    assert preserved_old.verified_by == "qa.alice"
    assert preserved_old.inputs == ["cartId"]

    # Duplicate rebinding from same old_flow_id is rejected
    with pytest.raises(FlowRegistryError):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            "com.acme.legacy.OldCartPage.submitOrder(String)",
            "com.acme.OtherVerifiedPage.noop()",
            verified_by="qa.bob",
            preconditions=["cart_ready"],
            inputs=["cartId"],
            postconditions=["order_submitted"],
            side_effects=["order_created"],
            required_auth_state="authenticated",
        )

    # Identical flow_id rebind is rejected cleanly
    with pytest.raises(FlowRegistryError):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            "com.acme.legacy.OldCartPage.submitOrder(String)",
            "com.acme.legacy.OldCartPage.submitOrder(String)",
            verified_by="qa.bob",
            preconditions=["cart_ready"],
            inputs=["cartId"],
            postconditions=["order_submitted"],
            side_effects=["order_created"],
            required_auth_state="authenticated",
        )

    # P2: Unverified stale draft CANNOT be rebound via rebind_flow()
    unverified_stale_doc = FlowRegistryStore.load(registry)
    draft_stale = FlowRegistryEntry(
        flow_id="com.acme.UnverifiedDraftPage.step()",
        class_name="UnverifiedDraftPage",
        fqcn="com.acme.UnverifiedDraftPage",
        method_name="step",
        signature="step()",
        source_file="src/main/java/com/acme/UnverifiedDraftPage.java",
        source_sha256="d" * 64,
        verified=False,
        stale=True,
    )
    FlowRegistryStore.save(
        registry,
        FlowRegistryDocument(flows=[*unverified_stale_doc.flows, draft_stale]),
    )
    with pytest.raises(FlowRegistryError):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            "com.acme.UnverifiedDraftPage.step()",
            "com.acme.legacy.OldCartPage.submitOrder(String,boolean)",
            verified_by="qa.bob",
            preconditions=[],
            inputs=[],
            postconditions=[],
            side_effects=[],
            required_auth_state="",
        )
    # Remove synthetic draft_stale entry cleanly using current disk SHA baseline before continuing chain
    current_sha = FlowRegistryStore.load(registry)._loaded_sha256
    FlowRegistryStore.save(
        registry,
        FlowRegistryDocument(flows=list(unverified_stale_doc.flows)),
        expected_sha256=current_sha,
    )

    # 2) File rename + package change -> rebind preserves ALL prior historical entries in registry
    cart_v1.unlink()
    cart_v2 = _write(
        repo / "src/main/java/com/acme/v2/CheckoutFlowPage.java",
        """
        package com.acme.v2;
        public class CheckoutFlowPage {
            public void submitOrder(String cartId, boolean express) {}
        }
        """,
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    rebound_pkg = FlowRegistryManager.rebind_flow(
        registry,
        db,
        "com.acme.legacy.OldCartPage.submitOrder(String,boolean)",
        "com.acme.v2.CheckoutFlowPage.submitOrder(String,boolean)",
        verified_by="qa.carol",
        preconditions=["cart_ready"],
        inputs=["cartId", "express"],
        postconditions=["order_submitted"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )
    assert rebound_pkg.source_file == "src/main/java/com/acme/v2/CheckoutFlowPage.java"
    assert rebound_pkg.source_sha256 == _sha256_file(cart_v2)
    assert len(rebound_pkg.approval_history) == 2

    # 3) Module / source-root change -> repeated rebind preserves ALL historical identities
    cart_v2.unlink()
    cart_mod = _write(
        repo / "module-checkout/src/main/java/com/acme/v2/CheckoutFlowPage.java",
        """
        package com.acme.v2;
        public class CheckoutFlowPage {
            public void submitOrder(String cartId, boolean express) {}
        }
        """,
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    rebound_mod = FlowRegistryManager.rebind_flow(
        registry,
        db,
        "com.acme.v2.CheckoutFlowPage.submitOrder(String,boolean)",
        "module-checkout::com.acme.v2.CheckoutFlowPage.submitOrder(String,boolean)",
        verified_by="qa.alice",
        preconditions=["cart_ready"],
        inputs=["cartId", "express"],
        postconditions=["order_submitted"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )
    assert rebound_mod.module_root == "module-checkout"
    assert rebound_mod.source_root == "module-checkout/src/main/java"
    assert rebound_mod.source_sha256 == _sha256_file(cart_mod)
    assert len(rebound_mod.approval_history) == 3

    final_by_id = {e.flow_id: e for e in FlowRegistryStore.load(registry).flows}
    for old_fid in (
        "com.acme.legacy.OldCartPage.submitOrder(String)",
        "com.acme.legacy.OldCartPage.submitOrder(String,boolean)",
        "com.acme.v2.CheckoutFlowPage.submitOrder(String,boolean)",
    ):
        assert final_by_id[old_fid].verified is True
        assert final_by_id[old_fid].stale is True
    assert final_by_id["module-checkout::com.acme.v2.CheckoutFlowPage.submitOrder(String,boolean)"].stale is False


def test_malformed_sqlite_evidence_skips_cleanly_without_aborting_seed(tmp_path: Path):
    repo = tmp_path / "malformed_db_repo"
    db = tmp_path / "repo_index.sqlite"
    registry = tmp_path / "config/flow_registry.json"

    _write(
        repo / "src/com/acme/ValidPage.java",
        "package com.acme; public class ValidPage { public void validStep(String item) {} }",
    )
    _write(
        repo / "src/com/acme/BrokenMetaPage.java",
        "package com.acme; public class BrokenMetaPage { public void badMetaStep(String item) {} }",
    )
    _write(
        repo / "src/com/acme/VerifiedTargetPage.java",
        "package com.acme; public class VerifiedTargetPage { public void runFlow(String q) {} }",
    )

    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    FlowRegistryManager.verify_flow(
        registry,
        db,
        "com.acme.VerifiedTargetPage.runFlow(String)",
        verified_by="qa.alice",
    )

    # Corrupt SQLite evidence on BrokenMetaPage & VerifiedTargetPage directly
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE methods SET parameters_json = '{corrupt' WHERE flow_id = 'com.acme.BrokenMetaPage.badMetaStep(String)'"
        )
        conn.execute(
            "UPDATE methods SET preconditions_json = '{\"not\": \"array\"}' WHERE flow_id = 'com.acme.VerifiedTargetPage.runFlow(String)'"
        )
        conn.commit()

    report = FlowRegistryManager.seed_from_index(db, registry)
    assert report.skipped_malformed == 2
    assert {r["flow_id"] for r in report.skipped_records} == {
        "com.acme.BrokenMetaPage.badMetaStep(String)",
        "com.acme.VerifiedTargetPage.runFlow(String)",
    }

    by_id = {e.flow_id: e for e in FlowRegistryStore.load(registry).flows}
    assert "com.acme.ValidPage.validStep(String)" in by_id
    assert "com.acme.BrokenMetaPage.badMetaStep(String)" not in by_id
    assert by_id["com.acme.VerifiedTargetPage.runFlow(String)"].stale is True


def test_ir_reused_flow_strict_sha_and_ir_builder_unrelated_rejection(tmp_path: Path):
    sha = "c" * 64
    now = datetime.now(timezone.utc)

    # 1) Strict 64-char lowercase SHA-256 on IRReusedFlow (rejects uppercase, short, non-hex)
    for bad_sha in ("C" * 64, "c" * 63, "g" * 64, "bad"):
        with pytest.raises(ValidationError):
            IRReusedFlow(
                flow_id="com.acme.LoginPage.login(String,String)",
                fqcn="com.acme.LoginPage",
                method_name="login",
                signature="login(String u, String p)",
                source_file="src/com/acme/LoginPage.java",
                source_sha256=bad_sha,
            )

    verified_login = FlowRegistryEntry(
        flow_id="com.acme.LoginPage.login(String,String)",
        class_name="LoginPage",
        fqcn="com.acme.LoginPage",
        method_name="login",
        signature="login(String username, String password)",
        source_file="src/main/java/com/acme/LoginPage.java",
        source_sha256=sha,
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    doc = FlowRegistryDocument(flows=[verified_login])
    login_criteria = FlowMatchCriteria(
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
    )

    # 2) Unrelated checkout log -> IRBuilder refuses attaching verified login flow
    unrelated_checkout_log = _sample_verified_log(
        test_name="checkout_cart_payment",
        page_url="https://example.test/checkout",
        fill_refs=None,
        expected_text="Order Confirmed",
    )
    ir_unrelated = IRBuilder().build(
        unrelated_checkout_log,
        flow_registry=doc,
        flow_criteria=login_criteria,
    )
    assert ir_unrelated.reused_flows == []

    # 3) Mismatched secret value_refs on /login URL -> rejected
    mismatched_refs_log = _sample_verified_log(
        test_name="login_payment_form",
        page_url="https://example.test/login",
        fill_refs=("CARD_NUMBER", "CVV_CODE"),
        expected_text="Dashboard",
    )
    ir_bad_refs = IRBuilder().build(
        mismatched_refs_log,
        flow_registry=doc,
        flow_criteria=login_criteria,
    )
    assert ir_bad_refs.reused_flows == []

    # 4) Matching WorkflowInput + login log attaches metadata-only binding cleanly (executable=False)
    matching_log = _sample_verified_log()
    matching_workflow = WorkflowInput(
        test_name="standard_login_test",
        start_url="https://example.test/login",
        steps=["Fill username", "Fill password"],
        value_refs=["USERNAME", "PASSWORD"],
        expected_assertions=["Dashboard visible"],
    )
    ir_ok = IRBuilder().build(
        matching_log,
        workflow=matching_workflow,
        flow_registry=doc,
        flow_criteria=login_criteria,
    )
    assert len(ir_ok.reused_flows) == 1
    assert ir_ok.reused_flows[0].binding_mode == "compile_time_metadata"
    assert ir_ok.reused_flows[0].executable is False

    # Conflicting WorkflowInput assertions -> rejected cleanly while Python compilation remains unaffected
    conflicting_workflow = WorkflowInput(
        test_name="standard_login_test",
        start_url="https://example.test/login",
        steps=["Fill username", "Fill password"],
        value_refs=["USERNAME", "PASSWORD"],
        expected_assertions=["Receipt email sent"],
    )
    ir_conflict = IRBuilder().build(
        matching_log,
        workflow=conflicting_workflow,
        flow_registry=doc,
        flow_criteria=login_criteria,
    )
    assert ir_conflict.reused_flows == []

    compiled = Compiler().render(ir_ok, tmp_path / "compiled_out")
    assert compiled


def test_ir_builder_adversarial_flow_binding_cases():
    sha = "d" * 64
    now = datetime.now(timezone.utc)
    verified_login = FlowRegistryEntry(
        flow_id="com.acme.LoginPage.login(String,String)",
        class_name="LoginPage",
        fqcn="com.acme.LoginPage",
        method_name="login",
        signature="login(String username, String password)",
        source_file="src/main/java/com/acme/LoginPage.java",
        source_sha256=sha,
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    doc = FlowRegistryDocument(flows=[verified_login])
    login_criteria = FlowMatchCriteria(
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
    )

    # 1) `login_payment_test` MUST NOT bind login flow merely because both contain `login`
    login_payment_log = _sample_verified_log(
        test_name="login_payment_test",
        page_url="https://example.test/login",
        fill_refs=("USERNAME", "PASSWORD"),
        expected_text="Dashboard",
    )
    assert IRBuilder().build(login_payment_log, flow_registry=doc, flow_criteria=login_criteria).reused_flows == []

    # 2) Only ONE matching input out of multiple required inputs MUST NOT bind
    single_input_step = VerifiedActionStep(
        step_id=1,
        snapshot_id="snap_1",
        page_url="https://example.test/login",
        action="fill",
        locator=LocatorMetadata(type="id", value="username", stability_score="HIGH", rule_tier=1),
        value_ref="USERNAME",
        execution_status="success",
        verification_status="passed",
        timestamp=now,
    )
    partial_log = WorkflowExecutionLog(
        execution_id="exec_partial",
        test_name="standard_login_test",
        status="COMPLETE",
        start_url="https://example.test/login",
        steps=[single_input_step],
        assertions=[
            AssertionRecord(
                step_id=1,
                cmd="assert_text",
                operator="contains",
                expected="Dashboard",
                actual="Dashboard",
                passed=True,
                locator=single_input_step.locator,
                page_url="https://example.test/login",
            )
        ],
    )
    assert IRBuilder().build(partial_log, flow_registry=doc, flow_criteria=login_criteria).reused_flows == []

    # One matching input + one unrelated second input (COUPON_CODE) MUST NOT bind
    partial_mismatched_log = _sample_verified_log(
        test_name="standard_login_test",
        page_url="https://example.test/login",
        fill_refs=("USERNAME", "COUPON_CODE"),
        expected_text="Dashboard",
    )
    assert IRBuilder().build(partial_mismatched_log, flow_registry=doc, flow_criteria=login_criteria).reused_flows == []

    # 3) Matching class identity + contradictory postconditions MUST NOT bind
    contradictory_error_log = _sample_verified_log(
        test_name="standard_login_test",
        page_url="https://example.test/login",
        fill_refs=("USERNAME", "PASSWORD"),
        expected_text="Error: Invalid password for dashboard",
    )
    assert IRBuilder().build(contradictory_error_log, flow_registry=doc, flow_criteria=login_criteria).reused_flows == []

    # 4) Matching assertions ("Dashboard") + unrelated execution evidence (/checkout route & clicks) MUST NOT bind
    unrelated_exec_log = _sample_verified_log(
        test_name="checkout_summary_review",
        page_url="https://example.test/checkout",
        fill_refs=None,
        expected_text="Dashboard",
    )
    assert IRBuilder().build(unrelated_exec_log, flow_registry=doc, flow_criteria=login_criteria).reused_flows == []

    # 5) Legitimate workflow supplying non-secret ordinary value + secret password binds cleanly
    non_secret_user_step = VerifiedActionStep(
        step_id=1,
        snapshot_id="snap_1",
        page_url="https://example.test/login",
        action="fill",
        locator=LocatorMetadata(type="id", value="username-field", stability_score="HIGH", rule_tier=1),
        value="alice@example.test",
        execution_status="success",
        verification_status="passed",
        timestamp=now,
    )
    secret_pass_step = VerifiedActionStep(
        step_id=2,
        snapshot_id="snap_1",
        page_url="https://example.test/login",
        action="fill",
        locator=LocatorMetadata(type="id", value="password-field", stability_score="HIGH", rule_tier=1),
        value_ref="PASSWORD",
        execution_status="success",
        verification_status="passed",
        timestamp=now,
    )
    mixed_login_log = WorkflowExecutionLog(
        execution_id="exec_mixed",
        test_name="standard_login_test",
        status="COMPLETE",
        start_url="https://example.test/login",
        steps=[non_secret_user_step, secret_pass_step],
        assertions=[
            AssertionRecord(
                step_id=2,
                cmd="assert_text",
                operator="contains",
                expected="Dashboard",
                actual="Dashboard",
                passed=True,
                locator=secret_pass_step.locator,
                page_url="https://example.test/login",
            )
        ],
    )
    ir_mixed = IRBuilder().build(mixed_login_log, flow_registry=doc, flow_criteria=login_criteria)
    assert len(ir_mixed.reused_flows) == 1
    assert ir_mixed.reused_flows[0].flow_id == "com.acme.LoginPage.login(String,String)"
    assert ir_mixed.reused_flows[0].executable is False
    assert ir_mixed.reused_flows[0].binding_mode == "compile_time_metadata"


def test_approval_audit_entries_immutable_and_history_preserved(tmp_path: Path):
    repo = tmp_path / "audit_immut_repo"
    db = tmp_path / "repo_index.sqlite"
    registry = tmp_path / "config/flow_registry.json"

    f1 = _write(
        repo / "src/com/acme/ProfilePage.java",
        """
        package com.acme;
        public class ProfilePage {
            public void updateName(String displayName) {}
        }
        """,
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    FlowRegistryManager.verify_flow(
        registry,
        db,
        "com.acme.ProfilePage.updateName(String)",
        verified_by="qa.alice",
        preconditions=["profile_open"],
        inputs=["displayName"],
        postconditions=["name_updated"],
        side_effects=["profile_saved"],
        required_auth_state="authenticated",
    )

    # Trigger stale + explicit re-verify to create an audit snapshot
    _write(
        f1,
        """
        package com.acme;
        public class ProfilePage {
            public void updateName(String displayName) {} // changed
        }
        """,
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    reverified = FlowRegistryManager.verify_flow(
        registry,
        db,
        "com.acme.ProfilePage.updateName(String)",
        verified_by="qa.bob",
        preconditions=["profile_open", "mfa_ok"],
        inputs=["displayName"],
        postconditions=["name_updated"],
        side_effects=["profile_saved"],
        required_auth_state="authenticated",
    )
    assert len(reverified.approval_history) == 1
    audit = reverified.approval_history[0]

    # 1) Direct field reassignment rejected (frozen=True)
    with pytest.raises(ValidationError):
        audit.previous_verified_by = "attacker"  # type: ignore[misc]

    # 2) Nested historical collections are immutable tuples and field reassignment is rejected
    with pytest.raises(ValidationError):
        reverified.approval_history = ()  # type: ignore[misc]
    with pytest.raises(AttributeError):
        reverified.approval_history.append(audit)  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        audit.previous_preconditions.append("tampered")  # type: ignore[attr-defined]

    # Shrinking, rewriting, or unauthenticated appending via model_copy() / with_appended_audit() is rejected
    tampered_audit = audit.model_copy(update={"previous_verified_by": "attacker"})
    with pytest.raises(FlowRegistryError):
        reverified.model_copy(update={"approval_history": ()})
    with pytest.raises(FlowRegistryError):
        reverified.model_copy(update={"approval_history": (tampered_audit,)})
    with pytest.raises(FlowRegistryError):
        reverified.model_copy(update={"approval_history": reverified.approval_history + (audit,)})
    with pytest.raises(FlowRegistryError):
        reverified.with_appended_audit(audit)
    assert len(reverified.approval_history) == 1

    # 3) Subsequent rebind leaves the prior audit entry intact and appends a new snapshot
    _write(
        f1,
        """
        package com.acme;
        public class ProfilePage {
            public void updateName(String displayName, String locale) {}
        }
        """,
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    rebound = FlowRegistryManager.rebind_flow(
        registry,
        db,
        "com.acme.ProfilePage.updateName(String)",
        "com.acme.ProfilePage.updateName(String,String)",
        verified_by="qa.carol",
        preconditions=["profile_open", "mfa_ok"],
        inputs=["displayName", "locale"],
        postconditions=["name_updated"],
        side_effects=["profile_saved"],
        required_auth_state="authenticated",
    )
    assert len(rebound.approval_history) == 2
    assert rebound.approval_history[0] == audit  # First audit snapshot unchanged!

    # JSON serialization / deserialization remains fully functional
    reloaded = FlowRegistryStore.load(registry)
    reloaded_rebound = next(
        e for e in reloaded.flows if e.flow_id == "com.acme.ProfilePage.updateName(String,String)"
    )
    assert reloaded_rebound.approval_history[0].previous_preconditions == ("profile_open",)
    assert reloaded_rebound.approval_history[1].previous_preconditions == ("profile_open", "mfa_ok")


def test_optimistic_concurrency_prevents_silent_overwrite(tmp_path: Path):
    registry = tmp_path / "config/flow_registry.json"
    sha = "e" * 64
    entry_a = FlowRegistryEntry(
        flow_id="com.acme.APage.a()",
        class_name="APage",
        fqcn="com.acme.APage",
        method_name="a",
        signature="a()",
        source_file="src/com/acme/APage.java",
        source_sha256=sha,
    )
    entry_b = entry_a.model_copy(update={"flow_id": "com.acme.BPage.b()"})

    FlowRegistryStore.save(registry, FlowRegistryDocument(flows=[entry_a]))

    # Two concurrent readers load the same baseline
    doc1 = FlowRegistryStore.load(registry)
    doc2 = FlowRegistryStore.load(registry)

    # Writer 1 saves first -> succeeds
    updated_1 = FlowRegistryDocument(flows=[*doc1.flows, entry_b])
    FlowRegistryStore.save(registry, updated_1, expected_sha256=doc1._loaded_sha256)

    # Stale Writer 2 attempts to save using outdated doc2 baseline -> MUST raise FlowRegistryError!
    stale_write = FlowRegistryDocument(flows=[entry_a.model_copy(update={"required_auth_state": "admin"})])
    with pytest.raises(FlowRegistryError, match="Concurrent modification detected"):
        FlowRegistryStore.save(registry, stale_write, expected_sha256=doc2._loaded_sha256)

    # Also test loaded document mutated in place without explicit expected_sha256 arg
    doc2.flows[0].required_auth_state = "admin"
    with pytest.raises(FlowRegistryError, match="Concurrent modification detected"):
        FlowRegistryStore.save(registry, doc2)

    # Writer 1's update remains intact on disk
    persisted = FlowRegistryStore.load(registry)
    assert {e.flow_id for e in persisted.flows} == {"com.acme.APage.a()", "com.acme.BPage.b()"}


def test_ir_builder_execution_input_evidence_requirements():
    from src.compiler.ir_builder import _check_flow_binding_relevance

    sha = "f" * 64
    now = datetime.now(timezone.utc)
    verified_login = FlowRegistryEntry(
        flow_id="com.acme.LoginPage.login(String,String)",
        class_name="LoginPage",
        fqcn="com.acme.LoginPage",
        method_name="login",
        signature="login(String username, String password)",
        source_file="src/main/java/com/acme/LoginPage.java",
        source_sha256=sha,
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    doc = FlowRegistryDocument(flows=[verified_login])
    criteria = FlowMatchCriteria(
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
    )

    user_loc = LocatorMetadata(type="id", value="username", stability_score="HIGH", rule_tier=1)
    pass_loc = LocatorMetadata(type="id", value="password", stability_score="HIGH", rule_tier=1)
    assert_rec = AssertionRecord(
        step_id=1,
        cmd="assert_text",
        operator="contains",
        expected="Dashboard",
        actual="Dashboard",
        passed=True,
        locator=user_loc,
        page_url="https://example.test/login",
    )

    # 1) Log executes ONLY username while WorkflowInput declares BOTH USERNAME and PASSWORD -> REJECT!
    only_user_log = WorkflowExecutionLog(
        execution_id="exec_u1",
        test_name="standard_login_test",
        status="COMPLETE",
        start_url="https://example.test/login",
        steps=[
            VerifiedActionStep(
                step_id=1,
                snapshot_id="snap_1",
                page_url="https://example.test/login",
                action="fill",
                locator=user_loc,
                value_ref="USERNAME",
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            )
        ],
        assertions=[assert_rec],
    )
    wf_both = WorkflowInput(
        test_name="standard_login_test",
        start_url="https://example.test/login",
        steps=["Fill username", "Fill password"],
        value_refs=["USERNAME", "PASSWORD"],
        expected_assertions=["Dashboard visible"],
    )
    assert IRBuilder().build(only_user_log, workflow=wf_both, flow_registry=doc, flow_criteria=criteria).reused_flows == []

    # 2) Zero input steps executed (click only), even though WorkflowInput declares USERNAME & PASSWORD -> REJECT!
    click_only_log = _sample_verified_log(fill_refs=None)
    assert IRBuilder().build(click_only_log, workflow=wf_both, flow_registry=doc, flow_criteria=criteria).reused_flows == []

    # 3) Duplicate USERNAME execution slots (filled twice, no password) -> REJECT!
    dup_user_log = WorkflowExecutionLog(
        execution_id="exec_dup",
        test_name="standard_login_test",
        status="COMPLETE",
        start_url="https://example.test/login",
        steps=[
            VerifiedActionStep(
                step_id=1,
                snapshot_id="snap_1",
                page_url="https://example.test/login",
                action="fill",
                locator=user_loc,
                value_ref="USERNAME",
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            ),
            VerifiedActionStep(
                step_id=2,
                snapshot_id="snap_1",
                page_url="https://example.test/login",
                action="fill",
                locator=user_loc,
                value_ref="USERNAME",
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            ),
        ],
        assertions=[AssertionRecord(step_id=2, cmd="assert_text", operator="contains", expected="Dashboard", actual="Dashboard", passed=True, locator=user_loc, page_url="https://example.test/login")],
    )
    assert IRBuilder().build(dup_user_log, workflow=wf_both, flow_registry=doc, flow_criteria=criteria).reused_flows == []

    # 4) Failed/unverified password input step cannot satisfy required inputs
    unverified_pass_log = WorkflowExecutionLog(
        execution_id="exec_unv",
        test_name="standard_login_test",
        status="COMPLETE",
        start_url="https://example.test/login",
        steps=[
            only_user_log.steps[0],
            VerifiedActionStep(
                step_id=2,
                snapshot_id="snap_1",
                page_url="https://example.test/login",
                action="fill",
                locator=pass_loc,
                value_ref="PASSWORD",
                execution_status="failure",
                verification_status="not_checked",
                timestamp=now,
            ),
        ],
        assertions=[assert_rec],
    )
    ok_rel, _ = _check_flow_binding_relevance(
        verified_login, unverified_pass_log, wf_both, ["LoginPage"], {"USERNAME", "PASSWORD"}
    )
    assert ok_rel is False

    # 5) Both inputs actually executed -> legitimate binding succeeds
    both_log = _sample_verified_log()
    assert len(IRBuilder().build(both_log, workflow=wf_both, flow_registry=doc, flow_criteria=criteria).reused_flows) == 1


def test_ir_builder_workflow_steps_domain_conflict_detection():
    sha = "a" * 64
    now = datetime.now(timezone.utc)
    login_entry = FlowRegistryEntry(
        flow_id="com.acme.LoginPage.login(String,String)",
        class_name="LoginPage",
        fqcn="com.acme.LoginPage",
        method_name="login",
        signature="login(String username, String password)",
        source_file="src/main/java/com/acme/LoginPage.java",
        source_sha256=sha,
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    payment_entry = FlowRegistryEntry(
        flow_id="com.acme.PaymentPage.submitPayment(String)",
        class_name="PaymentPage",
        fqcn="com.acme.PaymentPage",
        method_name="submitPayment",
        signature="submitPayment(String amount)",
        source_file="src/main/java/com/acme/PaymentPage.java",
        source_sha256=sha,
        preconditions=["payment_form_visible"],
        inputs=["amount"],
        postconditions=["payment_confirmed"],
        side_effects=["charge_captured"],
        required_auth_state="authenticated",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    doc = FlowRegistryDocument(flows=[login_entry, payment_entry])
    login_criteria = FlowMatchCriteria(
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
    )
    payment_criteria = FlowMatchCriteria(
        preconditions=["payment_form_visible"],
        inputs=["amount"],
        postconditions=["payment_confirmed"],
        side_effects=["charge_captured"],
        required_auth_state="authenticated",
    )

    login_log = _sample_verified_log()

    # 1) Login route + standard_login_test + payment step in workflow.steps -> REJECT
    wf_with_pay_step = WorkflowInput(
        test_name="standard_login_test",
        start_url="https://example.test/login",
        steps=["Fill username", "Fill password", "Pay invoice"],
        value_refs=["USERNAME", "PASSWORD"],
        expected_assertions=["Dashboard visible"],
    )
    assert IRBuilder().build(login_log, workflow=wf_with_pay_step, flow_registry=doc, flow_criteria=login_criteria).reused_flows == []

    # 2) Login route + generic UI steps -> ALLOW
    wf_generic_ui = WorkflowInput(
        test_name="standard_login_test",
        start_url="https://example.test/login",
        steps=["Open login screen", "Enter username", "Enter password", "Click submit button"],
        value_refs=["USERNAME", "PASSWORD"],
        expected_assertions=["Dashboard visible"],
    )
    assert len(IRBuilder().build(login_log, workflow=wf_generic_ui, flow_registry=doc, flow_criteria=login_criteria).reused_flows) == 1

    # 3) Login route + payment-related expected_assertions -> REJECT
    wf_pay_assert = WorkflowInput(
        test_name="standard_login_test",
        start_url="https://example.test/login",
        steps=["Fill username", "Fill password"],
        value_refs=["USERNAME", "PASSWORD"],
        expected_assertions=["Dashboard visible with payment receipt"],
    )
    assert IRBuilder().build(login_log, workflow=wf_pay_assert, flow_registry=doc, flow_criteria=login_criteria).reused_flows == []

    # 4) Genuine payment flow with matching payment evidence -> ALLOW
    amt_loc = LocatorMetadata(type="id", value="payment-amount", stability_score="HIGH", rule_tier=1)
    pay_log = WorkflowExecutionLog(
        execution_id="exec_pay",
        test_name="submit_payment_test",
        status="COMPLETE",
        start_url="https://example.test/payment",
        steps=[
            VerifiedActionStep(
                step_id=1,
                snapshot_id="snap_pay",
                page_url="https://example.test/payment",
                action="fill",
                locator=amt_loc,
                value="99.50",
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            )
        ],
        assertions=[
            AssertionRecord(
                step_id=1,
                cmd="assert_text",
                operator="contains",
                expected="Payment confirmed",
                actual="Payment confirmed",
                passed=True,
                locator=amt_loc,
                page_url="https://example.test/payment",
            )
        ],
    )
    wf_pay = WorkflowInput(
        test_name="submit_payment_test",
        start_url="https://example.test/payment",
        steps=["Enter payment amount", "Click submit button"],
        expected_assertions=["Payment confirmed"],
    )
    ir_pay = IRBuilder().build(pay_log, workflow=wf_pay, flow_registry=doc, flow_criteria=payment_criteria)
    assert len(ir_pay.reused_flows) == 1
    assert ir_pay.reused_flows[0].flow_id == "com.acme.PaymentPage.submitPayment(String)"


def test_ir_builder_postcondition_concept_corroboration():
    sha = "b" * 64
    now = datetime.now(timezone.utc)

    balance_flow = FlowRegistryEntry(
        flow_id="com.acme.BalancePage.refreshBalance()",
        class_name="BalancePage",
        fqcn="com.acme.BalancePage",
        method_name="refreshBalance",
        signature="refreshBalance()",
        source_file="src/main/java/com/acme/BalancePage.java",
        source_sha256=sha,
        preconditions=[],
        inputs=[],
        postconditions=["user_account_balance_updated"],
        side_effects=[],
        required_auth_state="authenticated",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    receipt_flow = FlowRegistryEntry(
        flow_id="com.acme.ReceiptPage.sendReceipt()",
        class_name="ReceiptPage",
        fqcn="com.acme.ReceiptPage",
        method_name="sendReceipt",
        signature="sendReceipt()",
        source_file="src/main/java/com/acme/ReceiptPage.java",
        source_sha256=sha,
        preconditions=[],
        inputs=[],
        postconditions=["invoice_receipt_email_sent"],
        side_effects=[],
        required_auth_state="authenticated",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    doc = FlowRegistryDocument(flows=[balance_flow, receipt_flow])

    # 1) user_account_balance_updated vs user_profile_displayed -> REJECT (generic 'user' excluded)
    bal_loc = LocatorMetadata(type="id", value="refresh-btn", stability_score="HIGH", rule_tier=1)
    bal_log = WorkflowExecutionLog(
        execution_id="exec_bal",
        test_name="refresh_balance_test",
        status="COMPLETE",
        start_url="https://example.test/balance",
        steps=[
            VerifiedActionStep(
                step_id=1,
                snapshot_id="snap_b",
                page_url="https://example.test/balance",
                action="click",
                locator=bal_loc,
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            )
        ],
        assertions=[
            AssertionRecord(
                step_id=1,
                cmd="assert_text",
                operator="contains",
                expected="user_profile_displayed",
                actual="user_profile_displayed",
                passed=True,
                locator=bal_loc,
                page_url="https://example.test/balance",
            )
        ],
    )
    bal_criteria = FlowMatchCriteria(
        postconditions=["user_account_balance_updated"],
        required_auth_state="authenticated",
    )
    assert IRBuilder().build(bal_log, flow_registry=doc, flow_criteria=bal_criteria).reused_flows == []

    # 2) Multi-concept postcondition with single-token overlap -> REJECT; full corroboration -> ALLOW
    rec_loc = LocatorMetadata(type="id", value="send-receipt-btn", stability_score="HIGH", rule_tier=1)
    rec_criteria = FlowMatchCriteria(
        postconditions=["invoice_receipt_email_sent"],
        required_auth_state="authenticated",
    )
    weak_log = WorkflowExecutionLog(
        execution_id="exec_rec_weak",
        test_name="send_receipt_test",
        status="COMPLETE",
        start_url="https://example.test/receipt",
        steps=[
            VerifiedActionStep(
                step_id=1,
                snapshot_id="snap_r",
                page_url="https://example.test/receipt",
                action="click",
                locator=rec_loc,
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            )
        ],
        assertions=[
            AssertionRecord(
                step_id=1,
                cmd="assert_text",
                operator="contains",
                expected="Email queued",  # only 1 of 4 concepts ('invoice','receipt','email','sent')
                actual="Email queued",
                passed=True,
                locator=rec_loc,
                page_url="https://example.test/receipt",
            )
        ],
    )
    assert IRBuilder().build(weak_log, flow_registry=doc, flow_criteria=rec_criteria).reused_flows == []

    strong_log = WorkflowExecutionLog(
        execution_id="exec_rec_ok",
        test_name="send_receipt_test",
        status="COMPLETE",
        start_url="https://example.test/receipt",
        steps=weak_log.steps,
        assertions=[
            AssertionRecord(
                step_id=1,
                cmd="assert_text",
                operator="contains",
                expected="Invoice receipt email sent",
                actual="Invoice receipt email sent",
                passed=True,
                locator=rec_loc,
                page_url="https://example.test/receipt",
            )
        ],
    )
    wf_strong = WorkflowInput(
        test_name="send_receipt_test",
        start_url="https://example.test/receipt",
        steps=["Click send receipt button"],
        expected_assertions=["Invoice receipt email sent"],
    )
    assert len(IRBuilder().build(strong_log, workflow=wf_strong, flow_registry=doc, flow_criteria=rec_criteria).reused_flows) == 1


def test_rebind_rejects_conflicting_lineage_targets(tmp_path: Path):
    from src.indexing.flow_registry import FlowApprovalAuditEntry

    repo = tmp_path / "lineage_repo"
    db = tmp_path / "repo_index.sqlite"
    registry = tmp_path / "config/flow_registry.json"

    f_old = _write(
        repo / "src/com/acme/OldFlowPage.java",
        "package com.acme; public class OldFlowPage { public void runOld() {} }",
    )
    _write(
        repo / "src/com/acme/NewFlowPage.java",
        "package com.acme; public class NewFlowPage { public void runNew() {} }",
    )
    _write(
        repo / "src/com/acme/DraftNoLineagePage.java",
        "package com.acme; public class DraftNoLineagePage { public void runCleanDraft() {} }",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    FlowRegistryManager.verify_flow(
        registry,
        db,
        "com.acme.OldFlowPage.runOld()",
        verified_by="qa.alice",
    )

    # Mark OldFlowPage stale by deleting runOld()
    _write(f_old, "package com.acme; public class OldFlowPage {}")
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)

    # 1) Unverified target already bound from another flow -> MUST reject and preserve both entries!
    doc_base = FlowRegistryStore.load(registry)
    mutated_conflict_rebound = [
        (
            e.model_copy(update={"rebound_from_flow_id": "com.acme.OtherOrigin.run()"})
            if e.flow_id == "com.acme.NewFlowPage.runNew()"
            else e
        )
        for e in doc_base.flows
    ]
    FlowRegistryStore.save(
        registry,
        FlowRegistryDocument(flows=mutated_conflict_rebound),
        expected_sha256=doc_base._loaded_sha256,
    )
    with pytest.raises(FlowRegistryError, match="Conflicting rebind lineage"):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            "com.acme.OldFlowPage.runOld()",
            "com.acme.NewFlowPage.runNew()",
            verified_by="qa.bob",
            preconditions=[],
            inputs=[],
            postconditions=[],
            side_effects=[],
            required_auth_state="",
        )
    after_fail_1 = {e.flow_id: e for e in FlowRegistryStore.load(registry).flows}
    assert after_fail_1["com.acme.OldFlowPage.runOld()"].stale is True
    assert after_fail_1["com.acme.NewFlowPage.runNew()"].rebound_from_flow_id == "com.acme.OtherOrigin.run()"

    # Simulate legacy on-disk JSON carrying approval_history from another lineage -> MUST reject and preserve history!
    other_audit = FlowApprovalAuditEntry(
        action="rebound_from",
        previous_flow_id="com.acme.AnotherLineage.step()",
        previous_signature="step()",
        previous_source_file="src/com/acme/AnotherLineage.java",
        previous_source_sha256="c" * 64,
        archived_at=datetime.now(timezone.utc),
    )
    doc_2 = FlowRegistryStore.load(registry)
    mutated_conflict_hist = [
        (
            FlowRegistryEntry(
                flow_id=e.flow_id,
                class_name=e.class_name,
                fqcn=e.fqcn,
                module_root=e.module_root,
                source_root=e.source_root,
                method_name=e.method_name,
                signature=e.signature,
                source_file=e.source_file,
                source_sha256=e.source_sha256,
                preconditions=e.preconditions,
                inputs=e.inputs,
                postconditions=e.postconditions,
                side_effects=e.side_effects,
                required_auth_state=e.required_auth_state,
                verified=e.verified,
                verified_by=e.verified_by,
                verified_at=e.verified_at,
                stale=e.stale,
                rebound_from_flow_id=None,
                approval_history=(other_audit,),
                extracted_evidence=e.extracted_evidence,
            )
            if e.flow_id == "com.acme.NewFlowPage.runNew()"
            else e
        )
        for e in doc_2.flows
    ]
    registry.write_text(
        FlowRegistryDocument(schema_version="1", flows=mutated_conflict_hist).model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(FlowRegistryError, match="Conflicting approval history lineage"):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            "com.acme.OldFlowPage.runOld()",
            "com.acme.NewFlowPage.runNew()",
            verified_by="qa.bob",
            preconditions=[],
            inputs=[],
            postconditions=[],
            side_effects=[],
            required_auth_state="",
        )
    after_fail_2 = {e.flow_id: e for e in FlowRegistryStore.load(registry).flows}
    assert after_fail_2["com.acme.NewFlowPage.runNew()"].approval_history == (other_audit,)

    # 3) Ordinary unverified draft with NO conflicting lineage succeeds cleanly while preserving old stale entry
    rebound_ok = FlowRegistryManager.rebind_flow(
        registry,
        db,
        "com.acme.OldFlowPage.runOld()",
        "com.acme.DraftNoLineagePage.runCleanDraft()",
        verified_by="qa.bob",
        preconditions=[],
        inputs=[],
        postconditions=[],
        side_effects=[],
        required_auth_state="",
    )
    assert rebound_ok.rebound_from_flow_id == "com.acme.OldFlowPage.runOld()"
    after_ok = {e.flow_id: e for e in FlowRegistryStore.load(registry).flows}
    assert after_ok["com.acme.OldFlowPage.runOld()"].verified is True
    assert after_ok["com.acme.OldFlowPage.runOld()"].stale is True


def test_flow_registry_store_save_rejects_audit_history_loss(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    registry = tmp_path / "flow_registry.json"
    db = tmp_path / "repo_index.sqlite"

    java_path = _write(
        repo / "src/main/java/com/acme/LoginPage.java",
        """package com.acme;
public class LoginPage {
    public void login(String username, String password) {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    login_id = FlowRegistryStore.load(registry).flows[0].flow_id
    FlowRegistryManager.verify_flow(
        registry,
        db,
        login_id,
        verified_by="qa.alice",
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
    )

    # Trigger stale + human re-verification so approval_history has 1 immutable entry
    _write(
        java_path,
        """package com.acme;
public class LoginPage {
    // trivial edit triggers sha drift
    public void login(String username, String password) {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    reverified = FlowRegistryManager.verify_flow(
        registry,
        db,
        login_id,
        verified_by="qa.bob",
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
    )
    assert len(reverified.approval_history) == 1

    # Construct a tampered FlowRegistryEntry directly (bypassing model_copy) and try saving it
    tampered = FlowRegistryEntry(
        flow_id=reverified.flow_id,
        class_name=reverified.class_name,
        fqcn=reverified.fqcn,
        module_root=reverified.module_root,
        source_root=reverified.source_root,
        method_name=reverified.method_name,
        signature=reverified.signature,
        source_file=reverified.source_file,
        source_sha256=reverified.source_sha256,
        preconditions=reverified.preconditions,
        inputs=reverified.inputs,
        postconditions=reverified.postconditions,
        side_effects=reverified.side_effects,
        required_auth_state=reverified.required_auth_state,
        verified=True,
        verified_by="qa.bob",
        verified_at=reverified.verified_at,
        stale=False,
        approval_history=(),
    )
    with pytest.raises(FlowRegistryError, match="Audit history integrity violation"):
        FlowRegistryStore.save(registry, FlowRegistryDocument(flows=[tampered]))

    # Deleting a previously verified entry is also rejected at persistence boundary
    with pytest.raises(FlowRegistryError, match="cannot drop historical or verified entry"):
        FlowRegistryStore.save(registry, FlowRegistryDocument(flows=[]))

    # On-disk JSON remains completely intact with original audit history
    on_disk = FlowRegistryStore.load(registry)
    assert len(on_disk.flows) == 1
    assert len(on_disk.flows[0].approval_history) == 1
    assert on_disk.flows[0].approval_history[0].previous_verified_by == "qa.alice"


def test_ir_builder_combined_workflow_description_cannot_fabricate_duplicate_slots() -> None:
    now = datetime.now(timezone.utc)
    sha = "d" * 64
    login_entry = FlowRegistryEntry(
        flow_id="com.acme.LoginPage.login(String, String)",
        class_name="LoginPage",
        fqcn="com.acme.LoginPage",
        method_name="login",
        signature="login(String username, String password)",
        source_file="src/main/java/com/acme/LoginPage.java",
        source_sha256=sha,
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    mixed_entry = FlowRegistryEntry(
        flow_id="com.acme.PromoLoginPage.loginWithPromo(String, String)",
        class_name="PromoLoginPage",
        fqcn="com.acme.PromoLoginPage",
        method_name="loginWithPromo",
        signature="loginWithPromo(String username, String promo)",
        source_file="src/main/java/com/acme/PromoLoginPage.java",
        source_sha256=sha,
        preconditions=["login_page_visible"],
        inputs=["username", "promo"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    doc = FlowRegistryDocument(flows=[login_entry, mixed_entry])
    login_criteria = FlowMatchCriteria(
        preconditions=["login_page_visible"],
        inputs=["username", "password"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
    )

    # Duplicate USERNAME execution with combined workflow step -> REJECT
    dup_log = _sample_verified_log(fill_refs=("USERNAME", "USERNAME"))
    wf_combined = WorkflowInput(
        test_name="standard_login_test",
        start_url="https://example.test/login",
        steps=["Fill username and password", "Click sign in"],
        value_refs=["USERNAME", "PASSWORD"],
        expected_assertions=["Dashboard"],
    )
    assert IRBuilder().build(dup_log, workflow=wf_combined, flow_registry=doc, flow_criteria=login_criteria).reused_flows == []

    # Valid distinct USERNAME + PASSWORD execution -> ALLOW
    ok_log = _sample_verified_log(fill_refs=("USERNAME", "PASSWORD"))
    assert len(IRBuilder().build(ok_log, workflow=wf_combined, flow_registry=doc, flow_criteria=login_criteria).reused_flows) == 1

    # Secret + ordinary non-secret mixed inputs succeed without reading secret values
    mixed_criteria = FlowMatchCriteria(
        preconditions=["login_page_visible"],
        inputs=["username", "promo"],
        postconditions=["dashboard_visible"],
        side_effects=["authenticated_session_created"],
        required_auth_state="anonymous",
    )
    user_loc = LocatorMetadata(type="id", value="username", stability_score="HIGH", rule_tier=1)
    promo_loc = LocatorMetadata(type="id", value="promo", stability_score="HIGH", rule_tier=1)
    submit_loc = LocatorMetadata(type="id", value="submit", stability_score="HIGH", rule_tier=1)
    mixed_log = WorkflowExecutionLog(
        execution_id="exec_mixed",
        test_name="promo_login_test",
        status="COMPLETE",
        start_url="https://example.test/login",
        steps=[
            VerifiedActionStep(
                step_id=1,
                snapshot_id="snap_1",
                page_url="https://example.test/login",
                action="fill",
                locator=user_loc,
                value_ref="USERNAME",
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            ),
            VerifiedActionStep(
                step_id=2,
                snapshot_id="snap_1",
                page_url="https://example.test/login",
                action="fill",
                locator=promo_loc,
                value="SAVE10",
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            ),
            VerifiedActionStep(
                step_id=3,
                snapshot_id="snap_1",
                page_url="https://example.test/login",
                action="click",
                locator=submit_loc,
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            ),
        ],
        assertions=[
            AssertionRecord(
                step_id=3,
                cmd="assert_text",
                operator="contains",
                expected="Dashboard",
                actual="Dashboard",
                passed=True,
                locator=submit_loc,
                page_url="https://example.test/login",
            )
        ],
    )
    wf_mixed = WorkflowInput(
        test_name="promo_login_test",
        start_url="https://example.test/login",
        steps=["Fill username", "Fill promo code", "Click submit"],
        value_refs=["USERNAME"],
        expected_assertions=["Dashboard"],
    )
    mixed_ir = IRBuilder().build(mixed_log, workflow=wf_mixed, flow_registry=doc, flow_criteria=mixed_criteria)
    assert len(mixed_ir.reused_flows) == 1
    assert mixed_ir.reused_flows[0].flow_id == "com.acme.PromoLoginPage.loginWithPromo(String, String)"


def test_ir_builder_completed_outcome_postcondition_rules() -> None:
    now = datetime.now(timezone.utc)
    sha = "e" * 64
    receipt_entry = FlowRegistryEntry(
        flow_id="com.acme.InvoicePage.sendReceiptEmail()",
        class_name="InvoicePage",
        fqcn="com.acme.InvoicePage",
        method_name="sendReceiptEmail",
        signature="sendReceiptEmail()",
        source_file="src/main/java/com/acme/InvoicePage.java",
        source_sha256=sha,
        preconditions=["invoice_page_visible"],
        inputs=[],
        postconditions=["invoice_receipt_email_sent"],
        side_effects=["receipt_email_dispatched"],
        required_auth_state="authenticated",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    balance_entry = FlowRegistryEntry(
        flow_id="com.acme.BalancePage.updateBalance()",
        class_name="BalancePage",
        fqcn="com.acme.BalancePage",
        method_name="updateBalance",
        signature="updateBalance()",
        source_file="src/main/java/com/acme/BalancePage.java",
        source_sha256=sha,
        preconditions=["balance_page_visible"],
        inputs=[],
        postconditions=["user_account_balance_updated"],
        side_effects=["ledger_updated"],
        required_auth_state="authenticated",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    doc = FlowRegistryDocument(flows=[receipt_entry, balance_entry])
    receipt_criteria = FlowMatchCriteria(
        preconditions=["invoice_page_visible"],
        inputs=[],
        postconditions=["invoice_receipt_email_sent"],
        side_effects=["receipt_email_dispatched"],
        required_auth_state="authenticated",
    )

    def _receipt_log(assertion_text: str) -> WorkflowExecutionLog:
        loc = LocatorMetadata(type="id", value="send-receipt", stability_score="HIGH", rule_tier=1)
        return WorkflowExecutionLog(
            execution_id=f"exec_{assertion_text[:10]}",
            test_name="send_receipt_email_test",
            status="COMPLETE",
            start_url="https://example.test/invoice",
            steps=[
                VerifiedActionStep(
                    step_id=1,
                    snapshot_id="snap_r",
                    page_url="https://example.test/invoice",
                    action="click",
                    locator=loc,
                    execution_status="success",
                    verification_status="passed",
                    timestamp=now,
                )
            ],
            assertions=[
                AssertionRecord(
                    step_id=1,
                    cmd="assert_text",
                    operator="contains",
                    expected=assertion_text,
                    actual=assertion_text,
                    passed=True,
                    locator=loc,
                    page_url="https://example.test/invoice",
                )
            ],
        )

    assert IRBuilder().build(_receipt_log("Invoice email form displayed"), flow_registry=doc, flow_criteria=receipt_criteria).reused_flows == []
    assert IRBuilder().build(_receipt_log("Invoice receipt email pending"), flow_registry=doc, flow_criteria=receipt_criteria).reused_flows == []
    assert IRBuilder().build(_receipt_log("Invoice receipt email failed to send"), flow_registry=doc, flow_criteria=receipt_criteria).reused_flows == []
    assert len(IRBuilder().build(_receipt_log("Invoice receipt email sent"), flow_registry=doc, flow_criteria=receipt_criteria).reused_flows) == 1

    # Entity-only overlap on balance update vs profile display is rejected
    balance_criteria = FlowMatchCriteria(
        preconditions=["balance_page_visible"],
        inputs=[],
        postconditions=["user_account_balance_updated"],
        side_effects=["ledger_updated"],
        required_auth_state="authenticated",
    )
    bal_loc = LocatorMetadata(type="id", value="update-bal", stability_score="HIGH", rule_tier=1)
    balance_log = WorkflowExecutionLog(
        execution_id="exec_bal",
        test_name="update_balance_test",
        status="COMPLETE",
        start_url="https://example.test/balance",
        steps=[
            VerifiedActionStep(
                step_id=1,
                snapshot_id="snap_b",
                page_url="https://example.test/balance",
                action="click",
                locator=bal_loc,
                execution_status="success",
                verification_status="passed",
                timestamp=now,
            )
        ],
        assertions=[
            AssertionRecord(
                step_id=1,
                cmd="assert_text",
                operator="contains",
                expected="user_profile_displayed",
                actual="user_profile_displayed",
                passed=True,
                locator=bal_loc,
                page_url="https://example.test/balance",
            )
        ],
    )
    assert IRBuilder().build(balance_log, flow_registry=doc, flow_criteria=balance_criteria).reused_flows == []


def test_rebind_merges_compatible_target_history_and_rejects_divergent(tmp_path: Path) -> None:
    from src.indexing.flow_registry import FlowApprovalAuditEntry

    repo = tmp_path / "repo"
    registry = tmp_path / "flow_registry.json"
    db = tmp_path / "repo_index.sqlite"

    old_file = _write(
        repo / "src/main/java/com/acme/LegacyCheckoutPage.java",
        """package com.acme;
public class LegacyCheckoutPage {
    public void submitOrder() {}
}
""",
    )
    _write(
        repo / "src/main/java/com/acme/ModernCheckoutPage.java",
        """package com.acme;
public class ModernCheckoutPage {
    public void submitOrderV2() {}
}
""",
    )
    _write(
        repo / "src/main/java/com/acme/DivergentTargetPage.java",
        """package com.acme;
public class DivergentTargetPage {
    public void refundOrder() {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)

    old_id = "com.acme.LegacyCheckoutPage.submitOrder()"
    target_id = "com.acme.ModernCheckoutPage.submitOrderV2()"
    divergent_id = "com.acme.DivergentTargetPage.refundOrder()"

    verified_old = FlowRegistryManager.verify_flow(
        registry,
        db,
        old_id,
        verified_by="qa.alice",
        preconditions=["cart_ready"],
        inputs=[],
        postconditions=["order_submitted"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )

    # Make old_id undergo genuine verify -> stale -> re-verify -> stale -> re-verify -> stale transitions
    # so old_entry accumulates real established audit events without fabricating FlowApprovalAuditEntry
    _write(
        old_file,
        """package com.acme;
public class LegacyCheckoutPage {
    // v2
    public void submitOrder() {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    reverified_1 = FlowRegistryManager.verify_flow(
        registry,
        db,
        old_id,
        verified_by="qa.bob",
        preconditions=["cart_ready"],
        inputs=[],
        postconditions=["order_submitted"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )
    established_event_1 = reverified_1.approval_history[0]

    _write(
        old_file,
        """package com.acme;
public class LegacyCheckoutPage {
    // v3
    public void submitOrder() {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    reverified_2 = FlowRegistryManager.verify_flow(
        registry,
        db,
        old_id,
        verified_by="qa.carol",
        preconditions=["cart_ready"],
        inputs=[],
        postconditions=["order_submitted"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )
    established_event_2 = reverified_2.approval_history[1]

    # Final drift marks old_id stale while ModernCheckoutPage remains clean in index
    _write(
        old_file,
        """package com.acme;
public class LegacyCheckoutPage {
    public void submitOrder(String reason) {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)

    # Simulate target draft carrying a genuine established audit event from old_id lineage
    doc = FlowRegistryStore.load(registry)
    divergent_prior = FlowApprovalAuditEntry(
        action="reverified",
        previous_flow_id="com.acme.UnrelatedOtherFlow.pay()",
        previous_signature="pay()",
        previous_source_file="src/main/java/com/acme/UnrelatedOtherFlow.java",
        previous_source_sha256="f" * 64,
        previous_verified_by="qa.other",
        previous_verified_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
        archived_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
    )
    updated_flows = []
    for entry in doc.flows:
        if entry.flow_id == target_id:
            updated_flows.append(
                FlowRegistryEntry(
                    flow_id=entry.flow_id,
                    class_name=entry.class_name,
                    fqcn=entry.fqcn,
                    module_root=entry.module_root,
                    source_root=entry.source_root,
                    method_name=entry.method_name,
                    signature=entry.signature,
                    source_file=entry.source_file,
                    source_sha256=entry.source_sha256,
                    preconditions=entry.preconditions,
                    inputs=entry.inputs,
                    postconditions=entry.postconditions,
                    side_effects=entry.side_effects,
                    required_auth_state=entry.required_auth_state,
                    verified=entry.verified,
                    verified_by=entry.verified_by,
                    verified_at=entry.verified_at,
                    stale=entry.stale,
                    rebound_from_flow_id=entry.rebound_from_flow_id,
                    approval_history=(established_event_1,),
                    extracted_evidence=entry.extracted_evidence,
                )
            )
        elif entry.flow_id == divergent_id:
            updated_flows.append(
                FlowRegistryEntry(
                    flow_id=entry.flow_id,
                    class_name=entry.class_name,
                    fqcn=entry.fqcn,
                    module_root=entry.module_root,
                    source_root=entry.source_root,
                    method_name=entry.method_name,
                    signature=entry.signature,
                    source_file=entry.source_file,
                    source_sha256=entry.source_sha256,
                    preconditions=entry.preconditions,
                    inputs=entry.inputs,
                    postconditions=entry.postconditions,
                    side_effects=entry.side_effects,
                    required_auth_state=entry.required_auth_state,
                    verified=entry.verified,
                    verified_by=entry.verified_by,
                    verified_at=entry.verified_at,
                    stale=entry.stale,
                    rebound_from_flow_id=entry.rebound_from_flow_id,
                    approval_history=(divergent_prior,),
                    extracted_evidence=entry.extracted_evidence,
                )
            )
        else:
            updated_flows.append(entry)
    registry.write_text(
        FlowRegistryDocument(schema_version="1", flows=updated_flows).model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )

    # 1) Genuine compatible target audit history is preserved + merged without loss or duplicates
    rebound = FlowRegistryManager.rebind_flow(
        registry,
        db,
        old_id,
        target_id,
        verified_by="qa.dave",
        preconditions=["cart_ready"],
        inputs=[],
        postconditions=["order_submitted"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )
    assert rebound.rebound_from_flow_id == old_id
    assert len(rebound.approval_history) == 3
    assert rebound.approval_history[0] == established_event_1
    assert rebound.approval_history[1] == established_event_2
    assert rebound.approval_history[2].action == "rebound_from"
    assert rebound.approval_history[2].previous_flow_id == old_id

    # Old verified stale entry remains preserved in registry
    after = {e.flow_id: e for e in FlowRegistryStore.load(registry).flows}
    assert after[old_id].verified is True
    assert after[old_id].stale is True

    # 2) Divergent/irreconcilable target history is rejected and leaves registry unmodified
    before_div_bytes = registry.read_bytes()
    with pytest.raises(FlowRegistryError, match="lineage"):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            old_id,
            divergent_id,
            verified_by="qa.dave",
            preconditions=["cart_ready"],
            inputs=[],
            postconditions=["order_submitted"],
            side_effects=["order_created"],
            required_auth_state="authenticated",
        )
    assert registry.read_bytes() == before_div_bytes
    after_div = {e.flow_id: e for e in FlowRegistryStore.load(registry).flows}
    assert after_div[divergent_id].verified is False
    assert after_div[divergent_id].approval_history == (divergent_prior,)


def test_ir_builder_negated_outcomes_and_scoped_positive_controls() -> None:
    now = datetime.now(timezone.utc)
    sha = "a" * 64

    receipt_entry = FlowRegistryEntry(
        flow_id="com.acme.ReceiptPage.sendReceiptEmail()",
        class_name="ReceiptPage",
        fqcn="com.acme.ReceiptPage",
        method_name="sendReceiptEmail",
        signature="sendReceiptEmail()",
        source_file="src/main/java/com/acme/ReceiptPage.java",
        source_sha256=sha,
        preconditions=["receipt_page_visible"],
        inputs=[],
        postconditions=["invoice_receipt_email_sent"],
        side_effects=["receipt_dispatched"],
        required_auth_state="authenticated",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    payment_confirmed_entry = FlowRegistryEntry(
        flow_id="com.acme.PaymentPage.confirmPayment()",
        class_name="PaymentPage",
        fqcn="com.acme.PaymentPage",
        method_name="confirmPayment",
        signature="confirmPayment()",
        source_file="src/main/java/com/acme/PaymentPage.java",
        source_sha256=sha,
        preconditions=["payment_form_visible"],
        inputs=[],
        postconditions=["payment_confirmed"],
        side_effects=["charge_authorized"],
        required_auth_state="authenticated",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    payment_completed_entry = FlowRegistryEntry(
        flow_id="com.acme.CheckoutPaymentPage.completePayment()",
        class_name="CheckoutPaymentPage",
        fqcn="com.acme.CheckoutPaymentPage",
        method_name="completePayment",
        signature="completePayment()",
        source_file="src/main/java/com/acme/CheckoutPaymentPage.java",
        source_sha256=sha,
        preconditions=["checkout_ready"],
        inputs=[],
        postconditions=["payment_completed"],
        side_effects=["settlement_posted"],
        required_auth_state="authenticated",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    order_entry = FlowRegistryEntry(
        flow_id="com.acme.OrderPage.submitOrder()",
        class_name="OrderPage",
        fqcn="com.acme.OrderPage",
        method_name="submitOrder",
        signature="submitOrder()",
        source_file="src/main/java/com/acme/OrderPage.java",
        source_sha256=sha,
        preconditions=["cart_ready"],
        inputs=[],
        postconditions=["order_submitted"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
        verified=True,
        verified_by="qa.alice",
        verified_at=now,
        stale=False,
    )
    doc = FlowRegistryDocument(
        flows=[receipt_entry, payment_confirmed_entry, payment_completed_entry, order_entry]
    )

    entry_by_id = {e.flow_id: e for e in doc.flows}

    def _run(route: str, test_name: str, assertion_text: str, postcondition: str, flow_id: str) -> list:
        target = entry_by_id[flow_id]
        loc = LocatorMetadata(type="id", value="action-btn", stability_score="HIGH", rule_tier=1)
        log = WorkflowExecutionLog(
            execution_id=f"exec_{abs(hash((route, assertion_text)))}",
            test_name=test_name,
            status="COMPLETE",
            start_url=f"https://example.test/{route}",
            steps=[
                VerifiedActionStep(
                    step_id=1,
                    snapshot_id="snap_neg",
                    page_url=f"https://example.test/{route}",
                    action="click",
                    locator=loc,
                    execution_status="success",
                    verification_status="passed",
                    timestamp=now,
                )
            ],
            assertions=[
                AssertionRecord(
                    step_id=1,
                    cmd="assert_text",
                    operator="contains",
                    expected=assertion_text,
                    actual=assertion_text,
                    passed=True,
                    locator=loc,
                    page_url=f"https://example.test/{route}",
                )
            ],
        )
        criteria = FlowMatchCriteria(
            flow_id=flow_id,
            preconditions=target.preconditions,
            inputs=target.inputs,
            postconditions=[postcondition],
            side_effects=target.side_effects,
            required_auth_state=target.required_auth_state,
        )
        return IRBuilder().build(log, flow_registry=doc, flow_criteria=criteria).reused_flows

    # Negated outcomes MUST be rejected
    assert _run("receipt", "send_receipt_test", "Invoice receipt email not sent", "invoice_receipt_email_sent", receipt_entry.flow_id) == []
    assert _run("receipt", "send_receipt_test", "Receipt email failed to send", "invoice_receipt_email_sent", receipt_entry.flow_id) == []
    assert _run("payment", "confirm_payment_test", "Payment not confirmed", "payment_confirmed", payment_confirmed_entry.flow_id) == []
    assert _run("payment", "confirm_payment_test", "No payment confirmed", "payment_confirmed", payment_confirmed_entry.flow_id) == []
    assert _run("checkout-payment", "complete_payment_test", "Payment was unable to complete", "payment_completed", payment_completed_entry.flow_id) == []
    assert _run("order", "submit_order_test", "Order was never submitted", "order_submitted", order_entry.flow_id) == []
    assert _run("order", "submit_order_test", "Order submitted unsuccessfully", "order_submitted", order_entry.flow_id) == []

    # Positive controls MUST succeed
    assert len(_run("receipt", "send_receipt_test", "Invoice receipt email sent", "invoice_receipt_email_sent", receipt_entry.flow_id)) == 1
    assert len(_run("payment", "confirm_payment_test", "Payment confirmed", "payment_confirmed", payment_confirmed_entry.flow_id)) == 1
    assert len(_run("checkout-payment", "complete_payment_test", "Payment completed", "payment_completed", payment_completed_entry.flow_id)) == 1
    assert len(_run("order", "submit_order_test", "Order submitted", "order_submitted", order_entry.flow_id)) == 1

    # Scoped unrelated clause negations MUST NOT falsely reject positive outcomes
    assert len(_run("receipt", "send_receipt_test", "No discount applied; Invoice receipt email sent", "invoice_receipt_email_sent", receipt_entry.flow_id)) == 1
    assert len(_run("payment", "confirm_payment_test", "Tax not included. Payment confirmed.", "payment_confirmed", payment_confirmed_entry.flow_id)) == 1
    assert len(_run("order", "submit_order_test", "Order submitted with no discount", "order_submitted", order_entry.flow_id)) == 1


def test_rebind_rejects_same_flow_id_with_conflicting_snapshot_fields(tmp_path: Path) -> None:
    from src.indexing.flow_registry import FlowApprovalAuditEntry

    repo = tmp_path / "repo"
    registry = tmp_path / "flow_registry.json"
    db = tmp_path / "repo_index.sqlite"

    old_file = _write(
        repo / "src/main/java/com/acme/SourceOrderPage.java",
        """package com.acme;
public class SourceOrderPage {
    public void placeOrder() {}
}
""",
    )
    _write(
        repo / "src/main/java/com/acme/TargetOrderPage.java",
        """package com.acme;
public class TargetOrderPage {
    public void placeOrderV2() {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)

    old_id = "com.acme.SourceOrderPage.placeOrder()"
    target_id = "com.acme.TargetOrderPage.placeOrderV2()"
    verified_old = FlowRegistryManager.verify_flow(
        registry,
        db,
        old_id,
        verified_by="qa.alice",
        preconditions=["cart_ready"],
        inputs=[],
        postconditions=["order_submitted"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )

    # Make old_id stale while TargetOrderPage stays clean
    _write(
        old_file,
        """package com.acme;
public class SourceOrderPage {
    public void placeOrder(String note) {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)

    base_audit = FlowApprovalAuditEntry(
        action="reverified",
        previous_flow_id=old_id,
        previous_class_name=verified_old.class_name,
        previous_fqcn=verified_old.fqcn,
        previous_module_root=verified_old.module_root,
        previous_source_root=verified_old.source_root,
        previous_method_name=verified_old.method_name,
        previous_signature=verified_old.signature,
        previous_source_file=verified_old.source_file,
        previous_source_sha256=verified_old.source_sha256,
        previous_preconditions=("cart_ready",),
        previous_inputs=(),
        previous_postconditions=("order_submitted",),
        previous_side_effects=("order_created",),
        previous_required_auth_state="authenticated",
        previous_verified_by="qa.alice",
        previous_verified_at=verified_old.verified_at,
        archived_at=verified_old.verified_at,
    )

    conflict_mutations = [
        {"previous_class_name": "WrongOrderPage"},
        {"previous_fqcn": "com.other.SourceOrderPage"},
        {"previous_method_name": "cancelOrder"},
        {"previous_signature": "placeOrder(String fake)"},
        {"previous_source_file": "src/main/java/com/other/SourceOrderPage.java"},
        {"previous_source_sha256": "0" * 64},
        {"previous_preconditions": ("tampered_precondition",)},
        {"previous_postconditions": ("tampered_postcondition",)},
        {"previous_side_effects": ("tampered_effect",)},
        {"previous_required_auth_state": "anonymous"},
        {"previous_verified_by": "qa.mallory"},
        {"previous_verified_at": datetime(2024, 1, 1, tzinfo=timezone.utc)},
    ]

    for mutation in conflict_mutations:
        bad_audit = base_audit.model_copy(update=mutation)
        doc = FlowRegistryStore.load(registry)
        rewritten = [
            (
                FlowRegistryEntry(
                    flow_id=e.flow_id,
                    class_name=e.class_name,
                    fqcn=e.fqcn,
                    module_root=e.module_root,
                    source_root=e.source_root,
                    method_name=e.method_name,
                    signature=e.signature,
                    source_file=e.source_file,
                    source_sha256=e.source_sha256,
                    preconditions=e.preconditions,
                    inputs=e.inputs,
                    postconditions=e.postconditions,
                    side_effects=e.side_effects,
                    required_auth_state=e.required_auth_state,
                    verified=e.verified,
                    verified_by=e.verified_by,
                    verified_at=e.verified_at,
                    stale=e.stale,
                    rebound_from_flow_id=e.rebound_from_flow_id,
                    approval_history=(bad_audit,),
                    extracted_evidence=e.extracted_evidence,
                )
                if e.flow_id == target_id
                else e
            )
            for e in doc.flows
        ]
        registry.write_text(
            FlowRegistryDocument(schema_version="1", flows=rewritten).model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        before_bytes = registry.read_bytes()
        with pytest.raises(FlowRegistryError, match="snapshot conflict"):
            FlowRegistryManager.rebind_flow(
                registry,
                db,
                old_id,
                target_id,
                verified_by="qa.bob",
                preconditions=["cart_ready"],
                inputs=[],
                postconditions=["order_submitted"],
                side_effects=["order_created"],
                required_auth_state="authenticated",
            )
        assert registry.read_bytes() == before_bytes


def test_rebind_rejects_fabricated_audit_events_with_matching_snapshots(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    registry = tmp_path / "flow_registry.json"
    db = tmp_path / "repo_index.sqlite"

    old_file = _write(
        repo / "src/main/java/com/acme/ProvenanceSourcePage.java",
        """package com.acme;
public class ProvenanceSourcePage {
    public void confirmCheckout() {}
}
""",
    )
    _write(
        repo / "src/main/java/com/acme/ProvenanceTargetPage.java",
        """package com.acme;
public class ProvenanceTargetPage {
    public void confirmCheckoutV2() {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)

    old_id = "com.acme.ProvenanceSourcePage.confirmCheckout()"
    target_id = "com.acme.ProvenanceTargetPage.confirmCheckoutV2()"
    FlowRegistryManager.verify_flow(
        registry,
        db,
        old_id,
        verified_by="qa.alice",
        preconditions=["cart_ready"],
        inputs=[],
        postconditions=["checkout_confirmed"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )

    # Genuine transition creating an established 'reverified' audit event
    _write(
        old_file,
        """package com.acme;
public class ProvenanceSourcePage {
    // v2
    public void confirmCheckout() {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    reverified = FlowRegistryManager.verify_flow(
        registry,
        db,
        old_id,
        verified_by="qa.bob",
        preconditions=["cart_ready"],
        inputs=[],
        postconditions=["checkout_confirmed"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )
    established_event = reverified.approval_history[0]

    # Drift again so old_id is stale and eligible to rebind
    _write(
        old_file,
        """package com.acme;
public class ProvenanceSourcePage {
    public void confirmCheckout(String promoCode) {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)

    def _write_target_history(history: tuple) -> None:
        doc = FlowRegistryStore.load(registry)
        rewritten = [
            (
                FlowRegistryEntry(
                    flow_id=e.flow_id,
                    class_name=e.class_name,
                    fqcn=e.fqcn,
                    module_root=e.module_root,
                    source_root=e.source_root,
                    method_name=e.method_name,
                    signature=e.signature,
                    source_file=e.source_file,
                    source_sha256=e.source_sha256,
                    preconditions=e.preconditions,
                    inputs=e.inputs,
                    postconditions=e.postconditions,
                    side_effects=e.side_effects,
                    required_auth_state=e.required_auth_state,
                    verified=e.verified,
                    verified_by=e.verified_by,
                    verified_at=e.verified_at,
                    stale=e.stale,
                    rebound_from_flow_id=e.rebound_from_flow_id,
                    approval_history=history,
                    extracted_evidence=e.extracted_evidence,
                )
                if e.flow_id == target_id
                else e
            )
            for e in doc.flows
        ]
        registry.write_text(
            FlowRegistryDocument(schema_version="1", flows=rewritten).model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )

    # 1) Fabricated event: identical snapshot & action, different archived_at -> REJECT & file unchanged
    wrong_time_event = established_event.model_copy(
        update={"archived_at": established_event.archived_at + timedelta(minutes=5)}
    )
    _write_target_history((wrong_time_event,))
    bytes_1 = registry.read_bytes()
    with pytest.raises(FlowRegistryError, match="Unproven approval history event"):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            old_id,
            target_id,
            verified_by="qa.carol",
            preconditions=["cart_ready"],
            inputs=[],
            postconditions=["checkout_confirmed"],
            side_effects=["order_created"],
            required_auth_state="authenticated",
        )
    assert registry.read_bytes() == bytes_1

    # 2) Fabricated event: identical snapshot & archived_at, different action -> REJECT & file unchanged
    wrong_action_event = established_event.model_copy(update={"action": "rebound_from"})
    _write_target_history((wrong_action_event,))
    bytes_2 = registry.read_bytes()
    with pytest.raises(FlowRegistryError, match="Unproven approval history event"):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            old_id,
            target_id,
            verified_by="qa.carol",
            preconditions=["cart_ready"],
            inputs=[],
            postconditions=["checkout_confirmed"],
            side_effects=["order_created"],
            required_auth_state="authenticated",
        )
    assert registry.read_bytes() == bytes_2

    # 3) Genuine established event matching action, archived_at, and snapshot -> SUCCEEDS & preserves stale old_id
    _write_target_history((established_event,))
    rebound = FlowRegistryManager.rebind_flow(
        registry,
        db,
        old_id,
        target_id,
        verified_by="qa.carol",
        preconditions=["cart_ready"],
        inputs=[],
        postconditions=["checkout_confirmed"],
        side_effects=["order_created"],
        required_auth_state="authenticated",
    )
    assert rebound.verified is True
    assert rebound.rebound_from_flow_id == old_id
    assert len(rebound.approval_history) == 2
    assert rebound.approval_history[0] == established_event
    assert rebound.approval_history[1].action == "rebound_from"
    assert rebound.approval_history[1].previous_flow_id == old_id
    after = {e.flow_id: e for e in FlowRegistryStore.load(registry).flows}
    assert after[old_id].verified is True
    assert after[old_id].stale is True


def test_audit_append_provenance_blocks_unauthenticated_mutations_and_save(tmp_path: Path) -> None:
    from src.indexing.flow_registry import FlowApprovalAuditEntry, _AuditTransitionGrant

    repo = tmp_path / "repo"
    registry = tmp_path / "flow_registry.json"
    db = tmp_path / "repo_index.sqlite"

    java_file = _write(
        repo / "src/main/java/com/acme/AuditProvPage.java",
        """package com.acme;
public class AuditProvPage {
    public void runFlow() {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    fid = "com.acme.AuditProvPage.runFlow()"

    verified = FlowRegistryManager.verify_flow(
        registry,
        db,
        fid,
        verified_by="qa.alice",
        preconditions=["ready"],
        inputs=[],
        postconditions=["done"],
        side_effects=[],
        required_auth_state="authenticated",
    )

    # Non-human previous_verified_by is rejected by FlowApprovalAuditEntry schema itself
    with pytest.raises(ValidationError):
        FlowApprovalAuditEntry(
            action="reverified",
            previous_flow_id=fid,
            previous_signature=verified.signature,
            previous_source_file=verified.source_file,
            previous_source_sha256=verified.source_sha256,
            previous_verified_by="llm-assistant",
            previous_verified_at=verified.verified_at,
            archived_at=datetime.now(timezone.utc),
        )

    fabricated_audit = FlowApprovalAuditEntry(
        action="reverified",
        previous_flow_id=fid,
        previous_class_name=verified.class_name,
        previous_fqcn=verified.fqcn,
        previous_method_name=verified.method_name,
        previous_signature=verified.signature,
        previous_source_file=verified.source_file,
        previous_source_sha256=verified.source_sha256,
        previous_preconditions=("ready",),
        previous_postconditions=("done",),
        previous_verified_by="qa.alice",
        previous_verified_at=verified.verified_at,
        archived_at=datetime.now(timezone.utc),
    )

    # Direct arbitrary audit append via model_copy() and with_appended_audit() are rejected
    with pytest.raises(FlowRegistryError, match="provenance|integrity"):
        verified.model_copy(update={"approval_history": (fabricated_audit,)})
    with pytest.raises(FlowRegistryError, match="provenance"):
        verified.with_appended_audit(fabricated_audit)

    # Persistence boundary rejects saving caller-fabricated audit history on existing or new files
    tampered_entry = FlowRegistryEntry(
        flow_id=fid,
        class_name=verified.class_name,
        fqcn=verified.fqcn,
        module_root=verified.module_root,
        source_root=verified.source_root,
        method_name=verified.method_name,
        signature=verified.signature,
        source_file=verified.source_file,
        source_sha256=verified.source_sha256,
        preconditions=verified.preconditions,
        inputs=verified.inputs,
        postconditions=verified.postconditions,
        side_effects=verified.side_effects,
        required_auth_state=verified.required_auth_state,
        verified=True,
        verified_by="qa.bob",
        verified_at=datetime.now(timezone.utc),
        stale=False,
        approval_history=(fabricated_audit,),
    )
    with pytest.raises(FlowRegistryError, match="Audit provenance violation"):
        FlowRegistryStore.save(registry, FlowRegistryDocument(flows=[tampered_entry]))
    with pytest.raises(FlowRegistryError, match="Audit provenance violation"):
        FlowRegistryStore.save(tmp_path / "brand_new.json", FlowRegistryDocument(flows=[tampered_entry]))

    # Spoofed _AuditTransitionGrant with forged sentinel or inconsistent snapshot is also rejected
    forged_grant = _AuditTransitionGrant(
        operation="verify_flow",
        allowed_histories={fid: (fabricated_audit,)},
        sentinel=object(),
    )
    with pytest.raises(FlowRegistryError, match="Audit provenance violation"):
        FlowRegistryStore.save(
            registry,
            FlowRegistryDocument(flows=[tampered_entry]),
            _transition_grant=forged_grant,
        )

    # Legitimate re-verification and re-seeding succeed and preserve valid provenance
    _write(
        java_file,
        """package com.acme;
public class AuditProvPage {
    // comment
    public void runFlow() {}
}
""",
    )
    RepoIndexer(repo, db).index()
    seed_report = FlowRegistryManager.seed_from_index(db, registry)
    assert seed_report.verified_marked_stale == 1
    reverified = FlowRegistryManager.verify_flow(
        registry,
        db,
        fid,
        verified_by="qa.bob",
        preconditions=["ready"],
        inputs=[],
        postconditions=["done"],
        side_effects=[],
        required_auth_state="authenticated",
    )
    assert len(reverified.approval_history) == 1
    assert reverified.approval_history[0].action == "reverified"
    assert reverified.approval_history[0].previous_verified_by == "qa.alice"


def test_rebind_enforces_ordered_subsequence_and_rejects_duplicates(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    registry = tmp_path / "flow_registry.json"
    db = tmp_path / "repo_index.sqlite"

    old_file = _write(
        repo / "src/main/java/com/acme/OrderSeqSourcePage.java",
        """package com.acme;
public class OrderSeqSourcePage {
    public void finalizeCart() {}
}
""",
    )
    _write(
        repo / "src/main/java/com/acme/OrderSeqTargetPage.java",
        """package com.acme;
public class OrderSeqTargetPage {
    public void finalizeCartV2() {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)

    old_id = "com.acme.OrderSeqSourcePage.finalizeCart()"
    target_id = "com.acme.OrderSeqTargetPage.finalizeCartV2()"

    FlowRegistryManager.verify_flow(
        registry,
        db,
        old_id,
        verified_by="qa.alice",
        preconditions=["cart_open"],
        inputs=[],
        postconditions=["cart_finalized"],
        side_effects=["cart_locked"],
        required_auth_state="authenticated",
    )

    _write(
        old_file,
        """package com.acme;
public class OrderSeqSourcePage {
    // v2
    public void finalizeCart() {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    reverified_1 = FlowRegistryManager.verify_flow(
        registry,
        db,
        old_id,
        verified_by="qa.bob",
        preconditions=["cart_open"],
        inputs=[],
        postconditions=["cart_finalized"],
        side_effects=["cart_locked"],
        required_auth_state="authenticated",
    )
    event_1 = reverified_1.approval_history[0]

    _write(
        old_file,
        """package com.acme;
public class OrderSeqSourcePage {
    // v3
    public void finalizeCart() {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)
    reverified_2 = FlowRegistryManager.verify_flow(
        registry,
        db,
        old_id,
        verified_by="qa.carol",
        preconditions=["cart_open"],
        inputs=[],
        postconditions=["cart_finalized"],
        side_effects=["cart_locked"],
        required_auth_state="authenticated",
    )
    event_2 = reverified_2.approval_history[1]

    # Drift source again so it is stale and ready to rebind
    _write(
        old_file,
        """package com.acme;
public class OrderSeqSourcePage {
    public void finalizeCart(String currency) {}
}
""",
    )
    RepoIndexer(repo, db).index()
    FlowRegistryManager.seed_from_index(db, registry)

    def _set_target_history(history: tuple) -> None:
        doc = FlowRegistryStore.load(registry)
        rewritten = [
            (
                FlowRegistryEntry(
                    flow_id=e.flow_id,
                    class_name=e.class_name,
                    fqcn=e.fqcn,
                    module_root=e.module_root,
                    source_root=e.source_root,
                    method_name=e.method_name,
                    signature=e.signature,
                    source_file=e.source_file,
                    source_sha256=e.source_sha256,
                    preconditions=e.preconditions,
                    inputs=e.inputs,
                    postconditions=e.postconditions,
                    side_effects=e.side_effects,
                    required_auth_state=e.required_auth_state,
                    verified=e.verified,
                    verified_by=e.verified_by,
                    verified_at=e.verified_at,
                    stale=e.stale,
                    rebound_from_flow_id=e.rebound_from_flow_id,
                    approval_history=history,
                    extracted_evidence=e.extracted_evidence,
                )
                if e.flow_id == target_id
                else e
            )
            for e in doc.flows
        ]
        registry.write_text(
            FlowRegistryDocument(schema_version="1", flows=rewritten).model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )

    # 1) Duplicate genuine event in target history -> REJECT & registry bytes unchanged
    _set_target_history((event_1, event_1))
    before_dup = registry.read_bytes()
    with pytest.raises(FlowRegistryError, match="Duplicate approval history event"):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            old_id,
            target_id,
            verified_by="qa.dave",
            preconditions=["cart_open"],
            inputs=[],
            postconditions=["cart_finalized"],
            side_effects=["cart_locked"],
            required_auth_state="authenticated",
        )
    assert registry.read_bytes() == before_dup

    # 2) Two genuine events in reverse chronological order -> REJECT & registry bytes unchanged
    _set_target_history((event_2, event_1))
    before_rev = registry.read_bytes()
    with pytest.raises(FlowRegistryError, match="Out-of-order approval history event"):
        FlowRegistryManager.rebind_flow(
            registry,
            db,
            old_id,
            target_id,
            verified_by="qa.dave",
            preconditions=["cart_open"],
            inputs=[],
            postconditions=["cart_finalized"],
            side_effects=["cart_locked"],
            required_auth_state="authenticated",
        )
    assert registry.read_bytes() == before_rev

    # 3) Correctly ordered partial history (event_2,) -> ACCEPTED, retains authoritative chronology (event_1, event_2, rebound_from)
    _set_target_history((event_2,))
    rebound = FlowRegistryManager.rebind_flow(
        registry,
        db,
        old_id,
        target_id,
        verified_by="qa.dave",
        preconditions=["cart_open"],
        inputs=[],
        postconditions=["cart_finalized"],
        side_effects=["cart_locked"],
        required_auth_state="authenticated",
    )
    assert rebound.verified is True
    assert rebound.rebound_from_flow_id == old_id
    assert len(rebound.approval_history) == 3
    assert rebound.approval_history[:2] == (event_1, event_2)
    assert rebound.approval_history[2].action == "rebound_from"
    assert rebound.approval_history[2].previous_flow_id == old_id

    after = {e.flow_id: e for e in FlowRegistryStore.load(registry).flows}
    assert after[old_id].verified is True
    assert after[old_id].stale is True
