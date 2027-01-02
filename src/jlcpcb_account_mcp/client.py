# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Same-origin HTTP client that reuses the browser session you are logged in with.

Design choice: this project never sees your password, cookies or tokens. It talks
to *your own* Edge/Chrome through the DevTools Protocol (CDP) and runs ``fetch``
inside a jlcpcb.com tab, exactly as the website does. You must start the browser
with ``--remote-debugging-port`` using a dedicated profile (see README), because
whoever can reach that port controls the browser.

Safety rails (visible on purpose, so JLCPCB or anyone else can audit them):

* Only the read-only endpoints listed in ``ALLOWED_PATHS`` (plus the cart listing) can be called,
  and a single write endpoint (add to cart) exists, reachable only through ``write``.
* Each site of the JLC family has its own allow-list, a ``Site``: a client made for one site cannot call another.
* A file leaves this computer through ``upload`` only, towards the paths of ``Site.upload``. The callers ask the
  user first.
* Calls are serialised and throttled (``min_interval`` seconds apart).
"""

from __future__ import annotations

import base64
import json
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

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
_ORDER_CENTER = "/api/overseas-core-platform/orderCenter/"
ORDER_BATCHES_PATH = _ORDER_CENTER + "selectPersonBatch"  # POST: past orders, by payment
# Detail of one payment, with the links of the files. The site only answers to its own page, which signs the call with a key.
# This project does not imitate the signature: it opens the page and reads the answer that the page receives.
BATCH_ORDERS_PATH = _ORDER_CENTER + "selectPersonOrder"
CART_ADD_PATH = "/api/overseas-pcb-order/v1/smtComponentShopCart/addSmtComponentGoods"  # POST, writes!

# Read-only endpoints. Adding anything here must be a conscious decision.
ALLOWED_PATHS = frozenset({INVENTORY_PATH, CATALOG_PATH, CART_PAGE_PATH, SAVED_LIST_ITEMS_PATH, ORDER_BATCHES_PATH})
# Answers that may be read when a page of the site receives them. They are never called from here.
WATCHED_PATHS = frozenset({BATCH_ORDERS_PATH})
GET_PATHS = frozenset({CART_QUERY_PATH, SAVED_LISTS_PATH})
# Files of past orders: Gerber archive of a board; parts list and placement of an assembly.
FILE_PATHS = frozenset({"/file/download", "/file/smtFileDownload"})
MAX_FILE_BYTES = 50 * 1024 * 1024
# The ONLY endpoint that changes your account (adds lines to the parts cart; it never pays or
# orders). It is reachable through ``JlcClient.write`` only, so no read helper can hit it by accident.
WRITE_PATHS = frozenset({CART_ADD_PATH})


@dataclass(frozen=True)
class Site:
    """One website and everything this project may ask from it. A path that is absent is refused.

    ``post`` and ``get`` change nothing on the account; ``files`` are received, ``upload`` sends one file; ``watched``
    answers are only read while a page of the site receives them.
    """

    origin: str
    post: frozenset[str] = frozenset()
    get: frozenset[str] = frozenset()
    write: frozenset[str] = frozenset()
    upload: frozenset[str] = frozenset()
    files: frozenset[str] = frozenset()
    watched: frozenset[str] = frozenset()


JLCPCB = Site(BASE_ORIGIN, post=ALLOWED_PATHS, get=GET_PATHS, write=WRITE_PATHS, files=FILE_PATHS, watched=WATCHED_PATHS)


class JlcError(RuntimeError):
    """Base class for errors raised by this package."""


class NoJlcTab(JlcError):
    """No logged-in jlcpcb.com tab was found in the debugging browser."""


class JlcApiError(JlcError):
    """JLCPCB answered with a non-200 ``code`` (e.g. 101 = server error)."""


class _Session:
    """DevTools connection to one tab. Commands are sent one at a time, each waits for its answer."""

    def __init__(self, ws: Any) -> None:
        self._ws = ws
        self._last = 0

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 60) -> dict[str, Any]:
        """Send one DevTools command and return its ``result``. Events that arrive meanwhile are dropped."""
        self._last += 1
        self._ws.send(json.dumps({"id": self._last, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self._ws.recv(timeout=timeout))
            if message.get("id") == self._last:
                break
        if "error" in message:
            raise JlcError(f"{method}: {message['error'].get('message')}")
        result = message.get("result", {})
        if "exceptionDetails" in result:
            raise JlcError(result["exceptionDetails"].get("exception", {}).get("description", "JS error"))
        return result

    def answers(self, path: str, seconds: float) -> Iterator[Any]:
        """Yield ``data`` of each answer that the page receives from ``path``, during ``seconds`` at most.

        ``Network.enable`` must have been called before the page asks. Failed answers are left out: the page shows them.
        """
        end, urls, bodies = time.monotonic() + seconds, {}, set()
        while (left := end - time.monotonic()) > 0:
            try:
                message = json.loads(self._ws.recv(timeout=left))
            except TimeoutError:
                return
            event = message.get("params", {})
            if message.get("method") == "Network.requestWillBeSent":
                urls[event["requestId"]] = urlsplit(event["request"]["url"]).path
            elif message.get("method") == "Network.loadingFinished" and urls.get(event["requestId"]) == path:
                # Not ``call``: it would drop the events of the next answers.
                self._last += 1
                bodies.add(self._last)
                self._ws.send(json.dumps({"id": self._last, "method": "Network.getResponseBody",
                                          "params": {"requestId": event["requestId"]}}))
            elif message.get("id") in bodies:
                payload = json.loads(message.get("result", {}).get("body") or "{}")
                if payload.get("code") == 200:
                    yield payload.get("data") or {}

    def evaluate(self, expression: str, timeout: float = 60) -> Any:
        """Run a JavaScript expression in the tab, wait for its promise, return its value."""
        return self.call("Runtime.evaluate", {"expression": expression, "awaitPromise": True, "returnByValue": True},
                         timeout)["result"].get("value")


class _Recorder(_Session):
    """A tab in which the caller works as a person would, while the answers that the page receives are kept.

    For the pages that sign their own calls: this project does not imitate the signature, it reads what the page gets.
    Only the answers of ``watched`` are kept, given as host and path: ``cart.jlcpcb.com/api/...``.
    """

    def __init__(self, ws: Any, watched: frozenset[str]) -> None:
        super().__init__(ws)
        self._watched = watched
        self._open: dict[str, str] = {}
        self._ready: list[tuple[str, str]] = []  # address and request, in the order of arrival

    def _note(self, message: dict[str, Any]) -> None:
        """Keep the trace of one event of the network."""
        event = message.get("params", {})
        if message.get("method") == "Network.requestWillBeSent":
            url = urlsplit(event["request"]["url"])
            if url.netloc + url.path in self._watched:
                self._open[event["requestId"]] = url.netloc + url.path
        elif message.get("method") == "Network.loadingFinished" and event["requestId"] in self._open:
            self._ready.append((self._open.pop(event["requestId"]), event["requestId"]))

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 60) -> dict[str, Any]:
        """As in ``_Session``, but the events that arrive meanwhile are noted instead of dropped."""
        self._last += 1
        self._ws.send(json.dumps({"id": self._last, "method": method, "params": params or {}}))
        while (message := json.loads(self._ws.recv(timeout=timeout))).get("id") != self._last:
            self._note(message)
        if "error" in message:
            raise JlcError(f"{method}: {message['error'].get('message')}")
        result = message.get("result", {})
        if "exceptionDetails" in result:
            raise JlcError(result["exceptionDetails"].get("exception", {}).get("description", "JS error"))
        return result

    def pause(self, seconds: float) -> None:
        """Wait, and go on noting the answers."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                self._note(json.loads(self._ws.recv(timeout=left)))
            except TimeoutError:
                return

    def forget(self) -> None:
        """Drop the answers received so far, so that ``answer`` gives the result of the next action and not an older one."""
        self.pause(0.05)
        self._ready.clear()

    def answer(self, address: str, seconds: float, quiet: float = 0) -> Any:
        """Last answer received from ``address``, waiting ``seconds`` at most; ``None`` when there is none.

        ``quiet``: after an answer, wait this time for a newer one. A page that asks again after each change of a form
        gives a price for the old form first. Returns the whole answer, because the sites of the family do not agree on
        its shape.
        """
        found = self.answers_of(address, seconds, quiet)
        return found[-1] if found else None

    def answers_of(self, address: str, seconds: float, quiet: float = 0) -> list[Any]:
        """As ``answer``, but every answer in the order of arrival: a page may ask for a long list in several parts."""
        if address not in self._watched:
            raise ValueError(f"Endpoint not allowed (watched allow-list): {address}")
        end, requests = time.monotonic() + seconds, []
        while True:
            newer = [r for a, r in self._ready if a == address]
            if newer:
                requests += newer
                self._ready = [item for item in self._ready if item[0] != address]
                end = min(end, time.monotonic() + quiet) if quiet else time.monotonic()
            if time.monotonic() >= end:
                break
            self.pause(min(0.25, max(0.01, end - time.monotonic())))
        return [self._body(request) for request in requests]

    def _body(self, request: str) -> Any:
        """Content of one answer, which the browser gives as text or, for some types, in base64."""
        body = self.call("Network.getResponseBody", {"requestId": request})
        text = base64.b64decode(body["body"]).decode("utf-8") if body.get("base64Encoded") else body["body"]
        return json.loads(text)

    def choose_files(self, selector: str, files: list[Path]) -> None:
        """Give local files to a file box of the page. They leave this computer: the user must have agreed before."""
        box = self.call("Runtime.evaluate", {"expression": f"document.querySelector({json.dumps(selector)})"})["result"]
        if "objectId" not in box:
            raise JlcError(f"The page has no file box {selector}")
        self.call("DOM.setFileInputFiles", {"files": [str(f.resolve(strict=True)) for f in files], "objectId": box["objectId"]})


class JlcClient:
    """Calls the internal JSON API of one site from inside a logged-in browser tab of that site."""

    def __init__(self, port: int = 9222, min_interval: float = 0.8, site: Site = JLCPCB) -> None:
        self.port = port
        self.min_interval = min_interval
        self.site = site
        self._lock = threading.Lock()
        self._last_call = 0.0

    def _browser(self, path: str, method: str = "GET") -> Any:
        """Ask the browser itself, not a tab: list, open or close tabs."""
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/json/{path}", method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                text = r.read().decode("utf-8")
        except OSError as exc:
            raise NoJlcTab(
                f"Cannot reach the browser debugging port {self.port}. Start Edge/Chrome with "
                f"--remote-debugging-port={self.port} and a dedicated --user-data-dir."
            ) from exc
        return json.loads(text) if text[:1] in "[{" else text

    def _tab_ws_url(self) -> str:
        """Return the WebSocket URL of the first open tab of the site."""
        for tab in self._browser("list"):
            if tab.get("type") == "page" and tab.get("url", "").startswith(self.site.origin):
                return tab["webSocketDebuggerUrl"]
        raise NoJlcTab(f"Open {self.site.origin} in the debugging browser and log in, then retry.")

    @contextmanager
    def record(self) -> Iterator[_Recorder]:
        """Open an empty tab that notes the ``watched`` answers of the site, and close it at the end.

        The caller opens the page itself, once the tab is listening: the first answers would be lost otherwise.
        """
        with self._lock, self._tab("about:blank") as address, connect(address, max_size=None, open_timeout=5) as ws:
            session = _Recorder(ws, self.site.watched)
            session.call("Network.enable")
            session.call("Page.bringToFront")
            session.call("Emulation.setFocusEmulationEnabled", {"enabled": True})
            yield session

    @contextmanager
    def new_tab(self, path: str) -> Iterator[_Session]:
        """Open a page of the site in a tab of its own, in front, and close it at the end.

        For the few answers that only exist once the page has computed them. In front, because a browser stops the
        drawing loop of a hidden tab, and a page that computes in this loop then never ends.
        """
        page = quote(self.site.origin + path.lstrip("/"), safe=":/?&=")
        with self._tab(page) as address, connect(address, max_size=None, open_timeout=5) as ws:
            session = _Session(ws)
            session.call("Page.bringToFront")
            session.call("Emulation.setFocusEmulationEnabled", {"enabled": True})
            yield session

    @contextmanager
    def _tab(self, page: str) -> Iterator[str]:
        """Open a tab, give the address of its DevTools connection, and close this tab, never another one."""
        tab = self._browser("new?" + page, "PUT")
        try:
            yield tab["webSocketDebuggerUrl"]
        finally:
            self._browser(f"close/{tab['id']}")
            # The browser answers before the tab is gone. The next call would then choose a tab that is dying.
            for _ in range(20):
                if all(other["id"] != tab["id"] for other in self._browser("list")):
                    break
                time.sleep(0.1)

    def post(self, path: str, body: Any) -> Any:
        """POST ``body`` as JSON to a read-only ``path`` and return ``response["data"]``.

        Raises ``ValueError`` for a path outside the allow-list, ``NoJlcTab`` when
        the browser is not ready and ``JlcApiError`` for an API-level failure.
        """
        if path not in self.site.post:
            raise ValueError(f"Endpoint not allowed (read-only allow-list): {path}")
        return self._call("POST", path, body)

    def post_from(self, session: _Session, path: str, body: Any) -> Any:
        """As ``post``, but from a tab that the caller already holds, inside ``record`` for example."""
        if path not in self.site.post:
            raise ValueError(f"Endpoint not allowed (read-only allow-list): {path}")
        return self._unwrap(session.evaluate(self._fetch("POST", path, body)))

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET one of the read-only paths of the site and return ``response["data"]``."""
        if path not in self.site.get:
            raise ValueError(f"Endpoint not allowed for GET: {path}")
        # 100 is the API maximum ("pageSize cannot exceed 100"); the site itself asks for 5.
        paged = {"pageSize": 100} if path == CART_QUERY_PATH else {}
        query = urlencode({**paged, **(params or {}), "_t": int(time.time() * 1000)})
        return self._call("GET", f"{path}?{query}", None)

    def watch(self, page: str, path: str, wanted: Callable[[Any], bool], action: str, seconds: float = 40) -> Any:
        """Open ``page`` and return the first ``wanted`` answer that it receives from ``path``, or ``None``.

        ``action`` is a JavaScript expression run once, after the first answer when this one is not wanted: it asks the
        page for something else, as a click would. ``path`` is never called from here.
        """
        if path not in self.site.watched:
            raise ValueError(f"Endpoint not allowed (watched allow-list): {path}")
        with self._lock, self.new_tab(page) as session:
            # The tab may have asked before this line, so the page is loaded again under observation.
            session.call("Network.enable")
            session.call("Page.reload")
            # The page does not always ask by itself. Waiting longer than its usual loading time would help nobody.
            first = next(session.answers(path, min(12, seconds)), None)
            if first is not None and wanted(first):
                return first
            session.evaluate(action)
            return next((data for data in session.answers(path, seconds) if wanted(data)), None)

    def download(self, path: str, params: dict[str, Any]) -> bytes:
        """Receive one file of the account and return its content.

        Raises ``ValueError`` for a path outside the allow-list, for a refusal of the site and for a file over 50 MiB.
        The size is checked in the browser: a huge file must not travel through the DevTools connection first.
        """
        if path not in self.site.files:
            raise ValueError(f"Endpoint not allowed (files allow-list): {path}")
        # DevTools only carries text, hence the base64.
        js = ("(async()=>{const r=await fetch(%s,{credentials:'include'});if(!r.ok)return {error:'HTTP '+r.status};"
              "const b=await r.blob();if(b.size>%d)return {error:'file larger than the limit'};"
              "return await new Promise((done,fail)=>{const f=new FileReader();f.onerror=()=>fail(f.error);"
              "f.onload=()=>done({data:f.result.slice(f.result.indexOf(',')+1)});f.readAsDataURL(b)});})()"
              % (json.dumps(f"{path}?{urlencode(params)}"), MAX_FILE_BYTES))
        answer = self._in_tab(lambda session: session.evaluate(js, timeout=300))
        if "error" in answer:
            raise ValueError(answer["error"])
        return base64.b64decode(answer["data"])

    def write(self, path: str, body: dict[str, Any]) -> Any:
        """POST to a write endpoint. Callers must have the user's consent first."""
        if path not in self.site.write:
            raise ValueError(f"Endpoint not allowed (write allow-list): {path}")
        return self._call("POST", path, body)

    def upload(self, path: str, field: str, file: Path) -> Any:
        """Send one local file to an upload endpoint and return ``response["data"]``.

        The file leaves this computer: callers must have the user's consent first. The browser reads it from the
        disk by itself, so it must run on the same computer as this server.
        """
        if path not in self.site.upload:
            raise ValueError(f"Endpoint not allowed (upload allow-list): {path}")
        send = ("async function(path, field){const form=new FormData();form.append(field,this.files[0]);"
                "const r=await fetch(path,{method:'POST',credentials:'include',body:form});return await r.text();}")

        def run(session: _Session) -> str:
            # An input that is not in the page: the page and its own upload form see nothing.
            box = session.call("Runtime.evaluate", {
                "expression": "Object.assign(document.createElement('input'),{type:'file'})"})["result"]["objectId"]
            session.call("DOM.setFileInputFiles", {"files": [str(file.resolve(strict=True))], "objectId": box})
            return session.call("Runtime.callFunctionOn", {
                "functionDeclaration": send, "objectId": box, "arguments": [{"value": path}, {"value": field}],
                "awaitPromise": True, "returnByValue": True}, timeout=300)["result"]["value"]

        return self._unwrap(self._in_tab(run))

    def _call(self, method: str, path: str, body: Any) -> Any:
        """Run one same-origin ``fetch`` in the tab, serialised and throttled, and unwrap ``data``."""
        return self._unwrap(self._in_tab(lambda session: session.evaluate(self._fetch(method, path, body))))

    @staticmethod
    def _fetch(method: str, path: str, body: Any) -> str:
        """The JavaScript of one ``fetch`` that answers with the text received."""
        # ensure_ascii escapes non-ASCII (e.g. the ohm sign) so the JS literal is safe.
        options = {"method": method, "credentials": "include"}
        if body is not None:
            options.update(headers={"content-type": "application/json"}, body=json.dumps(body))
        return "(async()=>{const r=await fetch(%s,%s);return await r.text();})()" % (json.dumps(path), json.dumps(options))

    def _in_tab(self, action: Any) -> Any:
        """Run ``action(session)`` in the tab of the site, one at a time and not faster than ``min_interval``."""
        with self._lock:  # serialise + throttle: be gentle with JLCPCB's servers
            wait = self.min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            try:
                with connect(self._tab_ws_url(), max_size=None, open_timeout=5) as ws:
                    return action(_Session(ws))
            finally:
                self._last_call = time.monotonic()

    @staticmethod
    def _unwrap(text: str) -> Any:
        """Return ``data`` of an answer of the API, or raise what it reports."""
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:  # an HTML page: maintenance, or the session is over
            raise JlcApiError("The site did not answer with JSON. Log in again in the browser, then retry.") from exc
        if payload.get("code") != 200:
            raise JlcApiError(f"code={payload.get('code')} message={payload.get('msg') or payload.get('message')}")
        data = payload.get("data")
        return {} if data is None else data
