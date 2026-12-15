import ast
import importlib.util
from datetime import datetime, timezone

import pytest
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    StaleElementReferenceException,
    TimeoutException,
)
from selenium.webdriver.support.ui import WebDriverWait as SeleniumWebDriverWait

from src.compiler.compiler import Compiler
from src.compiler.ir_builder import IRBuildError, IRBuilder
from src.compiler.validator import (
    BLOCKED_EGRESS_CIDRS,
    BLOCKED_METADATA_HOSTS,
    ContainerIsolationError,
    ContainerReplayRunner,
    ValidationError,
    Validator,
    build_egress_rules,
)
from src.models.action_log import (
    AssertionRecord,
    LocatorMetadata,
    VerifiedActionStep,
    WorkflowExecutionLog,
)
from src.models.ir import IRAssertion, IRLocator, IRStep, TestWorkflowIR


def verified_log(status="COMPLETE", locator_value="//*[@id='pending']"):
    locator = LocatorMetadata(
        type="xpath",
        value=locator_value,
        stability_score="HIGH",
        rule_tier=3,
    )
    step = VerifiedActionStep(
        step_id=1,
        snapshot_id="page_001",
        page_url="http://127.0.0.1:8000/orders",
        action="click",
        locator=locator,
        execution_status="success",
        verification_status="passed",
        timestamp=datetime.now(timezone.utc),
        value_ref=None,
    )
    assertion = AssertionRecord(
        step_id=1,
        cmd="assert_text",
        operator="contains",
        expected="Pending",
        actual="Pending order #1001",
        passed=True,
        locator=locator,
        page_url=step.page_url,
    )
    return WorkflowExecutionLog(
        execution_id="exec_compiler",
        workflow_id="workflow_compiler",
        test_name="pending orders",
        status=status,
        start_url="http://127.0.0.1:8000/orders",
        steps=[step],
        assertions=[assertion],
    )


def test_ir_builder_rejects_incomplete_or_unverified_logs():
    with pytest.raises(IRBuildError, match="COMPLETE"):
        IRBuilder().build(verified_log(status="RUNNING"))

    failed_log = verified_log()
    failed_log.steps[0].verification_status = "failed"
    with pytest.raises(IRBuildError, match="unresolved"):
        IRBuilder().build(failed_log)

    no_assertions = verified_log()
    no_assertions.assertions = []
    with pytest.raises(IRBuildError, match="assertions"):
        IRBuilder().build(no_assertions)


def test_log_round_trip_preserves_start_url_and_compiled_output(tmp_path):
    log = verified_log()
    log.start_url = "http://127.0.0.1:8765"
    log.steps[0].page_url = "http://127.0.0.1:8765/"
    serialized_log = WorkflowExecutionLog.model_validate_json(log.model_dump_json())

    direct_ir = IRBuilder().build(log)
    round_trip_ir = IRBuilder().build(serialized_log)

    assert direct_ir.start_url == "http://127.0.0.1:8765"
    assert round_trip_ir.start_url == direct_ir.start_url
    assert round_trip_ir.model_dump_json() == direct_ir.model_dump_json()
    direct_dir = tmp_path / "direct"
    round_trip_dir = tmp_path / "round_trip"
    Compiler().render(direct_ir, direct_dir)
    Compiler().render(round_trip_ir, round_trip_dir)
    direct_files = {
        path.relative_to(direct_dir): path.read_bytes()
        for path in direct_dir.rglob("*")
        if path.is_file()
    }
    round_trip_files = {
        path.relative_to(round_trip_dir): path.read_bytes()
        for path in round_trip_dir.rglob("*")
        if path.is_file()
    }
    assert direct_files == round_trip_files


def test_xpath_quotes_are_escaped_in_generated_python(tmp_path):
    xpath = "//*[@data-testid=concat('row', \"'\", 'pending')]"
    ir = IRBuilder().build(verified_log(locator_value=xpath))
    generated = Compiler().render(ir, tmp_path)

    page_file = next(path for path in generated if path.name.endswith("_page.py"))
    source = page_file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(page_file))
    assert xpath in {
        node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
    }


def test_generated_assertions_handle_visible_url_and_text_defaults(tmp_path):
    log = verified_log()
    locator = log.assertions[0].locator
    page_url = log.start_url
    log.assertions = [
        AssertionRecord(
            step_id=1,
            cmd="assert_visible",
            operator="equals",
            expected=True,
            actual=True,
            passed=True,
            locator=locator,
            page_url=page_url,
        ),
        AssertionRecord(
            step_id=1,
            cmd="assert_url",
            operator="equals",
            expected=page_url,
            actual=page_url,
            passed=True,
            page_url=page_url,
        ),
        AssertionRecord(
            step_id=1,
            cmd="assert_text",
            operator="equals",
            expected="Pending order #1001",
            actual="Pending order #1001",
            passed=True,
            locator=locator,
            page_url=page_url,
        ),
    ]

    ir = IRBuilder().build(log)
    output = tmp_path / "assertions"
    Compiler().render(ir, output)
    report = Validator().validate(ir, output)
    generated_test = next((output / "tests").glob("test_*.py")).read_text(
        encoding="utf-8"
    )

    assert report.collected is True
    assert "assert bool(actual) == bool(1)" in generated_test
    assert f"assert str(actual) == {page_url!r}" in generated_test
    assert "assert str(actual) == 'Pending order #1001'" in generated_test


def test_page_owned_locators_dispatch_directly_to_their_page_objects(tmp_path):
    log = verified_log()
    source_url = "http://127.0.0.1:8000/"
    destination_url = "http://127.0.0.1:8000/inventory.html"
    log.start_url = source_url
    log.steps[0].page_url = source_url
    log.steps[0].locator = LocatorMetadata(
        type="xpath",
        value="//*[@id='login-button']",
        stability_score="HIGH",
        rule_tier=3,
    )
    log.assertions[0].page_url = destination_url
    log.assertions[0].locator = LocatorMetadata(
        type="xpath",
        value="//*[@id='inventory-title']",
        stability_score="HIGH",
        rule_tier=3,
    )

    ir = IRBuilder().build(log)
    output = tmp_path / "page_owned"
    Compiler().render(ir, output)
    generated_test = next((output / "tests").glob("test_*.py")).read_text(
        encoding="utf-8"
    )

    assert ir.components == []
    assert "target = pages['HomePage']" in generated_test
    assert "assertion_target = pages['InventoryHtmlPage']" in generated_test
    assert "components.get(" not in generated_test


def test_cross_page_shared_locator_dispatches_to_shared_component(tmp_path):
    log = verified_log()
    source_url = "http://127.0.0.1:8000/"
    destination_url = "http://127.0.0.1:8000/inventory.html"
    log.start_url = source_url
    log.steps[0].page_url = source_url
    log.assertions[0].page_url = destination_url

    ir = IRBuilder().build(log)
    output = tmp_path / "shared_component"
    Compiler().render(ir, output)
    generated_test = next((output / "tests").glob("test_*.py")).read_text(
        encoding="utf-8"
    )

    assert ir.components == ["SharedUiComponent"]
    assert "target = components['SharedUiComponent']" in generated_test
    assert "assertion_target = components['SharedUiComponent']" in generated_test


def test_ast_import_allowlist_rejects_unsafe_import(tmp_path):
    unsafe = tmp_path / "unsafe.py"
    unsafe.write_text("import subprocess\n", encoding="utf-8")

    validator = Validator()
    with pytest.raises(ValidationError, match="Unapproved import"):
        validator.validate_imports([unsafe])


def test_compiler_renders_deterministically_without_llm(tmp_path):
    ir = IRBuilder().build(verified_log())
    paths = Compiler().render(ir, tmp_path / "generated")
    assert paths
    assert (tmp_path / "generated" / "workflow_ir.json").is_file()
    assert not any("llm" in path.name.lower() for path in paths)


def test_generated_conftest_uses_desktop_chrome_viewport(tmp_path):
    ir = IRBuilder().build(verified_log())
    Compiler().render(ir, tmp_path / "desktop")
    conftest = (tmp_path / "desktop" / "conftest.py").read_text(encoding="utf-8")

    assert 'options.add_argument("--window-size=1440,900")' in conftest
    assert "browser.set_window_size(1440, 900)" in conftest
    assert 'options.add_argument("--window-position=40,40")' in conftest
    assert 'os.getenv("AI_QA_DEMO_HOLD_SECONDS", "0")' in conftest
    assert "browser.set_window_rect(x=40, y=40, width=1440, height=900)" in conftest
    assert "browser.switch_to.window(browser.current_window_handle)" in conftest
    assert 'os.getenv("AI_QA_HEADLESS", "1")' in conftest
    assert "browser.execute_async_script(" in conftest
    assert "if not headless:" in conftest


def test_intermediate_page_assertion_is_emitted_before_navigation_step(tmp_path):
    ir = TestWorkflowIR(
        test_name="multi page assertions",
        start_url="https://staging.example.com/",
        pages=["HomePage", "InventoryPage"],
        locators=[
            IRLocator(
                locator_ref="home_heading",
                page="HomePage",
                type="id",
                value="home-heading",
            ),
            IRLocator(
                locator_ref="login_button",
                page="HomePage",
                type="id",
                value="login-button",
            ),
            IRLocator(
                locator_ref="inventory_next",
                page="InventoryPage",
                type="id",
                value="next-button",
            ),
            IRLocator(
                locator_ref="inventory_heading",
                page="InventoryPage",
                type="id",
                value="inventory-heading",
            ),
        ],
        steps=[
            IRStep(
                step_id=1,
                page="HomePage",
                action="click",
                locator_ref="login_button",
            ),
            IRStep(
                step_id=2,
                page="InventoryPage",
                action="click",
                locator_ref="inventory_next",
            ),
        ],
        assertions=[
            IRAssertion(
                step_id=1,
                page="HomePage",
                cmd="assert_visible",
                locator_ref="home_heading",
                operator="equals",
                expected=True,
            ),
            IRAssertion(
                step_id=2,
                page="InventoryPage",
                cmd="assert_text",
                locator_ref="inventory_heading",
                operator="contains",
                expected="Inventory",
            ),
        ],
    )
    output = tmp_path / "intermediate_assertion"
    Compiler().render(ir, output)
    generated_test = next((output / "tests").glob("test_*.py")).read_text(
        encoding="utf-8"
    )
    Validator().validate(ir, output)

    home_assertion = generated_test.index("assertion_target = pages['HomePage']")
    home_navigation = generated_test.index("target.click('login_button')")
    inventory_navigation = generated_test.index("target.click('inventory_next')")
    final_assertion = generated_test.index(
        "assertion_target = pages['InventoryPage']"
    )

    assert home_assertion < home_navigation
    assert inventory_navigation < final_assertion


@pytest.fixture(scope="module")
def generated_click_targets(tmp_path_factory):
    ir = TestWorkflowIR(
        test_name="transient overlay click",
        start_url="https://staging.example.com/",
        pages=["HomePage"],
        components=["SharedUiComponent"],
        locators=[
            IRLocator(
                locator_ref="page_button",
                page="HomePage",
                type="id",
                value="page-button",
            ),
            IRLocator(
                locator_ref="component_button",
                page="HomePage",
                component="SharedUiComponent",
                type="id",
                value="component-button",
            ),
        ],
        steps=[
            IRStep(
                step_id=1,
                page="HomePage",
                action="click",
                locator_ref="page_button",
            )
        ],
        assertions=[
            IRAssertion(
                step_id=1,
                page="HomePage",
                component="SharedUiComponent",
                cmd="assert_visible",
                locator_ref="component_button",
                operator="equals",
                expected=True,
            )
        ],
    )
    output = tmp_path_factory.mktemp("generated_click_targets")
    Compiler().render(ir, output)
    report = Validator().validate(ir, output)

    targets = {"report": report}
    for kind, path, class_name in (
        ("page", output / "pages" / "home_page.py", "HomePage"),
        (
            "component",
            output / "components" / "shared_ui_component.py",
            "SharedUiComponent",
        ),
    ):
        spec = importlib.util.spec_from_file_location(
            f"generated_{kind}_click_target",
            path,
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        targets[kind] = (getattr(module, class_name), module)
    return targets


def test_compiled_page_objects_and_components_pass_all_validator_stages(
    generated_click_targets,
):
    report = generated_click_targets["report"]
    assert report.ir_valid is True
    assert report.syntax_valid is True
    assert report.imports_valid is True
    assert report.collected is True


class ClickTestElement:
    def __init__(
        self,
        exception_type=None,
        failures=0,
        permanently_failing=False,
    ):
        self.exception_type = exception_type
        self.failures = failures
        self.permanently_failing = permanently_failing
        self.click_attempts = 0
        self.successful_clicks = 0

    def is_displayed(self):
        return True

    def is_enabled(self):
        return True

    def click(self):
        self.click_attempts += 1
        if self.permanently_failing or self.failures:
            if not self.permanently_failing:
                self.failures -= 1
            raise self.exception_type("temporary overlay")
        self.successful_clicks += 1


class ClickTestDriver:
    def __init__(self, element):
        self.element = element
        self.scroll_scripts = []

    def find_element(self, by, value):
        return self.element

    def execute_script(self, script, element):
        assert element is self.element
        self.scroll_scripts.append(script)


@pytest.mark.parametrize(
    ("target_kind", "locator_ref"),
    [("page", "page_button"), ("component", "component_button")],
)
@pytest.mark.parametrize(
    "transient_exception",
    [ElementClickInterceptedException, StaleElementReferenceException],
)
def test_generated_click_retries_transient_browser_errors(
    generated_click_targets,
    monkeypatch,
    target_kind,
    locator_ref,
    transient_exception,
):
    target_class, module = generated_click_targets[target_kind]
    monkeypatch.setattr(
        module,
        "WebDriverWait",
        lambda driver, timeout: SeleniumWebDriverWait(
            driver,
            timeout,
            poll_frequency=0.001,
        ),
    )
    element = ClickTestElement(transient_exception, failures=1)
    driver = ClickTestDriver(element)
    target = target_class(driver)
    target.timeout = 0.05

    target.click(locator_ref)

    assert element.click_attempts == 2
    assert element.successful_clicks == 1
    assert driver.scroll_scripts == [
        "arguments[0].scrollIntoView({block: 'center', inline: 'center'});",
        "arguments[0].scrollIntoView({block: 'center', inline: 'center'});",
    ]


@pytest.mark.parametrize(
    ("target_kind", "locator_ref"),
    [("page", "page_button"), ("component", "component_button")],
)
def test_generated_click_reraises_persistent_interception(
    generated_click_targets,
    monkeypatch,
    target_kind,
    locator_ref,
):
    target_class, module = generated_click_targets[target_kind]
    monkeypatch.setattr(
        module,
        "WebDriverWait",
        lambda driver, timeout: SeleniumWebDriverWait(
            driver,
            timeout,
            poll_frequency=0.001,
        ),
    )
    element = ClickTestElement(
        ElementClickInterceptedException,
        permanently_failing=True,
    )
    target = target_class(ClickTestDriver(element))
    target.timeout = 0.02

    with pytest.raises(ElementClickInterceptedException):
        target.click(locator_ref)

    assert element.click_attempts > 1
    assert element.successful_clicks == 0


@pytest.mark.parametrize(
    ("target_kind", "locator_ref"),
    [("page", "page_button"), ("component", "component_button")],
)
def test_generated_click_timeout_preserves_stale_element_cause(
    generated_click_targets,
    monkeypatch,
    target_kind,
    locator_ref,
):
    target_class, module = generated_click_targets[target_kind]
    monkeypatch.setattr(
        module,
        "WebDriverWait",
        lambda driver, timeout: SeleniumWebDriverWait(
            driver,
            timeout,
            poll_frequency=0.001,
        ),
    )
    element = ClickTestElement(
        StaleElementReferenceException,
        permanently_failing=True,
    )
    target = target_class(ClickTestDriver(element))
    target.timeout = 0.02

    with pytest.raises(TimeoutException) as exc_info:
        target.click(locator_ref)

    assert isinstance(exc_info.value.__cause__, StaleElementReferenceException)
    assert element.click_attempts > 1


def test_stage_one_static_validation_is_explicitly_untrusted_and_conftest_has_egress_hooks(
    tmp_path,
):
    ir = IRBuilder().build(verified_log())
    out_dir = tmp_path / "egress_suite"
    Compiler().render(ir, out_dir)
    report = Validator().validate(ir, out_dir)

    assert report.stage == "static_validation"
    assert report.trusted_for_execution is False
    conftest = (out_dir / "conftest.py").read_text(encoding="utf-8")
    assert "AI_QA_HOST_RESOLVER_RULES" in conftest
    assert "AI_QA_PROXY_PAC_URL" in conftest
    assert "--host-resolver-rules=" in conftest
    assert "--proxy-pac-url=" in conftest


def test_stage_two_egress_rules_and_container_command_isolation(tmp_path):
    policy = build_egress_rules(["www.saucedemo.com", "169.254.169.254", "10.0.0.5"])
    assert policy.allowed_domains == ("www.saucedemo.com",)
    assert "169.254.169.254" in policy.blocked_metadata_hosts
    assert "10.0.0.0/8" in policy.blocked_cidrs
    assert "MAP * ~NOTFOUND" in policy.host_resolver_rules
    assert "EXCLUDE www.saucedemo.com" in policy.host_resolver_rules
    assert "169.254.169.254" not in policy.host_resolver_rules
    assert "PROXY 127.0.0.1:0" in policy.pac_script
    assert policy.proxy_pac_url.startswith("data:application/x-ns-proxy-autoconfig;base64,")

    suite_dir = tmp_path / "suite"
    suite_dir.mkdir()
    runner = ContainerReplayRunner()
    cmd = runner.build_container_command(
        suite_dir=suite_dir,
        egress_policy=policy,
        secret_env={"QA_PASSWORD": "secret", "OPENAI_API_KEY": "should-not-leak", "DOCKER_HOST": "tcp://evil"},
        visible_browser=False,
    )
    joined = " ".join(cmd)
    assert "--user 65534:65534" in joined
    assert "--read-only" in joined
    assert "--cap-drop=ALL" in joined
    assert "--security-opt=no-new-privileges:true" in joined
    assert "--tmpfs /tmp:rw,noexec,nosuid,size=512m" in joined
    assert "--pids-limit 128" in joined
    assert "docker.sock" not in joined
    assert "OPENAI_API_KEY" not in joined
    assert "DOCKER_HOST" not in joined
    assert "QA_PASSWORD=secret" in cmd
    assert "AI_QA_HEADLESS=1" in cmd

    with pytest.raises(ContainerIsolationError, match="headless"):
        runner.build_container_command(
            suite_dir=suite_dir,
            egress_policy=policy,
            secret_env={},
            visible_browser=True,
        )
