"""M6's definition of done, driven through a real browser.

DESIGN §6 row 6 asks a browser to do the work a person would: sign in as a dispatcher, see
VAN-087 red, acknowledge with a note, watch the note land in the feed; then a phone-sized
viewport starts a shift, arrives at a stop and captures a signature; the page must also offer
the map state as text, and axe must find nothing serious.

The server under test is the real application: the same `create_app` the API tests use, seeded
through its own HTTP surface, served by uvicorn on a loopback port. Nothing is mocked.
"""

from __future__ import annotations

import base64
import socket
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from .conftest import PASSWORDS, PEOPLE, import_master, payload, post

playwright_sync = pytest.importorskip("playwright.sync_api")
sync_playwright = playwright_sync.sync_playwright

AXE = Path(__file__).parent / "vendor" / "axe.min.js"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

WARM_READINGS = 21
STEP = timedelta(seconds=30)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _seed(client: TestClient, manager: dict[str, str]) -> None:
    """Eight real vans, then twenty-one readings at 41 °F: ten minutes above the line."""
    report = import_master(client, manager)
    assert report.status_code == 200, report.text
    start = datetime.now(UTC) - STEP * (WARM_READINGS - 1) - timedelta(seconds=5)
    for index in range(WARM_READINGS):
        at = (start + STEP * index).isoformat().replace("+00:00", "Z")
        accepted = post(
            client,
            payload(eventId=f"evt_ui_{index:03d}", tempCelsius=5.0, timestamp=at),
        )
        assert accepted.status_code in (200, 202), accepted.text


@pytest.fixture()
def base_url(app, client: TestClient, manager: dict[str, str]) -> Iterator[str]:
    _seed(client, manager)
    alerts = client.get("/api/v1/alerts", headers=manager).json()["alerts"]
    assert [row["state"] for row in alerts] == ["ALERT"], alerts

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if client.get("/healthz").status_code == 200:
                break
        except Exception:  # pragma: no cover - the thread is still binding
            pass
        time.sleep(0.05)
    try:
        yield url
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def _sign_in(page, url: str, who: str) -> None:
    page.goto(f"{url}/ui")
    page.fill("#email", PEOPLE[who][0])
    page.fill("#password", PASSWORDS[who])
    page.click("#login-submit")


def test_dispatcher_sees_red_acknowledges_and_the_feed_keeps_the_note(base_url: str) -> None:
    with sync_playwright() as play:
        browser = play.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        problems: list[str] = []
        def note_console(message: object) -> None:
            if getattr(message, "type", "") == "error":
                problems.append(str(getattr(message, "text", message)))

        page.on("console", note_console)
        _sign_in(page, base_url, "dispatcher")

        page.wait_for_selector("#banners .banner-alert", timeout=10_000)
        banner = page.inner_text("#banners .banner-alert")
        assert "VAN-087" in banner
        assert "41.0" in banner

        assert "alert" in page.inner_text("#fleet-table tbody tr.row-ALERT")
        text_map = page.inner_text("#map-text")
        assert "VAN-087" in text_map and "alert" in text_map.lower()

        page.click("#banners .banner-alert button")
        page.fill("#ack-note", "Called J. Carter; reefer restarted and holding 34 °F.")
        page.click("#ack-submit")
        page.wait_for_selector("#ack-dialog[open]", state="detached", timeout=10_000)
        page.wait_for_function(
            "document.querySelector('#alert-feed').textContent.includes('reefer restarted')",
            timeout=10_000,
        )
        assert "acknowledged" in page.inner_text("#alert-feed").lower()

        page.add_script_tag(path=str(AXE))
        findings = page.evaluate(
            """async () => {
              const result = await axe.run(document, {resultTypes: ['violations']});
              return result.violations.map(v => ({
                id: v.id, impact: v.impact, nodes: v.nodes.length,
                targets: v.nodes.map(n => n.target.join(' ')),
              }));
            }"""
        )
        serious = [finding for finding in findings if finding["impact"] in ("serious", "critical")]
        assert serious == [], serious
        assert problems == [], problems
        browser.close()


def test_a_phone_starts_a_shift_arrives_and_captures_a_signature(base_url: str) -> None:
    with sync_playwright() as play:
        browser = play.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True)
        _sign_in(page, base_url, "driver")

        page.wait_for_selector("#vehicle-id", timeout=10_000)
        page.fill("#vehicle-id", "VAN-087")
        page.fill("#pretrip-temp", "34.5")
        page.set_input_files(
            "#pretrip-photo",
            files=[{"name": "reefer.png", "mimeType": "image/png", "buffer": PNG}],
        )
        page.fill(
            "#route-stops",
            "Reston depot, 38.9586, -77.3570\nHerndon market, 38.9695, -77.3861",
        )
        page.click("#start-submit")

        page.wait_for_selector("text=I have arrived", timeout=10_000)
        page.click("text=I have arrived")
        page.wait_for_selector("canvas[aria-label^='Signature pad']", timeout=10_000)

        recipient = page.locator("input[aria-label='Recipient name']")
        recipient.fill("A. Whitcombe")
        canvas = page.locator("canvas[aria-label^='Signature pad']").first
        box = canvas.bounding_box()
        assert box is not None
        page.mouse.move(box["x"] + 20, box["y"] + 40)
        page.mouse.down()
        page.mouse.move(box["x"] + 120, box["y"] + 90, steps=8)
        page.mouse.move(box["x"] + 220, box["y"] + 50, steps=8)
        page.mouse.up()
        page.click("text=Save proof of delivery")

        page.wait_for_selector("text=Delivered to A. Whitcombe", timeout=10_000)
        assert page.locator("text=No stops").count() == 0
        browser.close()
