import subprocess
from pathlib import Path

import pytest

from src.browser.locator_engine import (
    DuplicateLocatorError,
    DynamicIdRejectedError,
    LocatorEngine,
    LocatorSemanticMismatchError,
    ObstructedElementError,
    StaleElementError,
)
from src.browser.snapshot_manager import (
    InvalidSnapshotIdError,
    InvalidatedSnapshotError,
    SnapshotError,
    SnapshotManager,
    StaleSnapshotError,
)
from src.models.action_log import LocatorMetadata


@pytest.fixture
def locator_engine() -> LocatorEngine:
    return LocatorEngine()


def element(locator_value: str = "//*[@data-testid='submit']", **overrides):
    result = {
        "tag": "button",
        "role": "button",
        "accessible_name": "Submit",
        "visible_label": "Submit",
        "context_container": "form#checkout",
        "data-testid": "submit",
        "data-cy": None,
        "id": None,
        "name": None,
        "label": None,
        "placeholder": None,
        "locator": locator_value,
        "rule_tier": 1,
        "stability_score": "HIGH",
        "_locator": LocatorMetadata(
            type="xpath",
            value=locator_value,
            stability_score="HIGH",
            rule_tier=1,
        ),
    }
    result.update(overrides)
    return result


def test_mutation_signals_invalidate_snapshot_after_significant_change():
    manager = SnapshotManager()
    snapshot_id = manager.create_snapshot([element()], mutation_version=10)

    assert manager.observe_mutation(snapshot_id, mutation_version=11, significant=True) is False
    with pytest.raises(InvalidatedSnapshotError):
        manager.get_snapshot(snapshot_id)


def test_navigation_invalidation_makes_snapshot_unusable():
    manager = SnapshotManager()
    snapshot_id = manager.create_snapshot([element()])

    manager.invalidate_on_navigation(snapshot_id)

    with pytest.raises(InvalidatedSnapshotError):
        manager.lookup(snapshot_id, 0)


def test_pre_action_revalidation_passes_for_valid_element(locator_engine):
    locator = locator_engine.build_locator(element())[0]
    live_state = {
        "count": 1,
        "visible": True,
        "enabled": True,
        "obstructed": False,
        "unobstructed": True,
        "tag": "button",
        "role": "button",
        "accessible_name": "Submit",
        "context_container": "form#checkout",
    }

    assert locator_engine.revalidate(
        locator,
        live_state,
        expected_semantics=element(),
    ) is True


def test_pre_action_semantics_normalize_multiline_select_accessible_name(locator_engine):
    expected = element(
        tag="select",
        role="combobox",
        accessible_name="Position Name: A to Z",
        visible_label="Position Name: A to Z",
        context_container="form#sorting",
    )
    live_state = {
        "count": 1,
        "visible": True,
        "enabled": True,
        "obstructed": False,
        "unobstructed": True,
        "tag": "select",
        "role": "combobox",
        "accessible_name": "Position\nName: A to Z",
        "context_container": "form#sorting",
    }

    assert locator_engine.revalidate(
        locator_engine.build_locator(expected)[0],
        live_state,
        expected_semantics=expected,
    ) is True


def test_input_button_value_is_used_by_tier_six_locator(locator_engine):
    input_button = element(
        "//*[@value='Add to cart']",
        tag="input",
        role="button",
        accessible_name="Add to cart",
        visible_label="Add to cart",
        type="button",
        id=None,
        name=None,
        **{"data-testid": None, "data-cy": None},
    )

    locator, tier = locator_engine.build_locator(input_button)

    assert tier == 4
    assert locator.value == (
        "//input[@type='button' and "
        "(@aria-label='Add to cart' or @value='Add to cart' "
        "or @title='Add to cart')]"
    )


@pytest.mark.parametrize(
    "live_state,exception",
    [
        ({"count": 0, "visible": True, "enabled": True, "obstructed": False}, StaleElementError),
        ({"count": 1, "visible": False, "enabled": True, "obstructed": False}, StaleElementError),
        ({"count": 1, "visible": True, "enabled": False, "obstructed": False}, StaleElementError),
        (
            {
                "count": 1,
                "visible": True,
                "enabled": True,
                "obstructed": True,
                "obstruction_reason": "Modal overlay",
            },
            ObstructedElementError,
        ),
    ],
)
def test_pre_action_revalidation_rejects_invalid_states(
    locator_engine,
    live_state,
    exception,
):
    locator = locator_engine.build_locator(element())[0]

    with pytest.raises(exception):
        locator_engine.revalidate(locator, live_state)


def test_duplicate_locator_rejection(locator_engine):
    duplicate_a = element("//*[@data-testid='submit']", **{"data-testid": "submit"})
    duplicate_b = element("//*[@data-testid='submit']", **{"data-testid": "submit"})

    with pytest.raises(DuplicateLocatorError):
        locator_engine.reject_duplicate_locators([duplicate_a, duplicate_b])


@pytest.mark.parametrize(
    "dynamic_id",
    [
        "ember123",
        "react-456",
        "mui-123-456",
        ":r12:",
        "js-987",
        "123e4567-e89b-12d3-a456-426614174000",
        "generated_hash_123",
    ],
)
def test_dynamic_ids_are_rejected(locator_engine, dynamic_id):
    with pytest.raises(DynamicIdRejectedError):
        locator_engine.reject_dynamic_id(dynamic_id)


def test_dynamic_id_fallback_is_rejected_from_stable_id_locator(locator_engine):
    dynamic = element(
        "//*[@id='ember123']",
        **{"id": "ember123", "data-testid": None},
    )

    with pytest.raises(DynamicIdRejectedError):
        locator_engine.build_locator(dynamic)


def test_semantic_context_mismatch_is_rejected(locator_engine):
    expected = element()
    actual = element()
    actual["context_container"] = "form#login"

    with pytest.raises(LocatorSemanticMismatchError):
        locator_engine.validate_semantic_context(expected, actual)


def test_overlay_blocks_click_target_is_detected(locator_engine):
    live_state = {
        "count": 1,
        "visible": True,
        "enabled": True,
        "obstructed": True,
        "obstruction_reason": "Dialog overlay",
    }

    with pytest.raises(ObstructedElementError, match="Dialog overlay"):
        locator_engine.revalidate(
            locator_engine.build_locator(element())[0],
            live_state,
        )


def test_stale_element_lookup_is_rejected(locator_engine):
    with pytest.raises(StaleElementError):
        locator_engine.revalidate(
            locator_engine.build_locator(element())[0],
            {},
        )


def test_expired_snapshot_id_and_stale_element_id_are_rejected():
    manager = SnapshotManager()
    snapshot_id = manager.create_snapshot([element()])
    manager.invalidate_snapshot(snapshot_id, "DOM changed")

    with pytest.raises(InvalidatedSnapshotError):
        manager.lookup(snapshot_id, 0)

    with pytest.raises(InvalidSnapshotIdError):
        manager.lookup("page_999", 0)

    active_id = manager.create_snapshot([element()])
    with pytest.raises(StaleSnapshotError):
        manager.lookup(active_id, 42)


def test_unknown_snapshot_id_is_rejected():
    manager = SnapshotManager()

    with pytest.raises(InvalidSnapshotIdError):
        manager.lookup("expired-page", 0)


def test_snapshot_target_resolution_uses_semantics_when_locator_changes():
    manager = SnapshotManager()
    original_id = manager.create_snapshot([
        element(
            "//*[@data-testid='old-target']",
            accessible_name="Add to cart",
            visible_label="Add to cart",
            item_context="Sauce Labs Backpack",
        )
    ])
    original_metadata = manager.get_element_metadata(original_id, 0)
    refreshed_id = manager.create_snapshot([
        element(
            "//*[@data-testid='unrelated']",
            accessible_name="Open details",
            visible_label="Open details",
            item_context="Other product",
        ),
        element(
            "//*[@data-testid='new-target']",
            accessible_name="Add to cart",
            visible_label="Add to cart",
            item_context="Sauce Labs Backpack",
        ),
    ])

    assert manager.find_matching_element_id(refreshed_id, original_metadata) == 1


def test_snapshot_target_resolution_rejects_ambiguous_semantic_match():
    manager = SnapshotManager()
    original_id = manager.create_snapshot([
        element(
            "//*[@data-testid='old-target']",
            accessible_name="Add to cart",
            visible_label="Add to cart",
            item_context="Sauce Labs Backpack",
        )
    ])
    original_metadata = manager.get_element_metadata(original_id, 0)
    refreshed_id = manager.create_snapshot([
        element(
            "//*[@data-testid='new-target-1']",
            accessible_name="Add to cart",
            visible_label="Add to cart",
            item_context="Sauce Labs Backpack",
        ),
        element(
            "//*[@data-testid='new-target-2']",
            accessible_name="Add to cart",
            visible_label="Add to cart",
            item_context="Sauce Labs Backpack",
        ),
    ])

    assert manager.find_matching_element_id(refreshed_id, original_metadata) is None


def test_formatted_llm_payload_masks_xpaths_and_html():
    manager = SnapshotManager()
    snapshot_id = manager.create_snapshot([element()], current_url="https://staging.example.com")
    payload = manager.format_llm_payload(
        snapshot_id=snapshot_id,
        goal="Submit checkout",
        current_url="https://staging.example.com/checkout",
    )

    assert f"SNAPSHOT_ID: {snapshot_id}" in payload
    assert "0|button|Submit" in payload
    assert "//*[@ " not in payload
    assert "//@" not in payload
    assert "normalize-space(" not in payload
    assert "<html" not in payload.lower()
    assert "getpagesource" not in payload.lower()


def test_link_href_is_kept_local_and_not_in_llm_payload():
    manager = SnapshotManager()
    snapshot_id = manager.create_snapshot([
        element(
            tag="a",
            role="link",
            accessible_name="Orders",
            visible_label="Orders",
            href="/orders?token=local-secret",
        )
    ])

    payload = manager.format_llm_payload(
        snapshot_id,
        goal="Open orders",
        current_url="https://staging.example.com/",
    )

    assert manager.get_element_metadata(snapshot_id, 0)["href"] == (
        "/orders?token=local-secret"
    )
    assert "local-secret" not in payload
    assert "/orders?token=" not in payload


def test_formatted_llm_payload_disambiguates_repeated_controls():
    manager = SnapshotManager()
    snapshot_id = manager.create_snapshot(
        [
            element(
                accessible_name="Add to cart",
                visible_label="Add to cart",
                item_context="Trail shoes",
            ),
            element(
                accessible_name="Add to cart",
                visible_label="Add to cart",
                item_context="Coffee beans",
            ),
            element(
                accessible_name="Checkout",
                visible_label="Checkout",
                item_context="Order summary",
            ),
            element(
                accessible_name="",
                visible_label="",
                item_context="Recommended item| one\n",
            ),
        ]
    )

    payload = manager.format_llm_payload(
        snapshot_id=snapshot_id,
        goal="Add an item",
        current_url="https://staging.example.com",
    )

    assert "0|button|Add to cart (Trail shoes)" in payload
    assert "1|button|Add to cart (Coffee beans)" in payload
    assert "2|button|Checkout" in payload
    assert "3|button|Recommended item  one" in payload


def test_formatted_llm_payload_is_bounded_and_preserves_landmark_context():
    manager = SnapshotManager()
    elements = [
        element("//*[@id='header-link']", accessible_name="Home", visible_label="Home", landmark="header"),
        element("//*[@id='nav-link']", accessible_name="Products", visible_label="Products", landmark="nav"),
        element("//*[@id='main-button']", accessible_name="Continue", visible_label="Continue", landmark="main"),
        element("//*[@id='footer-link']", accessible_name="Privacy", visible_label="Privacy", landmark="footer"),
        element(
            "//*[@id='backpack-add']",
            accessible_name="Add to cart",
            visible_label="Add to cart",
            item_context="Sauce Labs Backpack",
            landmark="main",
        ),
        element(
            "//*[@id='bike-add']",
            accessible_name="Add to cart",
            visible_label="Add to cart",
            item_context="Sauce Labs Bike Light",
            landmark="main",
        ),
        element(
            "//*[@id='backpack-add']",
            accessible_name="Add to cart",
            visible_label="Add to cart",
            item_context="Sauce Labs Backpack",
            landmark="main",
        ),
    ]
    for index in range(125):
        label = "Target Account" if index == 124 else f"Link {index}"
        elements.append(element(
            f"//*[@id='link-{index}']",
            accessible_name=label,
            visible_label=label,
            landmark="nav",
        ))

    snapshot_id = manager.create_snapshot(elements)
    payload = manager.format_llm_payload(
        snapshot_id=snapshot_id,
        goal="Open Target Account",
        current_url="https://staging.example.com",
    )
    rows = [
        line for line in payload.splitlines()
        if line.partition("|")[0].isdigit() and "|" in line
    ]

    assert len(rows) <= 120
    assert "ELEMENTS_OMITTED:" in payload
    assert "Target Account [nav]" in payload
    assert "4|button|Add to cart (Sauce Labs Backpack) [main]" in payload
    assert "5|button|Add to cart (Sauce Labs Bike Light) [main]" in payload
    assert not any(line.startswith("6|") for line in rows)
    for landmark in ("[header]", "[nav]", "[main]", "[footer]"):
        assert landmark in payload


def test_payload_prioritizes_navigation_links_over_footer_tag_cloud_at_row_limit():
    manager = SnapshotManager()
    elements = [
        element(
            f"//*[@id='footer-books-{index}']",
            tag="a",
            role="link",
            accessible_name="Books",
            visible_label="Books",
            landmark="footer",
            match_count=1,
        )
        for index in range(125)
    ]
    elements.append(element(
        "//*[@id='top-books']",
        tag="a",
        role="link",
        accessible_name="Books",
        visible_label="Books",
        landmark="nav",
        match_count=1,
    ))

    snapshot_id = manager.create_snapshot(elements)
    payload = manager.format_llm_payload(
        snapshot_id=snapshot_id,
        goal="Open Books",
        current_url="https://staging.example.com",
    )
    rows = [
        line for line in payload.splitlines()
        if line.partition("|")[0].isdigit() and "|" in line
    ]

    assert len(rows) == 90
    assert "125|a|Books [nav]" in rows
    assert manager.get_element_metadata(snapshot_id, 125)["match_count"] == 1


@pytest.mark.parametrize("goal", [
    "Typing a catalog search",
    "Filling the search field",
    "Searching the catalog",
    "Submitting the search form",
])
def test_search_goals_retain_relevant_form_controls_at_row_limit(goal):
    manager = SnapshotManager()
    elements = [
        element(
            f"//*[@id='link-{index}']",
            tag="a",
            role="link",
            accessible_name=f"Catalog link {index}",
            visible_label=f"Catalog link {index}",
            landmark="nav",
        )
        for index in range(140)
    ]
    elements.extend([
        element(
            "//input[@value='Search store']",
            tag="input",
            role="",
            accessible_name="Search store",
            visible_label="Search store",
            context_container="form#main-search",
            type="text",
            id=None,
            name=None,
            landmark="header",
        ),
        element(
            "//button[normalize-space(.)='Search']",
            tag="button",
            role="button",
            accessible_name="Search",
            visible_label="Search",
            type="submit",
            landmark="header",
        ),
    ])

    snapshot_id = manager.create_snapshot(elements)
    payload = manager.format_llm_payload(
        snapshot_id=snapshot_id,
        goal=goal,
        current_url="https://staging.example.com",
    )
    rows = [
        line for line in payload.splitlines()
        if line.partition("|")[0].isdigit() and "|" in line
    ]

    assert len(rows) == 90
    assert "140|input|Search store [header]" in rows
    assert "141|button|Search [header]" in rows
    assert rows.index("140|input|Search store [header]") < 90
    assert rows.index("141|button|Search [header]") < 90


def test_text_input_static_value_is_valid_semantic_name(locator_engine):
    expected = element(
        "//input[@value='Search store']",
        tag="input",
        role="",
        accessible_name="Search store",
        visible_label="Search store",
        context_container="form#main-search",
        type="text",
        id=None,
        name=None,
        **{"data-testid": None, "data-cy": None},
    )
    live_state = {
        "count": 1,
        "visible": True,
        "enabled": True,
        "obstructed": False,
        "unobstructed": True,
        "tag": "input",
        "role": "textbox",
        "accessible_name": "Search store",
        "context_container": "form#main-search",
    }

    assert locator_engine.revalidate(
        locator_engine.build_locator(expected)[0],
        live_state,
        expected_semantics=expected,
    )


def test_formatted_llm_payload_distinguishes_aria_label_from_visible_text():
    manager = SnapshotManager()
    snapshot_id = manager.create_snapshot([
        element(
            accessible_name="Add to basket",
            visible_label="Add to basket",
            normalized_text="Add to cart",
        )
    ])

    payload = manager.format_llm_payload(
        snapshot_id=snapshot_id,
        goal="Add the product",
        current_url="https://staging.example.com",
    )

    assert "0|button|Add to basket (visible text: Add to cart)" in payload
    metadata = manager.get_element_metadata(snapshot_id, 0)
    assert metadata["normalized_text"] == "Add to cart"


@pytest.mark.parametrize("leaking_label", ["//*[@id='secret']", "<html>raw page</html>"])
def test_formatted_llm_payload_rejects_xpath_and_html_labels(leaking_label):
    manager = SnapshotManager()
    snapshot_id = manager.create_snapshot(
        [element(visible_label=leaking_label, accessible_name=leaking_label)]
    )

    with pytest.raises(SnapshotError, match="XPath or raw HTML"):
        manager.format_llm_payload(
            snapshot_id=snapshot_id,
            goal="Inspect page",
            current_url="https://staging.example.com",
        )


def test_locator_metadata_is_categorical_not_probability():
    metadata = LocatorMetadata(
        type="xpath",
        value="//*[@data-testid='submit']",
        stability_score="HIGH",
        rule_tier=1,
    )

    assert metadata.stability_score in {"HIGH", "MEDIUM", "LOW"}


def test_dom_distiller_file_exists_and_is_readable():
    distiller = Path("src/browser/dom_distiller.js")

    assert distiller.is_file()
    content = distiller.read_text(encoding="utf-8")
    assert "MutationObserver" in content
    assert "elementsFromPoint" in content
    assert "document.evaluate" in content
    assert "data-testid" in content
    assert "function getLandmark" in content
    assert "landmark: getLandmark(element)" in content
    assert "function installNavigationProtection" in content
    assert "event.stopImmediatePropagation()" in content
    assert "href: element.tagName.toLowerCase() === \"a\"" in content
    assert "function isVisibleModalContainer" in content
    assert "aria-hidden" in content
    assert "parseFloat(style.opacity || \"1\") === 0" in content
    assert "function getStateFlags" in content


def test_dom_distiller_javascript_syntax():
    result = subprocess.run(
        ["node", "--check", "src/browser/dom_distiller.js"],
        cwd=Path("."),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_snapshot_emits_non_default_state_flags_only():
    manager = SnapshotManager()
    snapshot_id = manager.create_snapshot([
        element(
            "//*[@id='agree']",
            tag="input",
            role="checkbox",
            accessible_name="Agree",
            visible_label="Agree",
            checked=True,
            required=True,
        ),
        element(
            "//*[@id='plain']",
            tag="button",
            role="button",
            accessible_name="Plain",
            visible_label="Plain",
        ),
    ])

    payload = manager.format_llm_payload(
        snapshot_id,
        goal="Complete form",
        current_url="https://staging.example.com/form",
    )

    assert "0|input|Agree|[checked,required]" in payload
    assert "1|button|Plain\n" in payload or payload.splitlines()[-2] == "1|button|Plain"


def test_snapshot_scopes_to_visible_modal_and_falls_back_to_full_page_on_retry():
    manager = SnapshotManager()
    elements = [
        element(
            f"//*[@id='bg-{idx}']",
            tag="a",
            role="link",
            accessible_name=f"Background {idx}",
            visible_label=f"Background {idx}",
            landmark="nav" if idx % 2 == 0 else "footer",
            in_modal=False,
        )
        for idx in range(105)
    ]
    elements.append(
        element(
            "//*[@id='confirm-modal']",
            tag="button",
            role="button",
            accessible_name="Confirm",
            visible_label="Confirm",
            landmark="main",
            in_modal=True,
        )
    )
    snapshot_id = manager.create_snapshot(elements)

    default_payload = manager.format_llm_payload(
        snapshot_id,
        goal="Confirm dialog",
        current_url="https://staging.example.com/orders",
        retry_turn=False,
    )
    assert "MODAL_SCOPE: active_dialog_only" in default_payload
    assert "105|button|Confirm [main]|[in-modal]" in default_payload
    assert "Background 0" not in default_payload
    omitted_line = next(
        line for line in default_payload.splitlines()
        if line.startswith("ELEMENTS_OMITTED:")
    )
    assert "ELEMENTS_OMITTED: 105 (landmarks:" in omitted_line
    assert "nav=" in omitted_line
    assert "footer=" in omitted_line

    retry_payload = manager.format_llm_payload(
        snapshot_id,
        goal="Confirm dialog",
        current_url="https://staging.example.com/orders",
        retry_turn=True,
    )
    retry_rows = [
        line for line in retry_payload.splitlines()
        if line.partition("|")[0].isdigit() and "|" in line
    ]
    assert "MODAL_SCOPE: active_dialog_only" not in retry_payload
    assert "Background 0" in retry_payload
    assert "105|button|Confirm [main]|[in-modal]" in retry_payload
    assert len(retry_rows) == 106


def test_locator_engine_css_shadow_validation_and_context_snapshot_flags(locator_engine):
    from src.browser.capability_matrix import BrowserCapabilityMatrix
    from src.models.ir import ContextHop

    css_loc, tier = locator_engine.build_css_locator({
        "tag": "button",
        "role": "button",
        "accessible_name": "Save",
        "data-testid": "shadow-save",
    })
    assert css_loc.type == "css"
    assert css_loc.value == '[data-testid="shadow-save"]'
    assert tier == 1

    chain = [
        ContextHop(type="iframe", locator="iframe#app", strategy="css"),
        ContextHop(type="shadow", locator="my-widget", strategy="css"),
    ]
    assert locator_engine.validate_context_chain(chain, css_loc) == chain

    xpath_loc = LocatorMetadata(type="xpath", value="//button", stability_score="LOW", rule_tier=8)
    with pytest.raises(Exception, match="type='css'"):
        locator_engine.validate_context_chain(chain, xpath_loc)

    manager = SnapshotManager()
    sid = manager.create_snapshot([
        {
            "tag": "button",
            "role": "button",
            "accessible_name": "Toggle menu",
            "visible_label": "Toggle menu",
            "locator_type": "css",
            "locator": '[data-testid="toggle"]',
            "rule_tier": 1,
            "stability_score": "HIGH",
            "aria_expanded": "true",
            "aria_controls": "menu-list",
            "context_chain": [hop.model_dump() for hop in chain],
        }
    ])
    payload = manager.format_llm_payload(sid, "Open menu", "https://staging.example.com")
    assert "0|button|Toggle menu|[expanded,in-shadow,in-iframe]" in payload
    assert "//@" not in payload

    # Guardrail #3: Capability matrix reports unsupported for closed Shadow DOM and
    # never marks mocked/unverified capabilities as supported
    matrix = BrowserCapabilityMatrix.evaluate(
        accessibility_source="js_fallback",
        closed_shadow_detected=True,
    )
    assert set(matrix.keys()) == {
        "open_shadow_dom",
        "closed_shadow_dom",
        "same_origin_iframe",
        "cross_origin_iframe",
        "nested_iframe_shadow_dom",
        "accessibility_inspection",
        "virtualized_tables",
        "canvas_controls",
    }
    assert matrix["closed_shadow_dom"].status == "unsupported"
    assert matrix["open_shadow_dom"].status == "partially_supported"
    assert matrix["same_origin_iframe"].status == "partially_supported"
    assert matrix["cross_origin_iframe"].status == "partially_supported"
    assert matrix["nested_iframe_shadow_dom"].status == "partially_supported"
    assert matrix["accessibility_inspection"].status == "partially_supported"
    assert matrix["virtualized_tables"].status == "partially_supported"
    assert matrix["canvas_controls"].status == "partially_supported"

    unredacted_matrix = BrowserCapabilityMatrix.evaluate(
        visual_redaction_configured=False,
    )
    assert unredacted_matrix["canvas_controls"].status == "unsupported"

    # Even with all live_*_verified flags enabled, structural limits remain guarded
    live_matrix = BrowserCapabilityMatrix.evaluate(
        accessibility_source="mcp_resource",
        live_open_shadow_verified=True,
        live_same_origin_iframe_verified=True,
        live_cross_origin_iframe_verified=True,
        live_nested_chain_verified=True,
        live_accessibility_verified=True,
        live_virtualized_verified=True,
        live_canvas_visual_verified=True,
        visual_redaction_configured=True,
        closed_shadow_detected=True,
    )
    assert live_matrix["closed_shadow_dom"].status == "unsupported"
    assert live_matrix["cross_origin_iframe"].status == "partially_supported"
    assert live_matrix["virtualized_tables"].status == "partially_supported"
    assert live_matrix["open_shadow_dom"].status == "supported"
    assert live_matrix["same_origin_iframe"].status == "supported"
    assert live_matrix["nested_iframe_shadow_dom"].status == "supported"
    assert live_matrix["accessibility_inspection"].status == "supported"
    assert live_matrix["canvas_controls"].status == "supported"

    distiller_text = Path("src/browser/dom_distiller.js").read_text(encoding="utf-8")
    assert "function buildCssLocator" in distiller_text
    assert "function getAccessibilityDetails" in distiller_text
    assert "function detectVirtualizedContainers" in distiller_text
    assert "function readVirtualizedRows" in distiller_text
    assert "function collectVisualControls" in distiller_text
    assert "function extractSensitiveRegions" in distiller_text
    assert "closed_shadow_hosts" in distiller_text
    assert "cross_origin_iframes" in distiller_text
    assert "visual_controls" in distiller_text
