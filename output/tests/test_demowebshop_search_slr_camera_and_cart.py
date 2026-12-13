import os
import re
import pytest
from pages.search_page import SearchPage

from pages.digital_slr_camera_page import DigitalSlrCameraPage

from pages.cart_page import CartPage




def test_demowebshop_search_slr_camera_and_cart(driver):
    pages = {

        'SearchPage': SearchPage(driver),

        'DigitalSlrCameraPage': DigitalSlrCameraPage(driver),

        'CartPage': CartPage(driver),

    }
    components = {

    }
    driver.get('https://demowebshop.tricentis.com/search')




    target = pages['SearchPage']


    secret_value = os.getenv('SEARCH_QUERY')
    assert secret_value is not None, "Missing required environment variable SEARCH_QUERY"
    target.fill('element_1', secret_value)





    target = pages['SearchPage']


    target.click('element_2')





    target = pages['SearchPage']


    target.click('element_3')





    target = pages['DigitalSlrCameraPage']


    target.click('element_4')





    target = pages['DigitalSlrCameraPage']


    target.click('element_5')




    assertion_target = pages['CartPage']


    actual = assertion_target.assertion_value(
        '',
        'assert_url',
        None,
    )

    assert '/cart' in str(actual)




    assertion_target = pages['CartPage']


    actual = assertion_target.assertion_value(
        'element_6',
        'assert_visible',
        None,
    )

    assert bool(actual) == bool(1)



