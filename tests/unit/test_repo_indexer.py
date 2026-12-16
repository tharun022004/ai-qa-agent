from __future__ import annotations

import hashlib
import sqlite3
import subprocess
from pathlib import Path

import main as cli_main
from src.indexing.parser_base import derive_module_and_source_root
from src.indexing import (
    ParsedClass,
    ParsedFileResult,
    ParsedLocator,
    ParsedMethod,
    ParsedParameter,
    RepoIndexer,
    RepoRetriever,
    sanitize_fts5_query,
)


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_index_organized_pom_repo_inheritance_and_composition(tmp_path: Path):
    repo = tmp_path / "java_pom_repo"
    db = tmp_path / "repo_index.sqlite"

    _write(
        repo / "src/main/java/com/acme/pages/BasePage.java",
        """
        package com.acme.pages;
        import org.openqa.selenium.WebDriver;
        import org.openqa.selenium.WebElement;
        import org.openqa.selenium.support.FindBy;

        public class BasePage {
            @FindBy(css = "header .brand-logo")
            protected WebElement brandLogo;
            protected WebDriver driver;
        }
        """,
    )
    _write(
        repo / "src/main/java/com/acme/components/HeaderComponent.java",
        """
        package com.acme.components;
        import org.openqa.selenium.By;

        public class HeaderComponent {
            public static final By CART_LINK = By.id("nav-cart");
        }
        """,
    )
    _write(
        repo / "src/main/java/com/acme/pages/LoginPage.java",
        """
        package com.acme.pages;
        import com.acme.components.HeaderComponent;
        import org.openqa.selenium.By;
        import org.openqa.selenium.WebElement;
        import org.openqa.selenium.support.FindBy;

        public class LoginPage extends BasePage {
            private HeaderComponent header;

            @FindBy(id = "username")
            private WebElement usernameInput;

            private static final By PASSWORD_INPUT = By.name("password");

            /**
             * Sign in to the portal and open dashboard.
             * @precondition login_page_visible
             * @postcondition dashboard_visible
             * @sideEffect authenticated_session_created
             * @auth anonymous
             */
            public DashboardPage login(String username, String password) {
                driver.get("/login");
                driver.findElement(PASSWORD_INPUT).sendKeys(password);
                return new DashboardPage(driver);
            }
        }
        """,
    )
    _write(
        repo / "src/main/java/com/acme/pages/DashboardPage.java",
        """
        package com.acme.pages;
        import org.openqa.selenium.By;

        public class DashboardPage extends BasePage {
            private static final By ORDERS_TAB = By.xpath("//*[@data-testid='orders-tab']");
            public void openOrders() {
                driver.findElement(ORDERS_TAB).click();
            }
        }
        """,
    )

    stats = RepoIndexer(repo, db).index()
    assert stats.total_files_scanned == 4
    assert stats.files_added == 4
    assert stats.files_errored == 0

    retriever = RepoRetriever(db)
    hits = retriever.search_methods(
        "login portal",
        route_hint="/login",
        page_hint="LoginPage",
        required_params=["username", "password"],
        auth_state="anonymous",
    )
    assert hits
    top = hits[0]
    assert top.flow_id == "com.acme.pages.LoginPage.login(String,String)"
    assert top.navigates_to == "DashboardPage"
    assert top.preconditions == ["login_page_visible"]
    assert top.postconditions == ["dashboard_visible"]
    assert top.side_effects == ["authenticated_session_created"]
    assert "/login" in top.route_hints

    locators = retriever.get_class_locators("LoginPage")
    fields = {loc.field_name: loc for loc in locators}
    assert "usernameInput" in fields
    assert fields["brandLogo"].inherited_from == "BasePage"
    assert fields["CART_LINK"].composed_via == "HeaderComponent"

    graph = retriever.get_related_classes("LoginPage")
    assert graph is not None
    assert graph.superclass == "BasePage"
    assert "HeaderComponent" in graph.composed_types
    assert "DashboardPage" in graph.navigates_to

    prompt_summary = RepoRetriever.format_prompt_candidates(hits, max_chars=500)
    assert "LoginPage.login(String username, String password)" in prompt_summary
    assert "driver.findElement" not in prompt_summary


def test_index_separate_locator_constants_and_cross_file_resolution(tmp_path: Path):
    repo = tmp_path / "const_repo"
    db = tmp_path / "repo_index.sqlite"

    _write(
        repo / "src/locators/LoginLocators.java",
        """
        package com.acme.locators;
        import org.openqa.selenium.By;

        public class LoginLocators {
            public static final String SUBMIT_XPATH = "//button[@data-testid='submit-login']";
            public static final By EMAIL_FIELD = By.cssSelector("input[type='email']");
        }
        """,
    )
    login_page = _write(
        repo / "src/pages/LoginPage.java",
        """
        package com.acme.pages;
        import com.acme.locators.LoginLocators;
        import org.openqa.selenium.WebElement;
        import org.openqa.selenium.support.FindBy;

        public class LoginPage {
            @FindBy(xpath = LoginLocators.SUBMIT_XPATH)
            private WebElement submitButton;
        }
        """,
    )

    stats1 = RepoIndexer(repo, db).index()
    assert stats1.files_added == 2

    retriever = RepoRetriever(db)
    locs = retriever.get_class_locators("LoginPage")
    assert len(locs) == 1
    assert locs[0].locator_value == "//button[@data-testid='submit-login']"
    assert locs[0].resolved_from_constant == "LoginLocators.SUBMIT_XPATH"

    # Incremental edit on LoginPage referencing EMAIL_FIELD without modifying LoginLocators
    _write(
        login_page,
        """
        package com.acme.pages;
        import com.acme.locators.LoginLocators;
        import org.openqa.selenium.WebElement;
        import org.openqa.selenium.support.FindBy;

        public class LoginPage {
            @FindBy(xpath = LoginLocators.SUBMIT_XPATH)
            private WebElement submitButton;
            @FindBy(css = LoginLocators.EMAIL_FIELD)
            private WebElement emailInput;
        }
        """,
    )
    stats2 = RepoIndexer(repo, db).index()
    assert stats2.files_updated == 1
    assert stats2.files_unchanged == 1
    locs2 = retriever.get_class_locators("LoginPage")
    by_field = {loc.field_name: loc for loc in locs2}
    assert by_field["emailInput"].locator_value == "input[type='email']"
    assert by_field["emailInput"].resolved_from_constant == "LoginLocators.EMAIL_FIELD"


def test_index_flat_unorganized_java_repo(tmp_path: Path):
    repo = tmp_path / "flat_repo"
    db = tmp_path / "repo_index.sqlite"

    _write(
        repo / "DbHelper.java",
        """
        public class DbHelper {
            public String fetchOrderId(String user) {
                return "ORD-100";
            }
        }
        """,
    )
    _write(
        repo / "CheckoutFlowTest.java",
        """
        import org.openqa.selenium.By;
        import org.testng.annotations.Test;

        public class CheckoutFlowTest {
            @Test
            public void verifyCheckout() {
                DbHelper db = new DbHelper();
                db.fetchOrderId("alice");
                By btn = By.xpath("//*[@id='checkout']");
            }
        }
        """,
    )

    stats = RepoIndexer(repo, db).index()
    assert stats.total_files_scanned == 2
    assert stats.files_added == 2

    retriever = RepoRetriever(db)
    assert retriever.get_file_status("DbHelper.java")["layout_role"] == "utility"
    assert retriever.get_file_status("CheckoutFlowTest.java")["layout_role"] == "test_flow"
    db_hits = retriever.search_methods("fetchOrderId")
    assert db_hits and db_hits[0].call_count >= 1
    loc_hits = retriever.search_locators("checkout")
    assert loc_hits and loc_hits[0].locator_value == "//*[@id='checkout']"


def test_overloaded_methods_and_parameterized_format_locators(tmp_path: Path):
    repo = tmp_path / "overload_repo"
    db = tmp_path / "repo_index.sqlite"

    _write(
        repo / "AuthPage.java",
        """
        import org.openqa.selenium.By;

        public class AuthPage {
            public void login(String user, String pass) {}
            public void login(String user, String pass, String tenant) {}
            public By orderRowButton(String orderId) {
                return By.xpath(String.format("//tr[td='%s']//button", orderId));
            }
        }
        """,
    )

    RepoIndexer(repo, db).index()
    retriever = RepoRetriever(db)
    hits = retriever.search_methods("login", top_k=10)
    flow_ids = {h.flow_id for h in hits}
    assert "AuthPage.login(String,String)" in flow_ids
    assert "AuthPage.login(String,String,String)" in flow_ids

    locs = retriever.get_class_locators("AuthPage")
    param_loc = next(loc for loc in locs if loc.field_name == "orderRowButton")
    assert param_loc.strategy == "xpath"
    assert param_loc.is_parameterized is True
    assert param_loc.parameter_count == 1
    assert "%s" in param_loc.locator_value


def test_incremental_edit_rename_delete_and_duplicate_content_safety(tmp_path: Path):
    # Part A: Non-Git repository tests unique SHA-256 rename vs ambiguous duplicate-content safety
    nongit_repo = tmp_path / "nongit_java_repo"
    nongit_db = tmp_path / "nongit_index.sqlite"
    _write(nongit_repo / "UniqueOld.java", "public class UniqueOld { public void runUnique() {} }\n")
    _write(nongit_repo / "DupA.java", "public class DuplicateHelper { public void ping() {} }\n")
    _write(nongit_repo / "DupB.java", "public class DuplicateHelper { public void ping() {} }\n")
    assert RepoIndexer(nongit_repo, nongit_db).index().files_added == 3

    (nongit_repo / "UniqueOld.java").unlink()
    _write(nongit_repo / "UniqueMoved.java", "public class UniqueOld { public void runUnique() {} }\n")
    (nongit_repo / "DupA.java").unlink()
    (nongit_repo / "DupB.java").unlink()
    _write(nongit_repo / "DupMoved1.java", "public class DuplicateHelper { public void ping() {} }\n")
    _write(nongit_repo / "DupMoved2.java", "public class DuplicateHelper { public void ping() {} }\n")

    ng_stats = RepoIndexer(nongit_repo, nongit_db).index()
    assert ng_stats.files_renamed == 1
    assert ng_stats.renamed_pairs == [("UniqueOld.java", "UniqueMoved.java")]
    assert ng_stats.ambiguous_renames == 2

    # Part B: Git repository tests git rename detection, deletion, and branch-switch drift
    repo = tmp_path / "git_java_repo"
    db = tmp_path / "repo_index.sqlite"
    repo.mkdir()

    def git(*args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    git("init")
    git("config", "user.email", "qa@example.com")
    git("config", "user.name", "QA Bot")

    _write(
        repo / "OldCartPage.java",
        """
        public class OldCartPage {
            public void openCart() {}
        }
        """,
    )
    _write(
        repo / "TempPage.java",
        "public class TempPage { public void tempStep() {} }\n",
    )
    git("add", ".")
    git("commit", "-m", "initial")

    indexer = RepoIndexer(repo, db)
    stats1 = indexer.index()
    assert stats1.files_added == 2

    git("mv", "OldCartPage.java", "NewCartPage.java")
    _write(
        repo / "NewCartPage.java",
        """
        public class NewCartPage {
            public void openCart() {}
        }
        """,
    )
    (repo / "TempPage.java").unlink()
    git("add", "-A")
    git("commit", "-m", "rename and delete")

    stats2 = indexer.index()
    assert stats2.branch_or_commit_changed is True
    assert stats2.files_renamed == 1
    assert ("OldCartPage.java", "NewCartPage.java") in stats2.renamed_pairs
    assert stats2.files_deleted == 1

    retriever = RepoRetriever(db)
    assert retriever.get_file_status("OldCartPage.java") is None
    assert retriever.get_file_status("TempPage.java") is None
    assert retriever.search_methods("tempStep") == []
    cart_hits = retriever.search_methods("openCart")
    assert len(cart_hits) == 1 and cart_hits[0].class_name == "NewCartPage"

    # Branch switch reverting commit restores OldCartPage without stale NewCartPage
    first_sha = git("rev-list", "--max-parents=0", "HEAD")
    git("checkout", "-b", "baseline_branch", first_sha)
    stats3 = indexer.index()
    assert stats3.branch_or_commit_changed is True
    assert retriever.get_file_status("NewCartPage.java") is None
    assert retriever.search_methods("openCart")[0].class_name == "OldCartPage"


def test_syntax_error_preserves_last_known_good_snapshot_and_excludes_stale_by_default(tmp_path: Path):
    repo = tmp_path / "syntax_repo"
    db = tmp_path / "repo_index.sqlite"

    orders_file = _write(
        repo / "OrdersPage.java",
        """
        import org.openqa.selenium.By;

        public class OrdersPage {
            private static final By FILTER_BTN = By.id("apply-filter");
            public void filterOrders(String status) {}
        }
        """,
    )
    good_sha = _sha(orders_file)

    stats1 = RepoIndexer(repo, db).index()
    assert stats1.files_added == 1
    assert stats1.files_errored == 0

    retriever = RepoRetriever(db)
    assert len(retriever.search_methods("filterOrders")) == 1
    status_ok = retriever.get_file_status("OrdersPage.java")
    assert status_ok is not None
    assert status_ok["last_parsed_sha"] == good_sha
    assert status_ok["latest_attempted_sha"] == good_sha

    # Introduce syntax error: preserve last-known-good snapshot, never silently expose stale symbols
    _write(
        orders_file,
        "public class OrdersPage { public void filterOrders( { broken ",
    )
    broken_sha = _sha(orders_file)
    stats2 = RepoIndexer(repo, db).index()
    assert stats2.files_errored == 1

    status_err = retriever.get_file_status("OrdersPage.java")
    assert status_err is not None
    assert status_err["parse_status"] == "error"
    assert status_err["last_parsed_sha"] == good_sha
    assert status_err["latest_attempted_sha"] == broken_sha
    assert status_err["error_message"]

    assert retriever.search_methods("filterOrders") == []
    assert retriever.search_locators("apply") == []
    assert retriever.get_class_locators("OrdersPage") == []

    stale_hits = retriever.search_methods("filterOrders", include_stale=True)
    assert len(stale_hits) == 1
    assert stale_hits[0].is_stale is True
    assert stale_hits[0].parse_status == "error"
    assert stale_hits[0].last_parsed_sha == good_sha
    assert stale_hits[0].latest_attempted_sha == broken_sha

    # Fix syntax error -> becomes current again cleanly
    _write(
        orders_file,
        """
        import org.openqa.selenium.By;

        public class OrdersPage {
            private static final By FILTER_BTN = By.id("apply-filter-v2");
            public void filterOrders(String status) {}
        }
        """,
    )
    fixed_sha = _sha(orders_file)
    stats3 = RepoIndexer(repo, db).index()
    assert stats3.files_updated == 1
    assert stats3.files_errored == 0
    recovered_hits = retriever.search_methods("filterOrders")
    assert len(recovered_hits) == 1 and recovered_hits[0].is_stale is False
    assert retriever.get_file_status("OrdersPage.java")["last_parsed_sha"] == fixed_sha


def test_interrupted_indexing_recovery_reconciles_state(tmp_path: Path):
    repo = tmp_path / "recover_repo"
    db = tmp_path / "repo_index.sqlite"

    f1 = _write(repo / "PageOne.java", "public class PageOne { public void stepOne() {} }\n")
    _write(repo / "PageTwo.java", "public class PageTwo { public void stepTwo() {} }\n")

    RepoIndexer(repo, db).index()

    # Simulate an interrupted mid-run state in SQLite + deleted/edited disk changes
    with sqlite3.connect(str(db)) as conn:
        conn.execute("UPDATE index_meta SET value = 'in_progress' WHERE key = 'build_state'")
        conn.commit()
    (repo / "PageTwo.java").unlink()
    _write(f1, "public class PageOne { public void stepOneUpdated() {} }\n")

    stats = RepoIndexer(repo, db).index()
    assert stats.recovered_from_interrupted_run is True
    assert stats.files_deleted == 1
    assert stats.files_updated == 1

    retriever = RepoRetriever(db)
    assert retriever.get_index_metadata()["build_state"] == "clean"
    assert retriever.search_methods("stepTwo") == []
    assert retriever.search_methods("stepOneUpdated")[0].flow_id == "PageOne.stepOneUpdated()"


def test_fts5_query_sanitization_punctuation_and_cli_entrypoint(tmp_path: Path, capsys, monkeypatch):
    import sys

    repo = tmp_path / "fts_repo"
    db = tmp_path / "repo_index.sqlite"

    _write(
        repo / "SearchPage.java",
        """
        import org.openqa.selenium.By;

        public class SearchPage {
            private static final By SEARCH_BOX = By.cssSelector("input[name='q-search']");
            /**
             * Search orders by SKU or email.
             */
            public void searchCatalog(String queryText) {}
        }
        """,
    )
    RepoIndexer(repo, db).index()
    retriever = RepoRetriever(db)

    punctuation_queries = [
        "SearchPage.searchCatalog(queryText)",
        "/catalog/search?q=widget-1&sort=asc",
        "user@example.com:8443/login",
        "//input[@data-testid='q-search']",
        "---///()::@@",
        "AND OR NOT NEAR",
        "",
    ]
    for raw in punctuation_queries:
        _ = sanitize_fts5_query(raw)
        methods = retriever.search_methods(raw)
        locs = retriever.search_locators(raw)
        assert isinstance(methods, list)
        assert isinstance(locs, list)

    assert retriever.search_methods("SearchPage.searchCatalog(queryText)")[0].method_name == "searchCatalog"

    monkeypatch.setattr(sys, "argv", ["main.py", "index", str(repo), "--db", str(db), "--query", "searchCatalog"])
    exit_code = cli_main.main()
    assert exit_code == 0
    captured = capsys.readouterr().out
    assert "Indexed 1 Java files" in captured
    assert "SearchPage.searchCatalog(String queryText)" in captured


def test_failed_rename_preserves_last_known_good_snapshot_and_recovers(tmp_path: Path):
    repo = tmp_path / "failed_rename_repo"
    db = tmp_path / "repo_index.sqlite"
    repo.mkdir()

    def git(*args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    git("init")
    git("config", "user.email", "qa@example.com")
    git("config", "user.name", "QA Bot")

    old_file = _write(
        repo / "AccountPage.java",
        """
        import org.openqa.selenium.By;

        public class AccountPage {
            private static final By SAVE_BTN = By.id("save-account");
            public void saveProfile() {}
        }
        """,
    )
    old_sha = _sha(old_file)
    git("add", ".")
    git("commit", "-m", "initial")
    assert RepoIndexer(repo, db).index().files_added == 1

    # Git rename + syntax error in replacement file
    git("mv", "AccountPage.java", "ProfileSettingsPage.java")
    new_file = _write(
        repo / "ProfileSettingsPage.java",
        "public class ProfileSettingsPage { public void saveProfile( { broken ",
    )
    broken_sha = _sha(new_file)

    stats = RepoIndexer(repo, db).index()
    assert stats.files_renamed == 0
    assert stats.files_errored == 1
    assert ("AccountPage.java", "ProfileSettingsPage.java") in stats.failed_renames

    retriever = RepoRetriever(db)
    status = retriever.get_file_status("AccountPage.java")
    assert status is not None
    assert status["last_parsed_sha"] == old_sha
    assert status["latest_attempted_sha"] == broken_sha
    assert status["parse_status"] == "error"
    assert status["pending_rename_path"] == "ProfileSettingsPage.java"

    # Stale symbols excluded by default, preserved snapshot accessible with include_stale=True
    assert retriever.search_methods("saveProfile") == []
    stale = retriever.search_methods("saveProfile", include_stale=True)
    assert len(stale) == 1
    assert stale[0].is_stale is True
    assert stale[0].class_name == "AccountPage"

    # Fix replacement file -> migration completes atomically and removes old record
    _write(
        new_file,
        """
        import org.openqa.selenium.By;

        public class ProfileSettingsPage {
            private static final By SAVE_BTN = By.id("save-profile");
            public void saveProfile() {}
        }
        """,
    )
    stats_fixed = RepoIndexer(repo, db).index()
    assert stats_fixed.files_renamed == 1
    assert stats_fixed.files_errored == 0
    assert retriever.get_file_status("AccountPage.java") is None
    hits = retriever.search_methods("saveProfile")
    assert len(hits) == 1 and hits[0].class_name == "ProfileSettingsPage"


def test_constant_deletion_clears_stale_resolved_locator_in_table_and_fts(tmp_path: Path):
    repo = tmp_path / "const_stale_repo"
    db = tmp_path / "repo_index.sqlite"

    const_file = _write(
        repo / "CheckoutLocators.java",
        """
        public class CheckoutLocators {
            public static final String PAY_BTN_XPATH = "//button[@data-testid='pay-now-unique']";
        }
        """,
    )
    _write(
        repo / "CheckoutPage.java",
        """
        import org.openqa.selenium.WebElement;
        import org.openqa.selenium.support.FindBy;

        public class CheckoutPage {
            @FindBy(xpath = CheckoutLocators.PAY_BTN_XPATH)
            private WebElement payButton;
        }
        """,
    )
    RepoIndexer(repo, db).index()
    retriever = RepoRetriever(db)

    resolved_locs = retriever.search_locators("unique")
    assert len(resolved_locs) == 2
    checkout_loc = next(loc for loc in resolved_locs if loc.class_name == "CheckoutPage")
    assert checkout_loc.resolved_from_constant == "CheckoutLocators.PAY_BTN_XPATH"

    # Delete constant from CheckoutLocators.java (or rename it)
    _write(const_file, "public class CheckoutLocators { public static final String OTHER_ID = \"other\"; }\n")
    RepoIndexer(repo, db).index()

    # Old resolved value must be gone from both locators table and locators_fts
    assert retriever.search_locators("unique") == []
    locs = retriever.get_class_locators("CheckoutPage")
    assert len(locs) == 1
    assert locs[0].locator_value == "CheckoutLocators.PAY_BTN_XPATH"
    assert locs[0].raw_expression == "CheckoutLocators.PAY_BTN_XPATH"
    assert locs[0].resolved_from_constant is None


def test_findbys_findall_constant_strategy_constructors_and_nested_fqcn(tmp_path: Path):
    repo = tmp_path / "java_ast_features"
    db = tmp_path / "repo_index.sqlite"

    _write(
        repo / "src/com/example/LoginPage.java",
        """
        package com.example;
        import org.openqa.selenium.By;
        import org.openqa.selenium.WebDriver;
        import org.openqa.selenium.WebElement;
        import org.openqa.selenium.support.FindAll;
        import org.openqa.selenium.support.FindBy;
        import org.openqa.selenium.support.FindBys;
        import org.openqa.selenium.support.PageFactory;

        public class LoginPage {
            public static final String LOGIN_ID = "login";
            public static final String SUBMIT_CSS = "button.submit-btn";
            public static final String FIELD_NAME = "username";
            public static final String ERROR_XPATH = "//div[@role='alert']";

            @FindBys({
                @FindBy(id = "form-container"),
                @FindBy(css = "input.email")
            })
            private WebElement chainedEmail;

            @FindAll({
                @FindBy(id = "primary-submit"),
                @FindBy(xpath = "//button[text()='Submit']")
            })
            private WebElement fallbackSubmit;

            public LoginPage(WebDriver driver) {
                PageFactory.initElements(driver, this);
                driver.findElement(By.cssSelector(".ctor-marker"));
            }

            public static class InnerModal {
                @FindBy(id = "inner-ok")
                private WebElement okButton;
                public void confirmModal() {}
            }
        }
        """,
    )

    RepoIndexer(repo, db).index()
    retriever = RepoRetriever(db)

    locs = retriever.get_class_locators("com.example.LoginPage")
    by_field_group = [(l.field_name, l.strategy, l.locator_value, l.group_kind, l.group_index) for l in locs]

    # Constant strategy inference
    assert ("LOGIN_ID", "id", "login", "single", 0) in by_field_group
    assert ("SUBMIT_CSS", "css", "button.submit-btn", "single", 0) in by_field_group
    assert ("FIELD_NAME", "name", "username", "single", 0) in by_field_group
    assert ("ERROR_XPATH", "xpath", "//div[@role='alert']", "single", 0) in by_field_group

    # @FindBys chained AND grouping
    findbys = [l for l in locs if l.field_name == "chainedEmail"]
    assert len(findbys) == 2
    assert {l.group_kind for l in findbys} == {"find_bys"}
    assert len({l.group_id for l in findbys}) == 1
    assert [(l.group_index, l.strategy, l.locator_value) for l in findbys] == [
        (0, "id", "form-container"),
        (1, "css", "input.email"),
    ]

    # @FindAll fallback OR grouping
    findall = [l for l in locs if l.field_name == "fallbackSubmit"]
    assert len(findall) == 2
    assert {l.group_kind for l in findall} == {"find_all"}
    assert len({l.group_id for l in findall}) == 1
    assert [(l.group_index, l.strategy, l.locator_value) for l in findall] == [
        (0, "id", "primary-submit"),
        (1, "xpath", "//button[text()='Submit']"),
    ]

    # Constructor By.* extraction
    assert any(l.strategy == "css" and l.locator_value == ".ctor-marker" for l in locs)

    # Nested class FQCN
    inner_graph = retriever.get_related_classes("com.example.LoginPage.InnerModal")
    assert inner_graph is not None
    assert inner_graph.fqcn == "com.example.LoginPage.InnerModal"
    assert retriever.get_class_locators("com.example.LoginPage.InnerModal")[0].locator_value == "inner-ok"


def test_duplicate_simple_class_names_and_receiver_scoped_call_count(tmp_path: Path):
    repo = tmp_path / "dup_pkg_repo"
    db = tmp_path / "repo_index.sqlite"

    _write(
        repo / "src/com/pkg1/SharedWidget.java",
        """
        package com.pkg1;
        import org.openqa.selenium.By;

        public class SharedWidget {
            private static final By WIDGET_BTN = By.id("pkg1-btn");
            public void findElement() {}
            public void submitWidget() {}
        }
        """,
    )
    _write(
        repo / "src/com/pkg2/SharedWidget.java",
        """
        package com.pkg2;
        import org.openqa.selenium.By;

        public class SharedWidget {
            private static final By WIDGET_BTN = By.id("pkg2-btn");
            public void resetWidget() {}
        }
        """,
    )
    _write(
        repo / "src/com/tests/WidgetConsumerTest.java",
        """
        package com.tests;
        import com.pkg1.SharedWidget;
        import org.openqa.selenium.By;
        import org.openqa.selenium.WebDriver;

        public class WidgetConsumerTest {
            public void runTest(WebDriver driver) {
                driver.findElement(By.id("external"));
                driver.findElement(By.id("external-two"));
                SharedWidget w = new SharedWidget();
                w.submitWidget();
                w.submitWidget();
            }
        }
        """,
    )

    RepoIndexer(repo, db).index()
    retriever = RepoRetriever(db)

    pkg1_locs = retriever.get_class_locators("com.pkg1.SharedWidget")
    pkg2_locs = retriever.get_class_locators("com.pkg2.SharedWidget")
    assert [l.locator_value for l in pkg1_locs] == ["pkg1-btn"]
    assert [l.locator_value for l in pkg2_locs] == ["pkg2-btn"]

    # driver.findElement(...) must NOT inflate com.pkg1.SharedWidget.findElement(),
    # while typed w.submitWidget() calls DO increment submitWidget() call_count to 2.
    find_el_hits = retriever.search_methods("findElement", page_hint="com.pkg1.SharedWidget")
    assert find_el_hits[0].call_count == 0
    submit_hits = retriever.search_methods("submitWidget", page_hint="com.pkg1.SharedWidget")
    assert submit_hits[0].call_count == 2


def test_route_only_page_only_and_wide_fts_reranking_beyond_30_methods(tmp_path: Path):
    repo = tmp_path / "large_repo"
    db = tmp_path / "repo_index.sqlite"

    # Generate 45 methods matching "processOrder" so row > 35 would be truncated at LIMIT 30
    noise_methods = "\n".join(
        f'    public void processOrderVariant{i}() {{ driver.get("/noise-{i}"); }}'
        for i in range(45)
    )
    _write(
        repo / "src/com/acme/BulkOrdersPage.java",
        f"""
        package com.acme;
        import org.openqa.selenium.WebDriver;
        public class BulkOrdersPage {{
            private WebDriver driver;
        {noise_methods}
        }}
        """,
    )
    _write(
        repo / "src/com/acme/TargetCheckoutPage.java",
        """
        package com.acme;
        import org.openqa.selenium.WebDriver;

        public class TargetCheckoutPage {
            private WebDriver driver;
            public void processOrder(String orderId) {
                driver.get("/checkout/confirm");
            }
        }
        """,
    )

    RepoIndexer(repo, db).index()
    retriever = RepoRetriever(db)

    # 1) Route-only search (empty query) finds TargetCheckoutPage beyond 30+ rows
    route_hits = retriever.search_methods("", route_hint="/checkout/confirm")
    assert len(route_hits) == 1
    assert route_hits[0].class_name == "TargetCheckoutPage"

    # 2) Page-only search (empty query) finds TargetCheckoutPage beyond 30+ rows
    page_hits = retriever.search_methods("", page_hint="TargetCheckoutPage")
    assert len(page_hits) == 1
    assert page_hits[0].method_name == "processOrder"

    # 3) FTS + multi-signal reranking recovers TargetCheckoutPage.processOrder even with >45 matches
    ranked = retriever.search_methods(
        "processOrder",
        route_hint="/checkout/confirm",
        page_hint="TargetCheckoutPage",
        required_params=["orderId"],
        top_k=3,
    )
    assert ranked
    assert ranked[0].class_name == "TargetCheckoutPage"
    assert ranked[0].method_name == "processOrder"


def test_unstaged_filesystem_rename_with_syntax_error_preserves_snapshot_and_recovers(tmp_path: Path):
    repo = tmp_path / "unstaged_rename_repo"
    db = tmp_path / "repo_index.sqlite"
    repo.mkdir()

    def git(*args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    git("init")
    git("config", "user.email", "qa@example.com")
    git("config", "user.name", "QA Bot")

    old_file = _write(
        repo / "AccountPage.java",
        """
        import org.openqa.selenium.By;
        import org.openqa.selenium.WebElement;
        import org.openqa.selenium.support.FindBy;

        public class AccountPage {
            private static final By SAVE_ACCOUNT_BTN = By.id("save-account-btn");
            @FindBy(css = "[data-testid='billing-email-input']")
            private WebElement BILLING_EMAIL_INPUT;

            public void saveAccountProfile() {}
            public void updateBillingEmail(String email) {}
        }
        """,
    )
    old_sha = _sha(old_file)
    git("add", ".")
    git("commit", "-m", "initial")
    assert RepoIndexer(repo, db).index().files_added == 1

    # Unstaged filesystem rename WITHOUT git mv or git add + syntax error in replacement
    new_file = repo / "ProfileSettingsPage.java"
    old_file.rename(new_file)
    _write(
        new_file,
        """
        import org.openqa.selenium.By;
        import org.openqa.selenium.WebElement;
        import org.openqa.selenium.support.FindBy;

        public class ProfileSettingsPage {
            private static final By SAVE_ACCOUNT_BTN = By.id("save-account-btn");
            @FindBy(css = "[data-testid='billing-email-input']")
            private WebElement BILLING_EMAIL_INPUT;

            public void saveAccountProfile() {}
            public void updateBillingEmail(String email { broken syntax here
        """,
    )
    broken_sha = _sha(new_file)

    stats = RepoIndexer(repo, db).index()
    assert stats.files_renamed == 0
    assert stats.files_deleted == 0
    assert stats.files_errored == 1
    assert ("AccountPage.java", "ProfileSettingsPage.java") in stats.failed_renames

    retriever = RepoRetriever(db)
    status = retriever.get_file_status("AccountPage.java")
    assert status is not None
    assert status["last_parsed_sha"] == old_sha
    assert status["latest_attempted_sha"] == broken_sha
    assert status["parse_status"] == "error"
    assert status["pending_rename_path"] == "ProfileSettingsPage.java"

    # Prior snapshot excluded by default when errored, preserved via include_stale=True
    assert retriever.search_methods("saveAccountProfile") == []
    stale = retriever.search_methods("saveAccountProfile", include_stale=True)
    assert len(stale) == 1
    assert stale[0].is_stale is True
    assert stale[0].class_name == "AccountPage"

    # Repair unstaged replacement -> atomic migration succeeds and deletes old record
    _write(
        new_file,
        """
        import org.openqa.selenium.By;
        import org.openqa.selenium.WebElement;
        import org.openqa.selenium.support.FindBy;

        public class ProfileSettingsPage {
            private static final By SAVE_ACCOUNT_BTN = By.id("save-account-btn");
            @FindBy(css = "[data-testid='billing-email-input']")
            private WebElement BILLING_EMAIL_INPUT;

            public void saveAccountProfile() {}
            public void updateBillingEmail(String email) {}
        }
        """,
    )
    stats_fixed = RepoIndexer(repo, db).index()
    assert stats_fixed.files_renamed == 1
    assert stats_fixed.files_errored == 0
    assert retriever.get_file_status("AccountPage.java") is None
    hits = retriever.search_methods("saveAccountProfile")
    assert len(hits) == 1
    assert hits[0].class_name == "ProfileSettingsPage"


def test_ambiguous_class_resolution_and_fqcn_flow_ids_prevent_collisions(tmp_path: Path):
    repo = tmp_path / "ambiguous_pkg_repo"
    db = tmp_path / "repo_index.sqlite"

    _write(
        repo / "src/com/pkg1/SharedWidget.java",
        """
        package com.pkg1;
        import org.openqa.selenium.By;

        public class SharedWidget {
            private static final By ACTION_BTN = By.id("pkg1-action");
            public void renderWidget(String mode) {}
        }
        """,
    )
    _write(
        repo / "src/com/pkg2/SharedWidget.java",
        """
        package com.pkg2;
        import org.openqa.selenium.By;

        public class SharedWidget {
            private static final By ACTION_BTN = By.id("pkg2-action");
            public void renderWidget(String mode) {}
        }
        """,
    )

    RepoIndexer(repo, db).index()
    retriever = RepoRetriever(db)

    # Exact FQCN resolution works for both classes
    res1 = retriever.resolve_class("com.pkg1.SharedWidget")
    res2 = retriever.resolve_class("com.pkg2.SharedWidget")
    assert res1.status == "resolved" and res1.fqcn == "com.pkg1.SharedWidget"
    assert res2.status == "resolved" and res2.fqcn == "com.pkg2.SharedWidget"
    assert [l.locator_value for l in retriever.get_class_locators("com.pkg1.SharedWidget")] == ["pkg1-action"]
    assert [l.locator_value for l in retriever.get_class_locators("com.pkg2.SharedWidget")] == ["pkg2-action"]

    # Ambiguous simple name NEVER silently picks alphabetically first class
    amb = retriever.resolve_class("SharedWidget")
    assert amb.status == "ambiguous"
    assert amb.fqcn is None
    assert amb.summary is None
    assert amb.candidate_fqcns == ["com.pkg1.SharedWidget", "com.pkg2.SharedWidget"]
    assert retriever.get_class_locators("SharedWidget") == []
    assert retriever.get_related_classes("SharedWidget") is None

    # Imports or package context disambiguate cleanly
    by_import = retriever.resolve_class("SharedWidget", prefer_imports=["com.pkg2.SharedWidget"])
    assert by_import.status == "resolved" and by_import.fqcn == "com.pkg2.SharedWidget"
    by_pkg = retriever.resolve_class("SharedWidget", prefer_package="com.pkg1")
    assert by_pkg.status == "resolved" and by_pkg.fqcn == "com.pkg1.SharedWidget"

    # Missing class returns explicit not_found
    missing = retriever.resolve_class("NoSuchWidget")
    assert missing.status == "not_found"
    assert missing.candidate_fqcns == []

    # Identical method names + signatures produce distinct FQCN-based flow IDs
    hits = retriever.search_methods("renderWidget", top_k=10)
    assert {h.flow_id for h in hits} == {
        "com.pkg1.SharedWidget.renderWidget(String)",
        "com.pkg2.SharedWidget.renderWidget(String)",
    }

    # Direct verification: _insert_parsed_content never falls back to another class when class_fqcn is missing
    isolated_db = tmp_path / "ownership_guard.sqlite"
    RepoIndexer(repo, isolated_db).index()
    with sqlite3.connect(isolated_db) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            """
            INSERT INTO files(
                rel_path, last_parsed_sha, latest_attempted_sha, size_bytes, mtime_ns,
                package_name, layout_role, parse_status, updated_at
            ) VALUES ('Synthetic.java', 'abc', 'abc', 10, 1, 'com.acme', 'page_object', 'ok', '2026-01-01T00:00:00Z')
            """
        )
        synthetic_fid = int(cur.lastrowid)
        RepoIndexer._insert_parsed_content(
            conn,
            synthetic_fid,
            ParsedFileResult(
                rel_path="Synthetic.java",
                sha256="abc",
                parse_status="ok",
                package_name="com.acme",
                layout_role="page_object",
                classes=[ParsedClass(class_name="PrimaryClass", fqcn="com.acme.PrimaryClass")],
                methods=[
                    ParsedMethod(
                        class_name="PrimaryClass",
                        class_fqcn="com.acme.GhostOtherClass",
                        flow_id="com.acme.GhostOtherClass.orphanMethod()",
                        method_name="orphanMethod",
                        signature="orphanMethod()",
                        return_type="void",
                    )
                ],
                locators=[
                    ParsedLocator(
                        class_name="PrimaryClass",
                        class_fqcn="com.acme.GhostOtherClass",
                        field_name="orphanBtn",
                        strategy="id",
                        locator_value="orphan-btn",
                        source_kind="@FindBy",
                        line_number=5,
                    )
                ],
            ),
        )
        conn.commit()
        attached_methods = conn.execute(
            "SELECT * FROM methods WHERE file_id = ?", (synthetic_fid,)
        ).fetchall()
        attached_locators = conn.execute(
            "SELECT * FROM locators WHERE file_id = ?", (synthetic_fid,)
        ).fetchall()
        assert attached_methods == []
        assert attached_locators == []


def test_route_and_page_retrieval_beyond_500_candidates(tmp_path: Path):
    repo = tmp_path / "over_500_repo"
    db = tmp_path / "repo_index.sqlite"

    # Write 530 eligible methods across alphabetically earlier files so TargetOrdersBatchPage > row 500
    noise_methods = "\n".join(
        f"""
            public void handleBatchStep{i}(String batchId) {{
                driver.get("/orders/batch");
            }}
        """
        for i in range(530)
    )
    _write(
        repo / "src/com/acme/A_OrdersBatchPage.java",
        f"""
        package com.acme;
        import org.openqa.selenium.WebDriver;

        public class A_OrdersBatchPage {{
            private WebDriver driver;
        {noise_methods}
        }}
        """,
    )
    _write(
        repo / "src/com/acme/Z_TargetOrdersBatchPage.java",
        """
        package com.acme;
        import org.openqa.selenium.WebDriver;

        public class Z_TargetOrdersBatchPage {
            private WebDriver driver;
            public void finalizeBatchOrder(String orderId) {
                driver.get("/orders/batch");
            }
        }
        """,
    )

    RepoIndexer(repo, db).index()
    retriever = RepoRetriever(db)

    # 1) Route-only retrieval recovers ALL 531 eligible candidates including target beyond row 500
    route_hits = retriever.search_methods("", route_hint="/orders/batch", top_k=600)
    assert len(route_hits) == 531
    assert any(h.flow_id == "com.acme.Z_TargetOrdersBatchPage.finalizeBatchOrder(String)" for h in route_hits)

    # 2) Page-only retrieval recovers ALL 531 eligible candidates including target beyond row 500
    page_hits = retriever.search_methods("", page_hint="OrdersBatch", top_k=600)
    assert len(page_hits) == 531
    assert any(h.flow_id == "com.acme.Z_TargetOrdersBatchPage.finalizeBatchOrder(String)" for h in page_hits)

    # 3) Combined multi-signal retrieval ranks target beyond 500 at #1
    combined = retriever.search_methods(
        "finalizeBatchOrder",
        route_hint="/orders/batch",
        page_hint="OrdersBatch",
        required_params=["orderId"],
        top_k=5,
    )
    assert combined
    assert combined[0].flow_id == "com.acme.Z_TargetOrdersBatchPage.finalizeBatchOrder(String)"


def test_unrelated_file_with_shared_generic_method_is_not_classified_as_rename(tmp_path: Path):
    repo = tmp_path / "generic_non_rename_repo"
    db = tmp_path / "repo_index.sqlite"

    old_file = _write(
        repo / "src/com/acme/pages/LegacyNotesPage.java",
        """
        package com.acme.pages;
        import org.openqa.selenium.By;

        public class LegacyNotesPage {
            private static final By LEGACY_NOTES_BOX = By.id("legacy-notes-box");
            public void save() {}
        }
        """,
    )
    assert RepoIndexer(repo, db).index().files_added == 1

    # Delete old class and create an unrelated class in the SAME dir & package sharing generic save()
    old_file.unlink()
    _write(
        repo / "src/com/acme/pages/BrandNewReportPage.java",
        """
        package com.acme.pages;
        import org.openqa.selenium.By;

        public class BrandNewReportPage {
            private static final By EXPORT_PDF_BTN = By.id("export-pdf-report");
            public void save() {}
            public void exportPdfReport() {}
        }
        """,
    )

    stats = RepoIndexer(repo, db).index()
    assert stats.files_renamed == 0
    assert stats.failed_renames == []
    assert stats.files_deleted == 1
    assert stats.files_added == 1

    retriever = RepoRetriever(db)
    assert retriever.get_file_status("src/com/acme/pages/LegacyNotesPage.java") is None
    assert retriever.resolve_class("com.acme.pages.LegacyNotesPage").status == "not_found"
    assert retriever.search_locators("legacy notes box") == []
    new_locs = retriever.get_class_locators("com.acme.pages.BrandNewReportPage")
    assert [l.locator_value for l in new_locs] == ["export-pdf-report"]


def test_ambiguous_unstaged_rename_candidates_are_reported_not_guessed(tmp_path: Path):
    repo = tmp_path / "ambiguous_rename_repo"
    db = tmp_path / "repo_index.sqlite"

    old_file = _write(
        repo / "src/com/acme/CheckoutFlowPage.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class CheckoutFlowPage {
            private static final By SUBMIT_PAY_BTN = By.id("submit-payment-btn");
            private static final By APPLY_COUPON_INPUT = By.id("apply-coupon-input");
            public void submitCheckoutPayment() {}
            public void applyCheckoutCoupon(String code) {}
        }
        """,
    )
    assert RepoIndexer(repo, db).index().files_added == 1

    # Remove original and create two plausible replacements sharing those distinctive symbols
    old_file.unlink()
    _write(
        repo / "src/com/acme/CheckoutFlowV2Page.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class CheckoutFlowV2Page {
            private static final By SUBMIT_PAY_BTN = By.id("submit-payment-btn");
            private static final By APPLY_COUPON_INPUT = By.id("apply-coupon-input");
            public void submitCheckoutPayment() {}
            public void applyCheckoutCoupon(String code) {}
        }
        """,
    )
    _write(
        repo / "src/com/acme/CheckoutFlowV3Page.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class CheckoutFlowV3Page {
            private static final By SUBMIT_PAY_BTN = By.id("submit-payment-btn");
            private static final By APPLY_COUPON_INPUT = By.id("apply-coupon-input");
            public void submitCheckoutPayment() {}
            public void applyCheckoutCoupon(String code) {}
        }
        """,
    )

    stats = RepoIndexer(repo, db).index()
    assert stats.files_renamed == 0
    assert stats.failed_renames == []
    assert stats.ambiguous_renames >= 1
    assert any(
        "src/com/acme/CheckoutFlowV2Page.java" in diag.get("added_candidates", [])
        and "src/com/acme/CheckoutFlowV3Page.java" in diag.get("added_candidates", [])
        for diag in stats.ambiguous_rename_candidates
    )


def test_multi_module_duplicate_fqcn_resolution_and_flow_identity(tmp_path: Path):
    repo = tmp_path / "multi_module_repo"
    db = tmp_path / "repo_index.sqlite"

    for mod_name, tag in (("module-a", "modA"), ("module-b", "modB")):
        _write(
            repo / f"{mod_name}/src/main/java/com/acme/BasePage.java",
            f"""
            package com.acme;
            import org.openqa.selenium.By;

            public class BasePage {{
                private static final By NAV_BAR = By.id("{tag}-navbar");
            }}
            """,
        )
        _write(
            repo / f"{mod_name}/src/main/java/com/acme/CheckoutPage.java",
            f"""
            package com.acme;
            import org.openqa.selenium.By;

            public class CheckoutPage extends BasePage {{
                private static final By PAY_BTN = By.id("{tag}-pay-btn");
                public void submitOrder(String orderId) {{}}
                public void submitOrder(String orderId, boolean express) {{}}
            }}
            """,
        )

    # Also add a duplicate FQCN inside module-a's test source root
    _write(
        repo / "module-a/src/test/java/com/acme/CheckoutPage.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class CheckoutPage {
            private static final By TEST_BTN = By.id("modA-test-pay");
            public void submitOrder(String orderId) {}
        }
        """,
    )

    stats = RepoIndexer(repo, db).index()
    assert stats.files_added == 5
    assert stats.files_errored == 0

    retriever = RepoRetriever(db)

    # 1) Exact FQCN, explicit import, wildcard import, and package context MUST all report
    #    explicit ambiguity when multiple physical declarations exist without module context.
    for res in (
        retriever.resolve_class("com.acme.CheckoutPage"),
        retriever.resolve_class("CheckoutPage", prefer_imports=["com.acme.CheckoutPage"]),
        retriever.resolve_class("CheckoutPage", prefer_imports=["com.acme.*"]),
        retriever.resolve_class("CheckoutPage", prefer_package="com.acme"),
    ):
        assert res.status == "ambiguous"
        assert res.fqcn is None
        assert len(res.candidates) == 3
        assert {(c.module_root, c.source_root, c.rel_path) for c in res.candidates} == {
            ("module-a", "module-a/src/main/java", "module-a/src/main/java/com/acme/CheckoutPage.java"),
            ("module-a", "module-a/src/test/java", "module-a/src/test/java/com/acme/CheckoutPage.java"),
            ("module-b", "module-b/src/main/java", "module-b/src/main/java/com/acme/CheckoutPage.java"),
        }

    assert retriever.get_class_locators("com.acme.CheckoutPage") == []
    assert retriever.get_related_classes("com.acme.CheckoutPage") is None
    assert retriever.lookup_class_locators("com.acme.CheckoutPage").status == "ambiguous"

    # 2) Narrowing by module_root (or source_root when main+test share a module) resolves cleanly
    #    and inherits ONLY within the matching module without crossing between duplicates.
    mod_a_main_amb = retriever.resolve_class("com.acme.CheckoutPage", module_root="module-a")
    assert mod_a_main_amb.status == "ambiguous"  # module-a has both src/main/java and src/test/java!

    mod_a_resolved = retriever.resolve_class("com.acme.CheckoutPage", source_root="module-a/src/main/java")
    assert mod_a_resolved.status == "resolved"
    assert mod_a_resolved.module_root == "module-a"
    assert mod_a_resolved.source_root == "module-a/src/main/java"

    mod_b_resolved = retriever.resolve_class("com.acme.CheckoutPage", module_root="module-b")
    assert mod_b_resolved.status == "resolved"
    assert mod_b_resolved.module_root == "module-b"

    locs_a = retriever.get_class_locators("com.acme.CheckoutPage", source_root="module-a/src/main/java")
    locs_b = retriever.get_class_locators("com.acme.CheckoutPage", module_root="module-b")
    assert [l.locator_value for l in locs_a] == ["modA-pay-btn", "modA-navbar"]
    assert [l.locator_value for l in locs_b] == ["modB-pay-btn", "modB-navbar"]

    # 3) Flow IDs are deterministic across modules, source roots, and overloads, and stay stable on re-index
    hits = retriever.search_methods("submitOrder", top_k=20)
    flow_ids = {h.flow_id for h in hits}
    assert flow_ids == {
        "module-a::com.acme.CheckoutPage.submitOrder(String)",
        "module-a::com.acme.CheckoutPage.submitOrder(String,boolean)",
        "module-a/src/test/java::com.acme.CheckoutPage.submitOrder(String)",
        "module-b::com.acme.CheckoutPage.submitOrder(String)",
        "module-b::com.acme.CheckoutPage.submitOrder(String,boolean)",
    }

    # Modifying module-b preserves module-a flow identities identically across re-indexing
    _write(
        repo / "module-b/src/main/java/com/acme/CheckoutPage.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class CheckoutPage extends BasePage {
            private static final By PAY_BTN = By.id("modB-pay-btn");
            public void submitOrder(String orderId) {}
            public void submitOrder(String orderId, boolean express) {}
            public void cancelOrder() {}
        }
        """,
    )
    assert RepoIndexer(repo, db).index().files_updated == 1
    mod_a_graph = retriever.get_related_classes("com.acme.CheckoutPage", source_root="module-a/src/main/java")
    assert mod_a_graph is not None
    assert mod_a_graph.methods == [
        "module-a::com.acme.CheckoutPage.submitOrder(String)",
        "module-a::com.acme.CheckoutPage.submitOrder(String,boolean)",
    ]


def test_conjunctive_module_and_source_root_filtering(tmp_path: Path):
    repo = tmp_path / "conjunctive_filter_repo"
    db = tmp_path / "repo_index.sqlite"

    _write(
        repo / "module-a/src/main/java/com/acme/OrderPage.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class OrderPage {
            private static final By ORDER_BTN = By.id("modA-main-order");
        }
        """,
    )
    _write(
        repo / "module-a/src/test/java/com/acme/OrderPage.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class OrderPage {
            private static final By ORDER_BTN = By.id("modA-test-order");
        }
        """,
    )
    _write(
        repo / "module-b/src/main/java/com/acme/OrderPage.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class OrderPage {
            private static final By ORDER_BTN = By.id("modB-main-order");
        }
        """,
    )

    RepoIndexer(repo, db).index()
    retriever = RepoRetriever(db)

    # Matching module_root + source_root resolves deterministically
    res_a_main = retriever.resolve_class(
        "com.acme.OrderPage",
        module_root="module-a",
        source_root="module-a/src/main/java",
    )
    assert res_a_main.status == "resolved"
    assert res_a_main.rel_path == "module-a/src/main/java/com/acme/OrderPage.java"

    res_a_test = retriever.resolve_class(
        "com.acme.OrderPage",
        module_root="module-a",
        source_root="module-a/src/test/java",
    )
    assert res_a_test.status == "resolved"
    assert res_a_test.rel_path == "module-a/src/test/java/com/acme/OrderPage.java"

    # Conflicting module_root + source_root MUST return not_found (never ignore module_root)
    mismatch = retriever.resolve_class(
        "com.acme.OrderPage",
        module_root="module-b",
        source_root="module-a/src/main/java",
    )
    assert mismatch.status == "not_found"
    assert mismatch.fqcn is None
    assert mismatch.candidates == []
    assert (
        retriever.lookup_class_locators(
            "com.acme.OrderPage",
            module_root="module-b",
            source_root="module-a/src/main/java",
        ).status
        == "not_found"
    )
    assert (
        retriever.get_class_locators(
            "com.acme.OrderPage",
            module_root="module-b",
            source_root="module-a/src/main/java",
        )
        == []
    )


def test_root_level_package_layout_detection_and_unprefixed_flow_id(tmp_path: Path):
    # Verify layout derivation invariants across all supported repository layouts
    assert derive_module_and_source_root("com/acme/LoginPage.java", "com.acme") == ("", "", "")
    assert derive_module_and_source_root("com/acme/LoginPage.java", "") == ("", "", "")
    assert derive_module_and_source_root("FlatPage.java", "") == ("", "", "")
    assert derive_module_and_source_root("src/com/acme/LoginPage.java", "com.acme") == ("", "src", "")
    assert derive_module_and_source_root("src/main/java/com/acme/LoginPage.java", "com.acme") == (
        "",
        "src/main/java",
        "",
    )
    assert derive_module_and_source_root("src/test/java/com/acme/LoginTest.java", "com.acme") == (
        "",
        "src/test/java",
        "src/test/java",
    )
    assert derive_module_and_source_root("module-a/src/main/java/com/acme/LoginPage.java", "com.acme") == (
        "module-a",
        "module-a/src/main/java",
        "module-a",
    )

    repo = tmp_path / "root_pkg_repo"
    db = tmp_path / "repo_index.sqlite"
    _write(
        repo / "com/acme/LoginPage.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class LoginPage {
            private static final By SIGNIN_BTN = By.id("signin-submit");
            public void login(String user, String pass) {}
        }
        """,
    )

    stats = RepoIndexer(repo, db).index()
    assert stats.files_added == 1
    assert stats.files_errored == 0

    retriever = RepoRetriever(db)
    file_status = retriever.get_file_status("com/acme/LoginPage.java")
    assert file_status is not None
    assert file_status["module_root"] == ""
    assert file_status["source_root"] == ""

    resolved = retriever.resolve_class("com.acme.LoginPage")
    assert resolved.status == "resolved"
    assert resolved.module_root == ""
    assert resolved.source_root == ""

    hits = retriever.search_methods("login")
    assert len(hits) == 1
    assert hits[0].flow_id == "com.acme.LoginPage.login(String,String)"
    assert hits[0].module_root == ""
    assert hits[0].source_root == ""


def test_stale_errored_snapshots_do_not_influence_rename_idf(tmp_path: Path):
    repo = tmp_path / "stale_idf_repo"
    db = tmp_path / "repo_index.sqlite"

    # Original file contains TWO disjoint symbol groups across all 4 categories:
    # - Group Alpha (rare in clean files, but duplicated across 6 stale/errored files!)
    # - Group Beta (present in 3 clean files, 0 stale files)
    old_target = _write(
        repo / "src/com/acme/TargetLedgerPage.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class TargetLedgerPage {
            public static final String LEDGER_CONST_KEY = "ledger-const-token";
            public static final String AUDIT_CONST_KEY = "audit-const-token";
            private static final By LEDGER_ROW_BTN = By.id("ledger-row-unique");
            private static final By AUDIT_ROW_BTN = By.id("audit-row-common");

            public void reconcileLedgerEntry() {}
            public void publishAuditTrail() {}
        }
        """,
    )

    # 2 additional clean files contain Group Beta (so clean DF(Beta) = 3, clean DF(Alpha) = 1)
    for idx in range(2):
        _write(
            repo / f"src/com/acme/CleanBeta{idx}.java",
            f"""
            package com.acme;
            import org.openqa.selenium.By;

            public class CleanBeta{idx} {{
                public static final String AUDIT_CONST_KEY = "audit-const-token";
                private static final By AUDIT_ROW_BTN = By.id("audit-row-common");
                public void publishAuditTrail() {{}}
            }}
            """,
        )

    # 6 additional files initially contain Group Alpha, then 5 become parse_status='error'
    # and 1 has latest_attempted_sha != last_parsed_sha (all stale snapshots holding Alpha!)
    stale_error_files: list[Path] = []
    for idx in range(5):
        stale_error_files.append(
            _write(
                repo / f"src/com/acme/StaleAlphaErr{idx}.java",
                f"""
                package com.acme;
                import org.openqa.selenium.By;

                public class StaleAlphaErr{idx} {{
                    public static final String LEDGER_CONST_KEY = "ledger-const-token";
                    private static final By LEDGER_ROW_BTN = By.id("ledger-row-unique");
                    public void reconcileLedgerEntry() {{}}
                }}
                """,
            )
        )
    stale_sha_file = _write(
        repo / "src/com/acme/StaleAlphaMismatch.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class StaleAlphaMismatch {
            public static final String LEDGER_CONST_KEY = "ledger-const-token";
            private static final By LEDGER_ROW_BTN = By.id("ledger-row-unique");
            public void reconcileLedgerEntry() {}
        }
        """,
    )
    assert RepoIndexer(repo, db).index().files_added == 9

    # Break all 5 StaleAlphaErr* files -> preserved stale snapshots stay in DB with parse_status='error'
    for err_f in stale_error_files:
        _write(err_f, "package com.acme; public class Broken { void x( ")
    assert RepoIndexer(repo, db).index().files_errored == 5

    # Simulate an interrupted/mismatched attempt where latest_attempted_sha != last_parsed_sha
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            UPDATE files
            SET latest_attempted_sha = 'stale-attempt-sha-mismatch'
            WHERE rel_path = ?
            """,
            ("src/com/acme/StaleAlphaMismatch.java",),
        )
        conn.commit()
    assert stale_sha_file.exists()

    # Now delete TargetLedgerPage.java and introduce TWO distinct candidates:
    # - CandidateRareAlpha matches Group Alpha (df_clean = 1, df_with_stale = 7)
    # - CandidateCommonBeta matches Group Beta (df_clean = 3, df_with_stale = 3)
    # Only if stale snapshots are excluded from n_docs and all 4 DF queries does Alpha remain
    # strictly rarer than Beta, making CandidateRareAlpha win cleanly over CandidateCommonBeta.
    old_target.unlink()
    _write(
        repo / "src/com/acme/CandidateRareAlpha.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class CandidateRareAlpha {
            public static final String LEDGER_CONST_KEY = "ledger-const-token";
            private static final By LEDGER_ROW_BTN = By.id("ledger-row-unique");
            public void reconcileLedgerEntry() {}
        }
        """,
    )
    _write(
        repo / "src/com/acme/CandidateCommonBeta.java",
        """
        package com.acme;
        import org.openqa.selenium.By;

        public class CandidateCommonBeta {
            public static final String AUDIT_CONST_KEY = "audit-const-token";
            private static final By AUDIT_ROW_BTN = By.id("audit-row-common");
            public void publishAuditTrail() {}
        }
        """,
    )

    stats = RepoIndexer(repo, db).index()
    assert stats.files_renamed == 1
    assert stats.renamed_pairs == [("src/com/acme/TargetLedgerPage.java", "src/com/acme/CandidateRareAlpha.java")]
