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
    """A full shot makes the window as tall as the page, so the fixed sidebar reaches the bottom."""
    time.sleep(0.4)
    size = page.viewport_size
    if full:
        page.set_viewport_size({"width": size["width"],
                                "height": max(size["height"], page.evaluate("document.documentElement.scrollHeight"))})
        time.sleep(0.2)
    page.screenshot(path=str(OUT / f"{name}.png"))
    page.set_viewport_size(size)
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


def open_article(page, title):
    go(page, "/articles")
    page.click(f".article-table a:has-text('{title}')")
    page.wait_for_load_state("networkidle")


def open_ticket(page, subject):
    page.click(f".ticket-row a:has-text('{subject}')")
    page.wait_for_load_state("networkidle")
    close_toasts(page)


def wait_for_evals(page):
    """The demo's sample eval runs go on in the background for a few seconds after Try the demo."""
    for _ in range(60):
        go(page, "/lab/evals")
        if page.locator("text=Agrees on").count():
            return
        time.sleep(0.5)
    raise SystemExit("The demo's eval runs didn't finish.")


def open_run(page, newest=True):
    go(page, "/lab/evals")
    page.locator(".eval-table a.row-title[href*='/runs/']").nth(0 if newest else 1).click()
    page.wait_for_load_state("networkidle")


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
        # Help articles: the list, one with changes not published yet, and the editor.
        go(page, "/articles")
        shot(page, "articles")
        open_article(page, "Gift Wrapping and Messages")
        shot(page, "article")
        page.click(".head-actions a:has-text('Edit')")
        page.wait_for_load_state("networkidle")
        shot(page, "article-edit")
        # The public Help Center: the front page, an article, a search.
        go(page, "/help")
        shot(page, "help-center")
        go(page, "/help/a/our-return-policy")
        shot(page, "help-article")
        go(page, "/help/search?q=How+long+does+a+GCash+refund+take%3F")
        shot(page, "help-search")
        # Find Passages: the example search with every score, and a question no article answers.
        go(page, "/lab/passages")
        shot(page, "find-passages")
        go(page, "/lab/passages?q=Do+you+have+a+store+in+Cebu%3F&mode=hybrid&k=3")
        shot(page, "find-passages-weak")
        # The Inbox, a ticket (with a note for the team), a customer, and what the customer sees.
        go(page, "/inbox")
        shot(page, "inbox")
        open_ticket(page, "WHERE IS MY ORDER??")
        shot(page, "ticket")
        # Pen Pal's draft with its timeline open, a ticket not drafted yet, and the tools.
        go(page, "/inbox")
        open_ticket(page, "Returning the rattan chair")
        page.click(".timeline summary")
        shot(page, "draft", full=True)
        go(page, "/inbox")
        open_ticket(page, "Follow up: HH-10458")
        shot(page, "ticket-undrafted")
        go(page, "/lab/tools")
        shot(page, "lab-tools", full=True)
        # Languages: a Filipino ticket, with its message and Pen Pal's draft shown in English.
        go(page, "/inbox")
        open_ticket(page, "Paano labhan ang inabel?")
        page.click("#draft button:has-text('Show in English')")
        page.wait_for_load_state("networkidle")
        close_toasts(page)
        shot(page, "ticket-english", full=True)
        # Replay and Compare: the replays, and one compared with the ticket's draft.
        go(page, "/lab/replays")
        shot(page, "replays")
        page.click("a.row-title:has-text('Can I pay in installments?')")
        page.wait_for_load_state("networkidle")
        shot(page, "replay-compare", full=True)
        # The Review queue, a reply sent with a person's changes, and a rejected draft.
        go(page, "/review")
        shot(page, "review")
        go(page, "/inbox?status=all")
        open_ticket(page, "Can I pay in installments?")
        page.locator("#draft").scroll_into_view_if_needed()
        shot(page, "draft-edited")
        go(page, "/inbox")
        open_ticket(page, "Do you have a store in Cebu?")
        shot(page, "draft-rejected")
        # Evaluation: the test sets, runs and the judge's agreement; one run's cases; two runs compared.
        wait_for_evals(page)
        shot(page, "evals")
        open_run(page)
        shot(page, "eval-run")
        page.locator(".eval-result.is-fail details").first.evaluate("e => e.open = true")
        page.locator(".eval-result.is-fail").first.scroll_into_view_if_needed()
        page.evaluate("window.scrollBy(0, -24)")
        shot(page, "eval-case")
        go(page, "/lab/evals/compare")
        shot(page, "eval-compare", full=True)
        # Insights: how people decided on the drafts, and the questions no article answers.
        go(page, "/insights")
        shot(page, "insights", full=True)
        go(page, "/insights/gaps")
        shot(page, "insights-gaps", full=True)
        go(page, "/customers")
        page.click("a.row-title:has-text('Ana Villanueva')")
        page.wait_for_load_state("networkidle")
        shot(page, "customer", full=True)
        go(page, "/contact")
        shot(page, "contact")
        go(page, "/inbox?status=closed")
        open_ticket(page, "Do you ship to Batanes?")
        go(page, page.get_attribute("a:has-text('See what the customer sees')", "href").replace(BASE, ""))
        shot(page, "ticket-link")
        # Email and Ticket Tock: Check mail and Sync now bring in the sample messages.
        go(page, "/inbox")
        page.click("button:has-text('Check mail')")
        page.wait_for_load_state("networkidle")
        close_toasts(page)
        page.click("button:has-text('Sync Ticket Tock')")
        page.wait_for_load_state("networkidle")
        close_toasts(page)
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")   # the tickets just brought in
        shot(page, "inbox-synced")
        go(page, "/home")
        view_as(page, "admin")
        go(page, "/settings/desk")
        shot(page, "settings-desk")
        go(page, "/settings/team")
        shot(page, "settings-team")
        go(page, "/settings/connections")
        shot(page, "settings-connections")
        page.close()

        dark = browser.new_page(viewport=DESKTOP, color_scheme="dark")
        try_demo(dark)
        go(dark, "/home")
        shot(dark, "home-dark")
        go(dark, "/help/a/our-return-policy")
        shot(dark, "help-article-dark")
        go(dark, "/inbox")
        open_ticket(dark, "WHERE IS MY ORDER??")
        shot(dark, "ticket-dark")
        go(dark, "/insights")
        shot(dark, "insights-dark")
        dark.close()

        phone = browser.new_page(viewport=PHONE, color_scheme="light", has_touch=True, is_mobile=True, device_scale_factor=2)
        try_demo(phone)
        go(phone, "/home")
        shot(phone, "phone-home")
        go(phone, "/help")
        shot(phone, "phone-help-center")
        go(phone, "/articles")
        shot(phone, "phone-articles")
        go(phone, "/review")
        shot(phone, "phone-review")
        go(phone, "/inbox")
        shot(phone, "phone-inbox")
        open_ticket(phone, "Charged twice on GCash")
        shot(phone, "phone-ticket")
        go(phone, "/inbox")
        open_ticket(phone, "Returning the rattan chair")
        phone.locator(".draft-card").scroll_into_view_if_needed()
        phone.evaluate("window.scrollBy(0, -84)")  # below the phone's top bar
        shot(phone, "phone-draft")
        go(phone, "/lab/passages")
        phone.locator(".passage-list").scroll_into_view_if_needed()
        phone.evaluate("window.scrollBy(0, -84)")  # below the phone's top bar
        shot(phone, "phone-find-passages")
        go(phone, "/lab/replays")
        phone.click("a.row-title:has-text('Can I pay in installments?')")
        phone.wait_for_load_state("networkidle")
        phone.locator(".replay-tables").evaluate("tables => tables.scrollIntoView()")
        phone.evaluate("window.scrollBy(0, -84)")  # below the phone's top bar
        shot(phone, "phone-replay")
        wait_for_evals(phone)
        open_run(phone)
        shot(phone, "phone-eval-run")
        go(phone, "/insights")
        phone.locator(".insights-card").first.evaluate("card => card.scrollIntoView()")   # the chart at the top
        phone.evaluate("window.scrollBy(0, -84)")  # below the phone's top bar
        shot(phone, "phone-insights")
        phone.close()
        browser.close()


if __name__ == "__main__":
    main()
