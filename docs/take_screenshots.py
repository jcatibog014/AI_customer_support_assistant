r"""Take the README's pictures (docs/screenshots/).

Start the app first, in its own window (--debug: templates are read fresh, and Try the demo
has no hourly limit), and let it run:

    cd C:\Users\USER\Documents\Workspace\AI_customer_support_assistant
    .venv\Scripts\flask --app penpal run --debug --port 5019

Then, in a second window (Playwright isn't in requirements.txt: borrow another project's):

    cd C:\Users\USER\Documents\Workspace\AI_customer_support_assistant
    ..\expense_tracker\.venv\Scripts\python docs\take_screenshots.py

Every picture is of a fresh demo (Try the demo), so it shows the Habi Home sample desk.
Each stage adds the pictures of its own pages here.

tests/test_readme.py checks that the README shows each picture in docs/screenshots/, and nothing else.
"""
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5019"
OUT = Path(__file__).parent / "screenshots"
DESKTOP = {"width": 1440, "height": 900}
PHONE = {"width": 390, "height": 844}


def shot(page, name, full=False):
    time.sleep(0.4)
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=full)
    print("saved", name)


def close_toasts(page):
    for close in page.locator("[data-toast-close]").all():
        if close.is_visible():
            close.click()


def go(page, path):
    page.goto(BASE + path)
    page.wait_for_load_state("networkidle")
    close_toasts(page)


def try_demo(page):
    go(page, "/login")
    page.click("button:has-text('Try the demo')")
    page.wait_for_load_state("networkidle")
    close_toasts(page)


def view_as(page, role):
    with page.expect_navigation():
        page.select_option(".view-as select", role)  # app.js sends the form at once
    page.wait_for_load_state("networkidle")
    close_toasts(page)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge")

        page = browser.new_page(viewport=DESKTOP, color_scheme="light")
        go(page, "/login")
        shot(page, "login")
        try_demo(page)
        go(page, "/home")
        shot(page, "home")
        view_as(page, "admin")
        go(page, "/settings/desk")
        shot(page, "settings-desk")
        go(page, "/settings/team")
        shot(page, "settings-team")
        page.close()

        dark = browser.new_page(viewport=DESKTOP, color_scheme="dark")
        try_demo(dark)
        go(dark, "/home")
        shot(dark, "home-dark")
        dark.close()

        phone = browser.new_page(viewport=PHONE, color_scheme="light", has_touch=True, is_mobile=True, device_scale_factor=2)
        try_demo(phone)
        go(phone, "/home")
        shot(phone, "phone-home")
        phone.close()
        browser.close()


if __name__ == "__main__":
    main()
