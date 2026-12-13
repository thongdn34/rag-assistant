"""Fixtures: the real fictional ERP, a "hostile" variant of it, and a server standing for the outside world.

The ERP is loaded from `../erp` (mounted at `/erp` in the test image). The outside server counts every TCP
connection, so a test fails if the browser so much as opens one.
"""

import importlib.util
import os
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from driver import ErpConfig
from guard import parse_origin

USERNAME = "robot-account"
PASSWORD = "test-only-erp-password-42"

_ERP_FILE = Path(__file__).resolve().parents[2] / "erp" / "main.py"
_spec = importlib.util.spec_from_file_location("fake_erp", _ERP_FILE)
assert _spec and _spec.loader
erp = importlib.util.module_from_spec(_spec)
sys.modules["fake_erp"] = erp
_spec.loader.exec_module(erp)


class HostileHandler(erp.Handler):
    server: "HostileErp"

    def do_GET(self) -> None:  # noqa: N802
        redirect = self.server.redirects.get(("GET", urlsplit(self.path).path))
        if redirect:
            return self._send(redirect[0], "", {"Location": redirect[1]})
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        self.server.posts.append(urlsplit(self.path).path)
        redirect = self.server.redirects.get(("POST", urlsplit(self.path).path))
        if redirect:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            return self._send(redirect[0], "", {"Location": redirect[1]})
        super().do_POST()

    def _send(self, status: HTTPStatus, body: str, headers: dict[str, str] | None = None) -> None:
        if 'id="entry-form"' in body:
            body = self.server.mutate(body)
        super()._send(status, body, headers)


class HostileErp(erp.ErpServer):
    """The real ERP, plus redirects and page changes a test asks for."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), USERNAME, PASSWORD)
        self.RequestHandlerClass = HostileHandler
        self.redirects: dict[tuple[str, str], tuple[HTTPStatus, str]] = {}
        self.mutate: Callable[[str], str] = lambda body: body
        self.posts: list[str] = []

    def log_message(self, *args: Any) -> None:
        pass


class Outside(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _OutsideHandler)
        self.connections = 0

    def get_request(self) -> Any:
        self.connections += 1
        return super().get_request()


class _OutsideHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_GET

    def log_message(self, *args: Any) -> None:
        pass


def _serve(server: ThreadingHTTPServer) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


@dataclass
class World:
    erp: HostileErp
    outside: Outside

    @property
    def config(self) -> ErpConfig:
        origin = parse_origin(f"http://127.0.0.1:{self.erp.server_address[1]}")
        return ErpConfig(origin=origin, username=USERNAME, password=PASSWORD)

    @property
    def out(self) -> str:
        return f"http://127.0.0.1:{self.outside.server_address[1]}"

    @property
    def entries(self) -> list[Any]:
        return self.erp.store.entries


@pytest.fixture
def world() -> Iterator[World]:
    pair = World(HostileErp(), Outside())
    for server in (pair.erp, pair.outside):
        _serve(server)
    yield pair
    for server in (pair.erp, pair.outside):
        server.shutdown()
        server.server_close()


@pytest.fixture
async def chromium() -> None:
    """Skip the browser tests where no Chromium is installed (the test image requires it)."""
    try:
        async with async_playwright() as playwright:
            await (await playwright.chromium.launch()).close()
    except PlaywrightError:
        if os.environ.get("REQUIRE_CHROMIUM"):
            raise
        pytest.skip("Chromium is not installed here; run `make test-browser`")
