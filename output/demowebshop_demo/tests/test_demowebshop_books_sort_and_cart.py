import os
import re
import pytest
from pages.home_page import HomePage

from pages.books_page import BooksPage

from pages.computing_and_internet_page import ComputingAndInternetPage

from pages.cart_page import CartPage




def test_demowebshop_books_sort_and_cart(driver):
    pages = {

        'HomePage': HomePage(driver),

        'BooksPage': BooksPage(driver),

        'ComputingAndInternetPage': ComputingAndInternetPage(driver),

        'CartPage': CartPage(driver),

    }
    components = {

    }
    driver.get('https://demowebshop.tricentis.com/')




    target = pages['HomePage']


    target.click('element_1')





    target = pages['BooksPage']



    select_value = 'Price: Low to High'

    target.select('element_2', select_value)





    target = pages['BooksPage']


    target.click('element_3')





    target = pages['ComputingAndInternetPage']


    target.click('element_4')





    target = pages['ComputingAndInternetPage']


    target.click('element_5')




    assertion_target = pages['CartPage']


    actual = assertion_target.assertion_value(
        '',
        'assert_url',
        None,
    )

    assert str(actual) == 'https://demowebshop.tricentis.com/cart'




    assertion_target = pages['CartPage']


    actual = assertion_target.assertion_value(
        '',
        'assert_url',
        None,
    )

    assert '/cart' in str(actual)



