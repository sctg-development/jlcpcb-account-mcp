"""Same-origin HTTP client that reuses the browser session you are logged in with.

Design choice: this project never sees your password, cookies or tokens. It talks
to *your own* Edge/Chrome through the DevTools Protocol (CDP) and runs ``fetch``
inside a jlcpcb.com tab, exactly as the website does. You must start the browser
with ``--remote-debugging-port`` using a dedicated profile (see README), because
whoever can reach that port controls the browser.

Safety rails (visible on purpose, so JLCPCB or anyone else can audit them):

* Only the read-only endpoints listed in ``ALLOWED_PATHS`` (plus the cart listing) can be called,
  and a single write endpoint (add to cart) exists, reachable only through ``write``.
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

CART_QUERY_PATH = "/api/overseas-pcb-order/v1/smtComponentShopCart/querySmtCartGoods"  # GET
_ORDER_PLATFORM = "/api/overseas-smt-component-order-platform/v1/overseasSmtComponentOrder/smtComponentShopCart/"
# Paged cart listing used by the website's Parts Cart page (20 per page, no 100-line ceiling).
CART_PAGE_PATH = _ORDER_PLATFORM + "querySmtComponentCartGoods"  # POST
SAVED_LISTS_PATH = _ORDER_PLATFORM + "selectCustomerCollectList"  # GET: names of "My Saved Lists"
SAVED_LIST_ITEMS_PATH = _ORDER_PLATFORM + "selectCollectList"  # POST: items of one or all lists
CART_ADD_PATH = "/api/overseas-pcb-order/v1/smtComponentShopCart/addSmtComponentGoods"  # POST, writes!

# Read-only endpoints. Adding anything here must be a conscious decision.
ALLOWED_PATHS = frozenset({INVENTORY_PATH, CATALOG_PATH, CART_PAGE_PATH, SAVED_LIST_ITEMS_PATH})
GET_PATHS = frozenset({CART_QUERY_PATH, SAVED_LISTS_PATH})
# The ONLY endpoint that changes your account (adds lines to the parts cart; it never pays or
# orders). It is reachable through ``JlcClient.write`` only, so no read helper can hit it by accident.
WRITE_PATHS = frozenset({CART_ADD_PATH})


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
        """POST ``body`` as JSON to a read-only ``path`` and return ``response["data"]``.

        Raises ``ValueError`` for a path outside the allow-list, ``NoJlcTab`` when
        the browser is not ready and ``JlcApiError`` for an API-level failure.
        """
        if path not in ALLOWED_PATHS:
            raise ValueError(f"Endpoint not allowed (read-only allow-list): {path}")
        return self._call("POST", path, body)

    def get(self, path: str) -> Any:
        """GET one of the read-only ``GET_PATHS`` and return ``response["data"]``."""
        if path not in GET_PATHS:
            raise ValueError(f"Endpoint not allowed for GET: {path}")
        # 100 is the API maximum ("pageSize cannot exceed 100"); the site itself asks for 5.
        query = f"pageSize=100&_t={int(time.time() * 1000)}" if path == CART_QUERY_PATH else f"_t={int(time.time() * 1000)}"
        return self._call("GET", f"{path}?{query}", None)

    def write(self, path: str, body: dict[str, Any]) -> Any:
        """POST to a write endpoint (``WRITE_PATHS``). Callers must have the user's consent first."""
        if path not in WRITE_PATHS:
            raise ValueError(f"Endpoint not allowed (write allow-list): {path}")
        return self._call("POST", path, body)

    def _call(self, method: str, path: str, body: dict[str, Any] | None) -> Any:
        """Run one same-origin ``fetch`` in the tab, serialised and throttled, and unwrap ``data``."""
        # ensure_ascii escapes non-ASCII (e.g. the ohm sign) so the JS literal is safe.
        options = {"method": method, "credentials": "include"}
        if body is not None:
            options.update(headers={"content-type": "application/json"}, body=json.dumps(body))
        js = ("(async()=>{const r=await fetch(%s,%s);return await r.text();})()"
              % (json.dumps(path), json.dumps(options)))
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
        data = payload.get("data")
        return {} if data is None else data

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
