"""Same-origin HTTP client that reuses the browser session you are logged in with.

Design choice: this project never sees your password, cookies or tokens. It talks
to *your own* Edge/Chrome through the DevTools Protocol (CDP) and runs ``fetch``
inside a jlcpcb.com tab, exactly as the website does. You must start the browser
with ``--remote-debugging-port`` using a dedicated profile (see README), because
whoever can reach that port controls the browser.

Safety rails (visible on purpose, so JLCPCB or anyone else can audit them):

* Only the read-only endpoints listed in ``ALLOWED_PATHS`` can be called.
* Calls are serialised and throttled (``min_interval`` seconds apart).
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Any

from websockets.sync.client import connect

BASE_ORIGIN = "https://jlcpcb.com/"

INVENTORY_PATH = ("/api/overseas-smt-component-order-platform/v1/overseasSmtComponentOrder/"
                  "myLibrary/selectPresaleComponentStockPage")
CATALOG_PATH = "/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList/v2"

# Read-only endpoints only. Adding anything here must be a conscious decision.
ALLOWED_PATHS = frozenset({INVENTORY_PATH, CATALOG_PATH})


class JlcError(RuntimeError):
    """Base class for errors raised by this package."""


class NoJlcTab(JlcError):
    """No logged-in jlcpcb.com tab was found in the debugging browser."""


class JlcApiError(JlcError):
    """JLCPCB answered with a non-200 ``code`` (e.g. 101 = server error)."""


class JlcClient:
    """Calls JLCPCB's internal JSON API from inside a logged-in browser tab."""

    def __init__(self, port: int = 9222, min_interval: float = 0.8) -> None:
        self.port = port
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._last_call = 0.0

    def _tab_ws_url(self) -> str:
        """Return the WebSocket URL of the first open jlcpcb.com tab."""
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list", timeout=5) as r:
                tabs = json.loads(r.read().decode("utf-8"))
        except OSError as exc:
            raise NoJlcTab(
                f"Cannot reach the browser debugging port {self.port}. Start Edge/Chrome with "
                f"--remote-debugging-port={self.port} and a dedicated --user-data-dir."
            ) from exc
        for tab in tabs:
            if tab.get("type") == "page" and tab.get("url", "").startswith(BASE_ORIGIN):
                return tab["webSocketDebuggerUrl"]
        raise NoJlcTab("Open https://jlcpcb.com in the debugging browser and log in, then retry.")

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST ``body`` as JSON to an allowed ``path`` and return ``response["data"]``.

        Raises ``ValueError`` for a path outside the allow-list, ``NoJlcTab`` when
        the browser is not ready and ``JlcApiError`` for an API-level failure.
        """
        if path not in ALLOWED_PATHS:
            raise ValueError(f"Endpoint not allowed (read-only allow-list): {path}")
        # ensure_ascii escapes non-ASCII (e.g. the ohm sign) so the JS literal is safe.
        js = (
            "(async()=>{const r=await fetch(%s,{method:'POST',credentials:'include',"
            "headers:{'content-type':'application/json'},body:%s});return await r.text();})()"
            % (json.dumps(path), json.dumps(json.dumps(body)))
        )
        with self._lock:  # serialise + throttle: be gentle with JLCPCB's servers
            wait = self.min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            try:
                text = self._evaluate(js)
            finally:
                self._last_call = time.monotonic()
        payload = json.loads(text)
        if payload.get("code") != 200:
            raise JlcApiError(f"code={payload.get('code')} message={payload.get('msg') or payload.get('message')}")
        return payload.get("data") or {}

    def _evaluate(self, expression: str) -> str:
        """Run ``expression`` (an async JS expression) in the tab and return its string value."""
        request = {"id": 1, "method": "Runtime.evaluate",
                   "params": {"expression": expression, "awaitPromise": True, "returnByValue": True}}
        with connect(self._tab_ws_url(), max_size=None, open_timeout=5) as ws:
            ws.send(json.dumps(request))
            while True:
                message = json.loads(ws.recv(timeout=60))
                if message.get("id") == 1:
                    break
        result = message.get("result", {})
        if "exceptionDetails" in result:
            raise JlcError(result["exceptionDetails"].get("exception", {}).get("description", "JS error"))
        return result["result"]["value"]
