import os
import re
import pytest
from pages.home_page import HomePage

from pages.orders_page import OrdersPage


from components.shared_ui_component import SharedUiComponent



def test_local_portal_pending_orders(driver):
    pages = {

        'HomePage': HomePage(driver),

        'OrdersPage': OrdersPage(driver),

    }
    components = {

        'SharedUiComponent': SharedUiComponent(driver),

    }
    driver.get('http://127.0.0.1:8765/')

    target = components.get('SharedUiComponent') or pages['HomePage']

    secret_value = os.getenv('QA_PORTAL_USERNAME')
    assert secret_value is not None, "Missing required environment variable QA_PORTAL_USERNAME"
    target.fill('element_1', secret_value)


    target = components.get('SharedUiComponent') or pages['HomePage']

    secret_value = os.getenv('QA_PORTAL_PASSWORD')
    assert secret_value is not None, "Missing required environment variable QA_PORTAL_PASSWORD"
    target.fill('element_2', secret_value)


    target = components.get('SharedUiComponent') or pages['OrdersPage']

    target.click('element_3')


    target = components.get('SharedUiComponent') or pages['OrdersPage']


    select_value = 'Pending'

    target.select('element_4', select_value)



    assertion_target = components.get(None) or pages['OrdersPage']

    actual = assertion_target.assertion_value(
        '',
        'assert_url',
        None,
    )

    assert str(actual) == 'http://127.0.0.1:8765/orders'



    assertion_target = components.get('SharedUiComponent') or pages['OrdersPage']

    actual = assertion_target.assertion_value(
        'element_5',
        'assert_count',
        None,
    )

    assert float(actual) >= float(1)



    assertion_target = components.get('SharedUiComponent') or pages['OrdersPage']

    actual = assertion_target.assertion_value(
        'element_5',
        'assert_count',
        None,
    )

    assert float(actual) >= float(1)



    assertion_target = components.get('SharedUiComponent') or pages['OrdersPage']

    actual = assertion_target.assertion_value(
        'element_6',
        'assert_count',
        None,
    )

    assert float(actual) >= float(1)



