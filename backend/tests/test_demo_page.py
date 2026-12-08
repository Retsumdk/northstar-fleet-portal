"""M7's definition of done: the static demo, played in a real browser.

The demo is what a client opens from the delivery page, and it is the one artifact no
other test touched: `test_demo_engine.py` drives `engine.js` under Node and proves the
rule, but nothing loaded `index.html` in a DOM, so an unimported constant and three
wrong key names reached a commit that claimed the milestone done (QA round 1, 2026-12-08).

This module closes that hole. It serves `demo-site/` over loopback HTTP the way the
published page is served (the scenario is fetched, so `file://` would not be the same
thing), opens it in Chromium, and walks the primary flow the design promises: the board
fills, the clock runs past ten minutes above 38 °F, VAN-087 reaches ALERT, a dispatcher
acknowledges it with a note, the note lands in the feed as a new event, and the CSV
export hands back the record. Any uncaught page error fails the test.
"""

from __future__ import annotations

import functools
import http.server
import socket
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")
sync_playwright = playwright_sync.sync_playwright

DEMO = Path(__file__).resolve().parents[2] / "demo-site"
NOTE = "Reefer reset at the Bayview stop; product checked and released"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture()
def demo_origin() -> Iterator[str]:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(DEMO))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", _free_port()), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_demo_page_plays_the_alert_to_a_csv(demo_origin: str) -> None:
    errors: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(f"{demo_origin}/index.html", wait_until="load")
            page.wait_for_function("document.querySelectorAll('#fleet tbody tr').length === 8")

            rows = page.locator("#fleet tbody tr")
            assert rows.count() == 8, f"expected 8 vans on the board, saw {rows.count()}"

            # The page starts playing; stop it so the steps below are deterministic.
            if page.get_attribute("#play", "aria-pressed") == "true":
                page.click("#play")

            lead = rows.filter(has_text="VAN-087")
            assert lead.count() == 1

            for _ in range(40):
                if "ALERT" in lead.inner_text():
                    break
                page.click("#step")
            alert_text = lead.inner_text()
            assert "ALERT" in alert_text, f"VAN-087 never reached ALERT: {alert_text!r}"
            assert "VAN-087" in page.inner_text("#banner"), page.inner_text("#banner")

            # Acknowledge the van whose row was clicked, not whichever alert sorts first.
            lead.locator("button", has_text="Acknowledge & log note").click()
            assert "VAN-087" in page.inner_text("#ack-for")
            page.fill("#ack-note", NOTE)

            page.locator("#ack-form button[value='ack']").click()

            assert "Acknowledged" in lead.inner_text()
            feed = page.inner_text("#feed")
            assert "VAN-087" in feed and "acknowledged by a dispatcher" in feed, feed
            assert NOTE in feed, feed
            assert "Acknowledged" in page.inner_text("#banner"), page.inner_text("#banner")
            assert page.is_enabled("#export")
            with page.expect_download() as download_info:
                page.click("#export")
            download = download_info.value
            assert download.suggested_filename == "VAN-087-cold-chain-record.csv"

            path = download.path()
            assert path is not None
            csv_text = Path(path).read_text(encoding="utf-8")
            assert "vehicle,recorded_at_utc,temp_c,temp_f,state,event" in csv_text
            assert "VAN-087" in csv_text and "acknowledged" in csv_text
            assert NOTE in csv_text
        finally:
            browser.close()
    assert errors == [], f"the page raised uncaught errors: {errors}"
