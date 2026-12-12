import urllib.parse

import pytest

from src.browser.mcp_client import SeleniumMCPClient


LOGIN_FIXTURE = """
<!doctype html>
<html>
  <body>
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
    data_url = "data:text/html;charset=utf-8," + urllib.parse.quote(LOGIN_FIXTURE)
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
            if element["accessible_name"] == "Add to cart"
        ]
        assert set(item_contexts) == {
            "Sauce Labs Backpack",
            "Sauce Labs Bike Light",
        }
    finally:
        await client.close_session()
