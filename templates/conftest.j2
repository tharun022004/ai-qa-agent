import os
import pytest
from selenium import webdriver


@pytest.fixture
def driver():
    options = webdriver.ChromeOptions()
    headless = os.getenv("AI_QA_HEADLESS", "1").lower() not in {"0", "false", "no"}
    if headless:
        options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--window-size=1440,900")
    if not headless:
        options.add_argument("--window-position=40,40")
    browser = webdriver.Chrome(options=options)
    try:
        if headless:
            browser.set_window_size(1440, 900)
        else:
            browser.switch_to.window(browser.current_window_handle)
            browser.set_window_rect(x=40, y=40, width=1440, height=900)
        yield browser
    finally:
        try:
            if not headless:
                hold_seconds = max(
                    0.0,
                    float(os.getenv("AI_QA_DEMO_HOLD_SECONDS", "0")),
                )
                if hold_seconds:
                    browser.execute_async_script(
                        "const done = arguments[arguments.length - 1];"
                        "setTimeout(done, arguments[0] * 1000);",
                        hold_seconds,
                    )
        finally:
            browser.quit()
