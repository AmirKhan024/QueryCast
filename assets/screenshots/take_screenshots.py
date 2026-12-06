"""Screenshots of the local web UI for the README (needs playwright + chromium).

    docker compose up -d --wait          # API at http://127.0.0.1:8000 with a champion model
    python assets/screenshots/take_screenshots.py [base_url]

Every number in the pictures comes from the running service (real EXPLAIN + model output).
"""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
OUT = Path(__file__).resolve().parent


def pick(page, title_start: str, scale: str | None = None) -> None:
    idx = page.evaluate(
        """t => [...document.querySelectorAll('#example option')]
                 .find(o => o.textContent.startsWith(t)).value""",
        title_start,
    )
    page.select_option("#example", idx)
    if scale:
        page.select_option("#scale", scale)


def predict(page) -> None:
    page.click("#go")
    page.wait_for_selector("#answer:not([hidden]), #error:not([hidden])", timeout=20000)
    page.wait_for_timeout(400)


def shot(page, name: str, full: bool = False, clip_to: str | None = None) -> None:
    path = OUT / f"{name}.png"
    if clip_to:
        page.locator(clip_to).screenshot(path=str(path))
    else:
        page.screenshot(path=str(path), full_page=full)
    print("saved", path.name)


with sync_playwright() as p:
    browser = p.chromium.launch()
    # bypass_csp: the live site's strict CSP (script-src 'self') blocks Playwright's own wait scripts.
    page = browser.new_page(
        viewport={"width": 1280, "height": 900}, device_scale_factor=1.25, bypass_csp=True
    )
    page.goto(BASE + "/")
    page.wait_for_function("document.querySelectorAll('#example option').length > 1")
    page.wait_for_timeout(500)
    shot(page, "01-home")

    pick(page, "Last 100 calls", "l")
    predict(page)
    shot(page, "02-fast-query", full=True)

    pick(page, "Daily active callers", "l")
    predict(page)
    shot(page, "03-slow-query", full=True)

    pick(page, "Dormant devices", "l")
    predict(page)
    page.click("#answer details summary")
    page.wait_for_timeout(300)
    shot(page, "04-risky-plan", full=True)

    pick(page, "Workload", "s")
    page.click("#advise")
    page.wait_for_selector(
        "#advice-answer:not([hidden]), #advice-error:not([hidden])", timeout=60000
    )
    page.wait_for_timeout(400)
    page.click("#advice-answer details summary")
    page.wait_for_timeout(300)
    shot(page, "05-index-advice", clip_to="#advice")

    page.goto(BASE + "/")
    page.wait_for_function("document.querySelectorAll('#example option').length > 1")
    pick(page, "Refused")
    predict(page)
    shot(page, "06-refused", clip_to="main")

    if BASE.startswith("https://"):  # the live server also serves the public Grafana dashboard
        tall = browser.new_page(viewport={"width": 1600, "height": 1300}, device_scale_factor=1)
        tall.goto(BASE + "/grafana/d/querycast?orgId=1&from=now-30m&to=now&kiosk")
        tall.wait_for_timeout(8000)  # let every panel query Prometheus and draw
        shot(tall, "07-grafana")
    browser.close()
