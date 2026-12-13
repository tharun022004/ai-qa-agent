import urllib.parse

import pytest

from src.browser.locator_engine import LocatorEngine
from src.browser.mcp_client import SeleniumMCPClient
from src.execution.action_logger import ActionLogger
from src.execution.completion_gate import CompletionGate
from src.execution.policy_engine import PolicyEngine
from src.execution.retry_manager import RetryManager
from src.execution.verifier import Verifier
from src.orchestration.orchestrator import Orchestrator


SEARCH_FIXTURE = """
<!doctype html>
<html>
  <body>
    <header>
      <form id="header-search-form">
        <input type="SUBMIT" value="Search">
      </form>
    </header>
    <main>
      <form id="main-search-form">
        <input type="text" value="Search store">
        <input type="submit" value="Search">
        <input type="text" placeholder="Search by SKU" title="Title should not win">
        <textarea title="Search details"></textarea>
        <input type="text" name="customerEmail">
        <input type="text" name="ember123" id="search-query">
      </form>
    </main>
  </body>
</html>
"""


LOGIN_FIXTURE = """
<!doctype html>
<html>
  <body>
    <header>
      <div class="header-menu">
        <ul class="top-menu">
          <li><a href="/books">Books</a></li>
        </ul>
      </div>
    </header>
    <nav id="top-nav">
      <ul>
        <li><a href="/inventory">Inventory</a></li>
        <li><a href="/cart">Cart</a></li>
      </ul>
    </nav>
    <main>
      <form id="login-form">
        <label for="email">Email</label>
        <input id="email" name="email" type="email" aria-label="Email">
        <label for="password">Password</label>
        <input id="password" name="password" type="password" aria-label="Password">
        <button id="sign-in" type="button" aria-label="Sign In">Sign In</button>
      </form>
      <aside class="sidebar">
        <div class="block block-category-navigation">
          <ul><li><a href="/books">Books</a></li></ul>
        </div>
      </aside>
      <section class="inventory_list">
        <div class="inventory_item">
          <div class="inventory_item_img"><a href="#"><img alt=""></a></div>
          <div class="inventory_item_description">
            <div class="inventory_item_label">
              <a href="#"><div class="inventory_item_name">Sauce Labs Backpack</div></a>
            </div>
            <div class="pricebar">
              <span>$29.99</span>
              <button data-testid="backpack-add">Add to cart</button>
            </div>
          </div>
        </div>
        <div class="inventory_item">
          <div class="inventory_item_img"><a href="#"><img alt=""></a></div>
          <div class="inventory_item_description">
            <div class="inventory_item_label">
              <a href="#"><div class="inventory_item_name">Sauce Labs Bike Light</div></a>
            </div>
            <div class="pricebar">
              <span>$9.99</span>
              <button data-testid="bike-light-add">Add to cart</button>
            </div>
          </div>
        </div>
      </section>
    </main>
    <input type="button" id="add-to-cart-button-13" value="Add to cart">
    <input type="submit" id="default-submit">
    <input type="reset" id="default-reset">
    <div id="modal" role="dialog" aria-modal="true"
         style="position:fixed;inset:0;background:rgba(0,0,0,.35);z-index:9999">
      <div style="margin:20% auto;width:200px;background:white;padding:20px">
        Close modal
      </div>
    </div>
  </body>
</html>
"""


@pytest.mark.integration
@pytest.mark.asyncio
async def test_live_mcp_selenium_dom_snapshot():
    footer_links = "".join(
        f'<a id="footer-tag-{index}" href="/tag-{index}">Books</a>'
        for index in range(125)
    )
    fixture = LOGIN_FIXTURE.replace(
        "</body>",
        f'<footer><div class="tag-cloud">{footer_links}</div></footer></body>',
    )
    data_url = "data:text/html;charset=utf-8," + urllib.parse.quote(fixture)
    client = SeleniumMCPClient(execution_id="exec_live_phase3")

    try:
        await client.start_session("exec_live_phase3", headed=False)
        assert "start_browser" in client.tool_schemas
        assert "execute_script" in client.tool_schemas
        assert "browser-status://current" in client.resource_uris
        assert "accessibility://current" in client.resource_uris

        await client.navigate(data_url)
        current_url = await client.get_current_url()
        assert current_url.startswith("data:")

        snapshot_id, payload, prompt_data = await client.extract_dom_snapshot()
        assert snapshot_id == "page_001"
        assert payload["elements"]
        prompt = prompt_data["prompt"]
        assert f"SNAPSHOT_ID: {snapshot_id}" in prompt
        assert "//*[@ " not in prompt
        assert "//@" not in prompt
        assert "normalize-space(" not in prompt
        inventory_link = next(
            element
            for element in payload["elements"]
            if element["accessible_name"] == "Inventory"
        )
        assert inventory_link["tag"] == "a"
        assert inventory_link["role"] == "link"
        assert inventory_link["context_container"] == "nav#top-nav"
        assert inventory_link["landmark"] == "nav"
        assert inventory_link["href"] == "/inventory"
        assert inventory_link["locator_type"] == "xpath"
        locator_count = await client.execute_script(
            "return document.evaluate(arguments[0],document,null,"
            "XPathResult.ORDERED_NODE_SNAPSHOT_TYPE,null).snapshotLength;",
            [inventory_link["locator"]],
        )
        assert locator_count == 1
        item_contexts = [
            element["item_context"]
            for element in payload["elements"]
            if element["tag"] == "button"
            and element["accessible_name"] == "Add to cart"
        ]
        assert set(item_contexts) == {
            "Sauce Labs Backpack",
            "Sauce Labs Bike Light",
        }
        book_links = [
            element
            for element in payload["elements"]
            if element["accessible_name"] == "Books"
        ]
        assert len(book_links) == 127
        top_book_link = next(
            element for element in book_links if element["landmark"] == "nav"
        )
        sidebar_book_link = next(
            element for element in book_links if element["landmark"] == "sidebar"
        )
        assert top_book_link["match_count"] == 1
        assert sidebar_book_link["match_count"] == 1
        assert top_book_link["locator"] != sidebar_book_link["locator"]
        assert "top-menu" in top_book_link["locator"]
        assert "block-category-navigation" in sidebar_book_link["locator"]
        assert all(
            "/html/body" not in link["locator"]
            for link in (top_book_link, sidebar_book_link)
        )
        for link in (top_book_link, sidebar_book_link):
            locator_count = await client.execute_script(
                "return document.evaluate(arguments[0],document,null,"
                "XPathResult.ORDERED_NODE_SNAPSHOT_TYPE,null).snapshotLength;",
                [link["locator"]],
            )
            assert locator_count == 1
        assert "Books [nav]" in prompt
        assert "Books [sidebar]" in prompt
        assert len([
            line for line in prompt.splitlines()
            if line.partition("|")[0].isdigit() and "|" in line
        ]) <= 120
        input_button = next(
            element
            for element in payload["elements"]
            if element.get("id_attribute") == "add-to-cart-button-13"
        )
        assert input_button["role"] == "button"
        assert input_button["accessible_name"] == "Add to cart"
        assert input_button["visible_label"] == "Add to cart"
        assert input_button["locator"] == "//*[@id='add-to-cart-button-13']"
        assert input_button["match_count"] == 1
        assert f"{input_button['id']}|input|Add to cart" in prompt

        default_labels = {
            element["id_attribute"]: element["accessible_name"]
            for element in payload["elements"]
            if element.get("id_attribute") in {"default-submit", "default-reset"}
        }
        assert default_labels == {
            "default-submit": "Submit",
            "default-reset": "Reset",
        }

        guard_result = await client.execute_script(
            "return (function(){"
            "function dispatch(href){"
            "const a=document.createElement('a');a.href=href;"
            "document.body.appendChild(a);"
            "const e=new MouseEvent('click',{bubbles:true,cancelable:true});"
            "a.dispatchEvent(e);a.remove();return e.defaultPrevented;}"
            "return {external_blocked:dispatch('https://evil.example.net/'),"
            "local_anchor_allowed:!dispatch('#guard-target')};"
            "})();"
        )
        assert guard_result == {
            "external_blocked": True,
            "local_anchor_allowed": True,
        }
    finally:
        await client.close_session()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_live_search_controls_have_unique_names_and_scoped_locators():
    data_url = (
        "data:text/html;charset=utf-8,"
        + urllib.parse.quote(SEARCH_FIXTURE)
    )
    client = SeleniumMCPClient(execution_id="exec_live_search_controls")
    try:
        await client.start_session("exec_live_search_controls", headed=False)
        await client.navigate(data_url)
        snapshot_id, payload, _ = await client.extract_dom_snapshot()

        search_buttons = [
            item for item in payload["elements"]
            if item["tag"] == "input" and item["accessible_name"] == "Search"
        ]
        assert len(search_buttons) == 2
        assert {
            item["landmark"] for item in search_buttons
        } == {"header", "main"}
        assert {
            item["context_container"] for item in search_buttons
        } == {"form#header-search-form", "form#main-search-form"}
        assert len({item["locator"] for item in search_buttons}) == 2

        for item in search_buttons:
            assert item["match_count"] == 1
            form_id = (
                "header-search-form"
                if item["landmark"] == "header"
                else "main-search-form"
            )
            assert form_id in item["locator"]
            count = await client.execute_script(
                "return document.evaluate(arguments[0],document,null,"
                "XPathResult.ORDERED_NODE_SNAPSHOT_TYPE,null).snapshotLength;",
                [item["locator"]],
            )
            assert count == 1

        search_input = next(
            item for item in payload["elements"]
            if item["tag"] == "input"
            and item.get("type") == "text"
        )
        assert search_input["accessible_name"] == "Search store"
        assert search_input["visible_label"] == "Search store"
        assert search_input["match_count"] == 1
        await client.execute_script(
            "document.querySelector('#main-search-form input[value=\"Search store\"]').value="
            "'Typed query';"
        )

        locator_engine = client.locator_engine
        orchestrator = Orchestrator(
            browser=client,
            snapshot_manager=client.snapshot_manager,
            locator_engine=locator_engine,
            policy_engine=PolicyEngine(),
            verifier=Verifier(client),
            retry_manager=RetryManager(),
            completion_gate=CompletionGate(),
            action_logger=ActionLogger(
                "exec_live_search_controls",
                "search controls",
            ),
            llm_client=object(),
        )
        search_input_id = search_input["id"]
        locator = await orchestrator._pre_action_revalidate(
            snapshot_id,
            search_input_id,
        )
        assert locator.value == search_input["locator"]
        assert {
            item["accessible_name"] for item in payload["elements"]
            if item.get("placeholder") == "Search by SKU"
        } == {"Search by SKU"}
        assert {
            item["accessible_name"] for item in payload["elements"]
            if item["tag"] == "textarea"
        } == {"Search details"}
        assert {
            item["accessible_name"] for item in payload["elements"]
            if item.get("name") == "customerEmail"
        } == {"Customer Email"}
        assert {
            item["accessible_name"] for item in payload["elements"]
            if item.get("name") == "ember123"
        } == {"Search query"}
    finally:
        await client.close_session()
