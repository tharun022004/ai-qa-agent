from __future__ import annotations

import hashlib
import sqlite3
import subprocess
from pathlib import Path

import main as cli_main
from src.indexing import RepoIndexer, RepoRetriever, sanitize_fts5_query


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
    assert top.flow_id == "LoginPage.login(String,String)"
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
