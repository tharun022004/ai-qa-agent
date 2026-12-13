import os
import re
import pytest
from pages.home_page import HomePage

from pages.practice_page import PracticePage

from pages.practice_test_login_page import PracticeTestLoginPage

from pages.logged_in_successfully_page import LoggedInSuccessfullyPage

from pages.courses_page import CoursesPage




def test_pta_multipage_link_navigation(driver):
    pages = {

        'HomePage': HomePage(driver),

        'PracticePage': PracticePage(driver),

        'PracticeTestLoginPage': PracticeTestLoginPage(driver),

        'LoggedInSuccessfullyPage': LoggedInSuccessfullyPage(driver),

        'CoursesPage': CoursesPage(driver),

    }
    components = {

    }
    driver.get('https://practicetestautomation.com/')




    target = pages['HomePage']


    target.click('element_1')





    target = pages['PracticePage']


    target.click('element_2')





    target = pages['PracticeTestLoginPage']


    secret_value = os.getenv('PTA_USERNAME')
    assert secret_value is not None, "Missing required environment variable PTA_USERNAME"
    target.fill('element_3', secret_value)





    target = pages['PracticeTestLoginPage']


    secret_value = os.getenv('PTA_PASSWORD')
    assert secret_value is not None, "Missing required environment variable PTA_PASSWORD"
    target.fill('element_4', secret_value)





    target = pages['PracticeTestLoginPage']


    target.click('element_5')





    target = pages['LoggedInSuccessfullyPage']


    target.click('element_6')




    assertion_target = pages['CoursesPage']


    actual = assertion_target.assertion_value(
        '',
        'assert_url',
        None,
    )

    assert '/courses/' in str(actual)




    assertion_target = pages['CoursesPage']


    actual = assertion_target.assertion_value(
        '',
        'assert_url',
        None,
    )

    assert '/courses/' in str(actual)



