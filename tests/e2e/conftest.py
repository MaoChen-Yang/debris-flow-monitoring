"""Playwright fixtures for debris-flow console e2e tests."""
from __future__ import annotations

import functools
import http.server
import os
import socket
import threading
from pathlib import Path

import pytest

from helpers import TIMEZONE_ID

_REQUIRE_E2E = os.environ.get("DFM_REQUIRE_E2E") == "1"
try:
    from playwright.sync_api import sync_playwright
except ImportError as exc:
    if _REQUIRE_E2E:
        raise RuntimeError(
            "DFM_REQUIRE_E2E=1 is set, but playwright is not installed."
        ) from exc
    pytest.skip("playwright is not installed", allow_module_level=True)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        pass


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def static_server() -> str:
    port = _free_port()
    handler = functools.partial(_QuietHandler, directory=str(REPO_ROOT))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        try:
            yield b
        finally:
            b.close()


@pytest.fixture
def console_page(browser, static_server):
    """Provide an isolated page with external network blocked and error tracking."""
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, timezone_id=TIMEZONE_ID)
    ctx.set_default_timeout(10000)
    ctx.set_default_navigation_timeout(15000)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    def _route_external(route):
        url = route.request.url
        if url.startswith((static_server, "data:", "blob:", "about:")):
            route.continue_()
        else:
            route.abort()

    page.route("**/*", _route_external)
    page._test_errors = errors  # type: ignore[attr-defined]
    page._base_url = static_server  # type: ignore[attr-defined]
    try:
        yield page
    finally:
        ctx.close()
    assert not errors, f"Uncaught page errors: {errors}"
