from selenium.webdriver.common.by import By
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    StaleElementReferenceException,
    TimeoutException,
)
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


class SearchPage:
    def __init__(self, driver):
        self.driver = driver
        self.timeout = 10
        self.locators = {

            'element_1': (By.XPATH, "//*[@id='Q']"),

            'element_2': (By.XPATH, "//div[contains(concat(' ',normalize-space(@class),' '),' search-input ')]//input[translate(@type,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')='submit' and (normalize-space(.)='Search' or @aria-label='Search' or @value='Search' or @title='Search')]"),

            'element_3': (By.XPATH, "//a[normalize-space(.)='Digital SLR Camera 12.2 Mpixel' or @aria-label='Digital SLR Camera 12.2 Mpixel']"),

        }

    def _element(self, locator_ref, clickable=False):
        condition = (
            EC.element_to_be_clickable(self.locators[locator_ref])
            if clickable
            else EC.presence_of_element_located(self.locators[locator_ref])
        )
        return WebDriverWait(self.driver, self.timeout).until(condition)

    def click(self, locator_ref):
        last_interception = None
        last_stale_reference = None

        def click_when_ready(_driver):
            nonlocal last_interception, last_stale_reference
            try:
                element = self._element(locator_ref, clickable=True)
                self.driver.execute_script(
                    "arguments[0].scrollIntoView({block: 'center', inline: 'center'});",
                    element,
                )
                element.click()
                return True
            except ElementClickInterceptedException as exc:
                last_interception = exc
                return False
            except StaleElementReferenceException as exc:
                last_stale_reference = exc
                return False

        try:
            WebDriverWait(self.driver, self.timeout).until(click_when_ready)
        except TimeoutException as exc:
            if last_interception is not None:
                raise last_interception
            if last_stale_reference is not None:
                raise exc from last_stale_reference
            raise

    def fill(self, locator_ref, value):
        element = WebDriverWait(self.driver, self.timeout).until(
            EC.visibility_of_element_located(self.locators[locator_ref])
        )
        element.clear()
        element.send_keys(value)

    def select(self, locator_ref, value):
        from selenium.webdriver.support.ui import Select
        Select(self._element(locator_ref)).select_by_visible_text(value)

    def assertion_value(self, locator_ref, command, attribute=None):
        if command == "assert_url":
            return self.driver.current_url
        if command == "assert_visible":
            WebDriverWait(self.driver, self.timeout).until(
                EC.visibility_of_element_located(self.locators[locator_ref])
            )
            return True
        element = self._element(locator_ref)
        if command == "assert_text":
            return element.text
        if command == "assert_attribute":
            return element.get_attribute(attribute)
        if command == "assert_count":
            return len(self.driver.find_elements(*self.locators[locator_ref]))
        if command == "assert_value":
            return element.get_attribute("value")
        raise ValueError("Unsupported assertion command: " + command)

    def is_not_visible(self, locator_ref):
        return WebDriverWait(self.driver, self.timeout).until(
            EC.invisibility_of_element_located(self.locators[locator_ref])
        )
