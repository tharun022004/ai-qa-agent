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


def test_dom_distiller_javascript_syntax():
    result = subprocess.run(
        ["node", "--check", "src/browser/dom_distiller.js"],
        cwd=Path("."),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
