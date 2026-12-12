import os
import re
import pytest
from pages.home_page import HomePage

from pages.inventory_html_page import InventoryHtmlPage

from pages.cart_html_page import CartHtmlPage


from components.shared_ui_component import SharedUiComponent



def test_saucedemo_login_and_cart(driver):
    pages = {

        'HomePage': HomePage(driver),

        'InventoryHtmlPage': InventoryHtmlPage(driver),

        'CartHtmlPage': CartHtmlPage(driver),

    }
    components = {

        'SharedUiComponent': SharedUiComponent(driver),

    }
    driver.get('https://www.saucedemo.com')

    target = components.get('SharedUiComponent') or pages['HomePage']

    secret_value = os.getenv('SAUCE_USERNAME')
    assert secret_value is not None, "Missing required environment variable SAUCE_USERNAME"
    target.fill('element_1', secret_value)


    target = components.get('SharedUiComponent') or pages['HomePage']

    secret_value = os.getenv('SAUCE_PASSWORD')
    assert secret_value is not None, "Missing required environment variable SAUCE_PASSWORD"
    target.fill('element_2', secret_value)


    target = components.get('SharedUiComponent') or pages['InventoryHtmlPage']

    target.click('element_3')


    target = components.get('SharedUiComponent') or pages['InventoryHtmlPage']

    target.click('element_4')


    target = components.get('SharedUiComponent') or pages['CartHtmlPage']

    target.click('element_5')



    assertion_target = components.get('SharedUiComponent') or pages['CartHtmlPage']

    actual = assertion_target.assertion_value(
        'element_6',
        'assert_visible',
        None,
    )

    assert bool(actual) == bool(1)



    assertion_target = components.get('SharedUiComponent') or pages['CartHtmlPage']

    actual = assertion_target.assertion_value(
        'element_6',
        'assert_text',
        None,
    )

    assert 'Sauce Labs Backpack' in str(actual)



