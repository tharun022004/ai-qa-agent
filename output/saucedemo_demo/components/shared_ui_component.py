from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


class SharedUiComponent:
    def __init__(self, driver):
        self.driver = driver
        self.locators = {

            'element_1': (By.XPATH, "//*[@id='user-name']"),

            'element_2': (By.XPATH, "//*[@id='password']"),

            'element_3': (By.XPATH, "//*[@id='login-button']"),

            'element_4': (By.XPATH, "//*[@id='add-to-cart-sauce-labs-backpack']"),

            'element_5': (By.XPATH, "//a[@role='button' and @aria-label='Cart, 1 items']"),

            'element_6': (By.XPATH, "//*[@id='item_4_title_link']"),

        }

    def _element(self, locator_ref, clickable=False):
        condition = (
            EC.element_to_be_clickable(self.locators[locator_ref])
            if clickable
            else EC.presence_of_element_located(self.locators[locator_ref])
        )
        return WebDriverWait(self.driver, 10).until(condition)

    def click(self, locator_ref):
        self._element(locator_ref, clickable=True).click()

    def fill(self, locator_ref, value):
        element = WebDriverWait(self.driver, 10).until(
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
            WebDriverWait(self.driver, 10).until(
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
        return WebDriverWait(self.driver, 10).until(
            EC.invisibility_of_element_located(self.locators[locator_ref])
        )
