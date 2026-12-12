import os
import pytest
from selenium import webdriver


@pytest.fixture
def driver():
    options = webdriver.ChromeOptions()
    if os.getenv("AI_QA_HEADLESS", "1").lower() not in {"0", "false", "no"}:
        options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--window-size=1440,900")
    browser = webdriver.Chrome(options=options)
    try:
        browser.set_window_size(1440, 900)
        yield browser
    finally:
        browser.quit()
