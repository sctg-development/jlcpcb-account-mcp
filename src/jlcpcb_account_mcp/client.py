"""Same-origin HTTP client that reuses the browser session you are logged in with.

Design choice: this project never sees your password, cookies or tokens. It talks
to *your own* Edge/Chrome through the DevTools Protocol (CDP) and runs ``fetch``
inside a jlcpcb.com tab, exactly as the website does. You must start the browser
with ``--remote-debugging-port`` using a dedicated profile (see README), because
whoever can reach that port controls the browser.

Safety rails (visible on purpose, so JLCPCB or anyone else can audit them):

* Reads go through ``post`` / ``get`` and can only reach the paths of ``ALLOWED_PATHS`` / ``GET_PATHS``.
* Writes are split in doors that cannot open one another: ``write`` (add to the parts cart, nothing else),
  ``project_write`` (create or change a project, attach files), ``delete_project`` (the only code that can
  send the deletion flag) and ``upload_bytes`` (file content, to the address JLCPCB has just given).
* ``dfm_copy`` copies a file of a project to jlcdfm.com, JLCPCB's analysis tool; ``dfm_site`` reads the result
  in a tab of its own, closed afterwards. Only the four calls of ``DfmSite`` can be sent there.
* No checkout, order, payment, invitation or member endpoint exists in this package.
* A write whose answer is lost raises ``UnknownOutcome`` and is never sent again by this package: the
  caller reads the account to learn what happened, because repeating it could create a duplicate.
* Calls are serialised and throttled (``min_interval`` seconds apart).
"""

from __future__ import annotations

import base64
import json
import threading
import time
import urllib.request
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlencode, urlsplit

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
# POST, writes! The buttons of the website use this address. The former one, under overseas-pcb-order, now answers 403.
CART_ADD_PATH = _ORDER_PLATFORM + "addSmtComponentGoods"

# Projects (user-center/projects). Paths and bodies were read in the website's own code:
# see docs/jlcpcb-internal-api.md, section 6, which says what is proven and what is not.
_CORE = "/api/overseas-core-platform"
PROJECT_LIST_PATH = _CORE + "/projectManage/listProjects"
PROJECT_FILES_PATH = _CORE + "/projectFile/projectFilePageList"
PROJECT_CREATE_PATH = _CORE + "/projectManage/createProject"
PROJECT_MODIFY_PATH = _CORE + "/projectManage/modifyProject"
PROJECT_STATUS_PATH = _CORE + "/projectManage/updateProjectStatus"  # archives, but also deletes!
FILE_URL_PATH = _CORE + "/fileOperation/getUploadFileUrl"  # reserves a file and gives its upload address
FILE_DONE_PATH = _CORE + "/fileOperation/updateFileUploadSucceed"
FILE_CHECK_PATH = _CORE + "/fileOperation/checkOrReUploadBomCplFile"
PROJECT_FILE_ADD_PATH = _CORE + "/projectFile/uploadProjectFile"  # attaches an uploaded file to a project
# A GET, yet it starts work on the server: it is treated as a write.
PROJECT_ANALYSE_PATH = _CORE + "/projectFile/noticeDFMAnalyze"

# The "Components" tab of a project: two lists that the website does NOT fill from an attached BOM or CPL.
PROJECT_PARTS_PATH = _CORE + "/componentParts/listComponentParts"
PROJECT_PARTS_ADD_PATH = _CORE + "/componentParts/batchAddComponentParts"
OTHER_PARTS_PATH = _CORE + "/otherParts/listOtherParts"
OTHER_PARTS_ADD_PATH = _CORE + "/otherParts/addOtherParts"

# BOM attached to a Gerber file, as JLCPCB matched it, with the quantities it needs for a number of boards. GET.
PROJECT_BOM_PATH = _CORE + "/projectFile/listSmtGoodsDetail"

# Analysis of a Gerber file (docs, section 7). The first two are called on jlcpcb.com, the others on jlcdfm.com, a
# second site of JLCPCB that shares the login. The copy is a GET that creates a record: it is treated as a write.
DFM_ORIGIN = "https://jlcdfm.com/"
DFM_COPY_PATH = "/api/overseas-pcb-order/v1/gerberView/copyToDfmByFileAccessId"
DFM_COPY_STATUS_PATH = _CORE + "/gerberView/getParseStatus"
_DFM = "/api/overseas-dfm-service"
DFM_START_PATH = _DFM + "/pcbDfm/parseDfm"
DFM_STATUS_PATH = _DFM + "/pcbDfm/getParseStatus"
DFM_FILES_PATH = _DFM + "/pcbDfm/getDfmFile"
DFM_DOWNLOAD_PATH = _DFM + "/file/downloadByFileAccessId"

# Read-only endpoints. Adding anything here must be a conscious decision.
ALLOWED_PATHS = frozenset({INVENTORY_PATH, CATALOG_PATH, CART_PAGE_PATH, SAVED_LIST_ITEMS_PATH,
                           PROJECT_LIST_PATH, PROJECT_FILES_PATH, PROJECT_PARTS_PATH, OTHER_PARTS_PATH})
GET_PATHS = frozenset({CART_QUERY_PATH, SAVED_LISTS_PATH, PROJECT_BOM_PATH})
# The only cart endpoint that changes your account (it adds lines; it never pays or orders).
# It is reachable through ``JlcClient.write`` only, so no read helper can hit it by accident.
WRITE_PATHS = frozenset({CART_ADD_PATH})
# Endpoints that change your projects, kept apart so that a cart tool cannot reach them and conversely.
PROJECT_WRITE_PATHS = frozenset({PROJECT_CREATE_PATH, PROJECT_MODIFY_PATH, PROJECT_STATUS_PATH, FILE_URL_PATH,
                                 FILE_DONE_PATH, FILE_CHECK_PATH, PROJECT_FILE_ADD_PATH, PROJECT_ANALYSE_PATH,
                                 PROJECT_PARTS_ADD_PATH, OTHER_PARTS_ADD_PATH})

# Where file contents may go: the site itself, or the object storage it uses (it calls it "OSS", and its
# datasheets come from there). The real host was not observed: if it differs, the upload stops with its
# name, before any byte is sent, and it can then be added here knowingly.
STORAGE_DOMAINS = ("jlcpcb.com", "aliyuncs.com")

# Bytes sent to the browser per message. 3 MiB (4 MiB once in base64) keeps each message far below
# the limits of the DevTools socket, and is a multiple of 3 so that no chunk needs base64 padding.
UPLOAD_CHUNK = 3 * 1024 * 1024
# Slowest upload accepted (bytes per second), only used to size the timeout: about 0.4 Mbit/s.
SLOWEST_UPLOAD = 50_000


class JlcError(RuntimeError):
    """Base class for errors raised by this package."""


class NoJlcTab(JlcError):
    """No logged-in jlcpcb.com tab was found in the debugging browser."""


class JlcApiError(JlcError):
    """JLCPCB answered with a non-200 ``code`` (e.g. 101 = server error).

    ``code`` keeps the number, because some of them have a precise meaning (e.g. 4003 for a BOM with several
    worksheets); it is ``None`` when the refusal did not come from the JSON API.
    """

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class UnknownOutcome(JlcError):
    """A write was sent but its answer was lost: it may or may not have been done.

    Never send the call again on this error. Read the account instead.
    """


class JlcClient:
    """Calls JLCPCB's internal JSON API from inside a logged-in browser tab."""

    def __init__(self, port: int = 9222, min_interval: float = 0.8) -> None:
        self.port = port
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._last_call = 0.0
        self._request_id = 0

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

    def get(self, path: str, query: dict[str, Any] | None = None) -> Any:
        """GET one of the read-only ``GET_PATHS``, with its ``query`` if it takes one; return ``response["data"]``."""
        if path not in GET_PATHS:
            raise ValueError(f"Endpoint not allowed for GET: {path}")
        # 100 is the API maximum ("pageSize cannot exceed 100"); the site itself asks for 5.
        fixed = {"pageSize": 100} if path == CART_QUERY_PATH else {}
        return self._call("GET", f"{path}?{urlencode({**fixed, **(query or {}), '_t': int(time.time() * 1000)})}", None)

    def write(self, path: str, body: dict[str, Any]) -> Any:
        """POST to a write endpoint (``WRITE_PATHS``). Callers must have the user's consent first."""
        if path not in WRITE_PATHS:
            raise ValueError(f"Endpoint not allowed (write allow-list): {path}")
        return self._call("POST", path, body)

    def project_write(self, path: str, body: dict[str, Any] | None = None, *,
                      form: dict[str, str] | None = None, query: dict[str, str] | None = None) -> Any:
        """Call one of ``PROJECT_WRITE_PATHS``. Callers must have the user's consent first.

        Give ``body`` (sent as JSON), ``form`` (sent as multipart form data, which the file endpoints
        expect) or ``query`` (sent as a GET), as the website does for that path. Raises ``JlcApiError``
        when JLCPCB refuses and ``UnknownOutcome`` when the answer is lost.
        """
        if path not in PROJECT_WRITE_PATHS:
            raise ValueError(f"Endpoint not allowed (project write allow-list): {path}")
        # The endpoint that archives a project also deletes it when this flag is present.
        if "deletedFlag" in (body or {}):
            raise ValueError("A deletion must go through delete_project")
        if query is not None:
            return self._call_once("GET", f"{path}?{urlencode(query)}", None)
        return self._call_once("POST", path, body, form)

    def delete_project(self, project_id: str) -> Any:
        """Delete ONE project for good, by its id. Callers must have shown its content to the user first.

        This is the only place of the package that sends the deletion flag.
        """
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("A project id is required")
        return self._call_once("POST", PROJECT_STATUS_PATH, {"deletedFlag": True, "projectBizKey": project_id})

    def dfm_copy(self, file_access_id: str) -> str:
        """Copy ONE file of a project to jlcdfm.com and return the number of the copy (its record).

        The user must have agreed. Nothing is deleted or replaced: each call makes one more copy, which this
        package cannot remove, so a report is read again with the same record.
        """
        return str(self._call_once("GET", f"{DFM_COPY_PATH}?{urlencode({'fileAccessId': _number(file_access_id)})}", None))

    def dfm_copy_status(self, record_id: str) -> int:
        """Progress of the copy: 1 = working, 2 = ready, 3 = the file could not be read."""
        return self._call("GET", f"{DFM_COPY_STATUS_PATH}?{urlencode({'dfmRecordKeyId': _number(record_id)})}", None)

    @contextmanager
    def dfm_site(self) -> Iterator[DfmSite]:
        """Open jlcdfm.com in a background tab, and close THIS tab at the end, whatever happens.

        A page of jlcpcb.com may not call that other site. The tabs of the user are not touched: navigating one
        of them could lose what they were doing.
        """
        tab_id = self._open_tab(DFM_ORIGIN)
        url = f"ws://127.0.0.1:{self.port}/devtools/page/{tab_id}"
        try:
            self._wait_loaded(url)
            yield DfmSite(self, url)
        finally:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/close/{tab_id}", timeout=5).close()
            except OSError:  # the user closed it, or the browser: there is nothing left to close
                pass

    def _open_tab(self, address: str) -> str:
        """Open ``address`` behind the present tab and return the id of the new tab."""
        self._tab_ws_url()  # same clear message as everywhere when the browser is absent or nobody logged in
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=5) as r:
            browser = json.loads(r.read().decode("utf-8"))["webSocketDebuggerUrl"]
        with connect(browser, max_size=None, open_timeout=5) as ws:
            ws.send(json.dumps({"id": 1, "method": "Target.createTarget", "params": {"url": address, "background": True}}))
            while True:
                message = json.loads(ws.recv(timeout=10))
                if message.get("id") == 1:
                    break
        if "result" not in message:
            raise JlcError(f"The browser refused to open a tab: {message.get('error')}")
        return message["result"]["targetId"]

    def _wait_loaded(self, tab: str, seconds: float = 40) -> None:
        """Wait until the page is complete: its first visit also passes the login from one site to the other."""
        ready = f"String(document.readyState==='complete'&&location.href.startsWith({json.dumps(DFM_ORIGIN)}))"
        end = time.monotonic() + seconds
        while self._evaluate(ready, tab) != "true":
            if time.monotonic() > end:
                raise JlcError("jlcdfm.com did not load. Open it once in the browser to see what it says, then retry.")
            time.sleep(0.5)

    def upload_bytes(self, url: str, data: bytes, md5_base64: str) -> None:
        """PUT ``data`` to ``url``, the temporary storage address given by ``FILE_URL_PATH``.

        The request leaves from the tab, as on the website, but WITHOUT cookies: the storage belongs to
        another host, which must not receive the session. The bytes reach the page in chunks over the
        DevTools socket. The other way, handing a path to an ``<input type=file>``, would change the
        user's page and let the browser read the file again later, when it may no longer be the file
        that was checked and approved. Raises ``JlcError`` unless the storage confirms.
        """
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme != "https" or parts.username or not any(host == d or host.endswith("." + d) for d in STORAGE_DOMAINS):
            raise JlcError(f"JLCPCB gave an unexpected upload address (host {host!r}); nothing was sent.")
        # A random name: two uploads, or a script of the site, can never share the buffer.
        buffer = f"window[{json.dumps('__jlc_mcp_' + uuid.uuid4().hex)}]"
        timeout = 60 + len(data) / SLOWEST_UPLOAD
        headers = {"Content-MD5": md5_base64, "Content-Type": "application/octet-stream"}
        put = ("(async()=>{const b=new Blob(%s);if(b.size!==%d)return JSON.stringify({error:'incomplete transfer'});"
               "try{const r=await fetch(%s,{method:'PUT',credentials:'omit',headers:%s,body:b,"
               "signal:AbortSignal.timeout(%d)});return JSON.stringify({status:r.status});}"
               "catch(e){return JSON.stringify({error:String(e)});}})()"
               % (buffer, len(data), json.dumps(url), json.dumps(headers), int(timeout * 1000)))
        # One connection for the whole file: the tab cannot change between two chunks.
        with self._lock, connect(self._tab_ws_url(), max_size=None, open_timeout=5) as ws:
            try:
                self._evaluate_on(ws, f"{buffer}=[];''")
                for start in range(0, len(data), UPLOAD_CHUNK):
                    chunk = base64.b64encode(data[start:start + UPLOAD_CHUNK]).decode("ascii")
                    self._evaluate_on(ws, f"{buffer}.push(Uint8Array.from(atob('{chunk}'),c=>c.charCodeAt(0)));''")
                # The page gives up first, so a late success cannot follow a failure reported here.
                answer = json.loads(self._evaluate_on(ws, put, timeout + 10))
            finally:
                try:  # free the memory of the page, also after a failure
                    self._evaluate_on(ws, f"delete {buffer};''")
                except Exception:  # the tab is gone, and its memory with it
                    pass
                self._last_call = time.monotonic()
        if not 200 <= answer.get("status", 0) < 300:
            raise JlcError(f"The storage did not accept the file: {answer.get('error') or answer.get('status')}")

    def _call_once(self, method: str, path: str, body: dict[str, Any] | None,
                   form: dict[str, str] | None = None) -> Any:
        """``_call`` for a write: tell "refused" or "not sent" from "sent, answer lost"."""
        try:
            return self._call(method, path, body, form)
        except (NoJlcTab, JlcApiError):  # nothing left this computer, or JLCPCB said no
            raise
        except Exception as exc:
            raise UnknownOutcome(f"The answer of JLCPCB was lost ({exc}); the change may have been made.") from exc

    def _call(self, method: str, path: str, body: dict[str, Any] | None, form: dict[str, str] | None = None,
              tab: str | None = None) -> Any:
        """Run one same-origin ``fetch`` in the tab, serialised and throttled, and unwrap ``data``.

        ``tab``: DevTools address of another tab than the first jlcpcb.com one (see ``dfm_site``).
        """
        # ensure_ascii escapes non-ASCII (e.g. the ohm sign) so the JS literal is safe.
        options = {"method": method, "credentials": "include"}
        if body is not None:
            options.update(headers={"content-type": "application/json"}, body=json.dumps(body))
        # A form has to be built in the page: the browser then writes the multipart header itself.
        fill = ("" if form is None else
                "o.body=new FormData();for(const [k,v] of %s)o.body.append(k,v);" % json.dumps(list(form.items())))
        js = ("(async()=>{const o=%s;%sconst r=await fetch(%s,o);return await r.text();})()"
              % (json.dumps(options), fill, json.dumps(path)))
        payload = json.loads(self._throttled(js, tab))
        if payload.get("code") != 200:
            # A refusal of the server itself (403, 404) has no ``code``: its ``status`` and ``error`` say what happened.
            reason = payload.get("msg") or payload.get("message") or payload.get("error")
            raise JlcApiError(f"code={payload.get('code') or payload.get('status')} message={reason}", payload.get("code"))
        data = payload.get("data")
        return {} if data is None else data

    def _throttled(self, js: str, tab: str | None = None) -> str:
        """``_evaluate``, one at a time and spaced out: be gentle with JLCPCB's servers."""
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            try:
                return self._evaluate(js, tab)
            finally:
                self._last_call = time.monotonic()

    def _evaluate(self, expression: str, tab: str | None = None) -> str:
        """Run ``expression`` (an async JS expression) in the tab and return its string value."""
        with connect(tab or self._tab_ws_url(), max_size=None, open_timeout=5) as ws:
            return self._evaluate_on(ws, expression)

    def _evaluate_on(self, ws: Any, expression: str, timeout: float = 60) -> str:
        """Run ``expression`` on an open DevTools connection, waiting at most ``timeout`` seconds per message."""
        self._request_id += 1  # a new id each time: an old answer is never taken for the new one
        ws.send(json.dumps({"id": self._request_id, "method": "Runtime.evaluate",
                            "params": {"expression": expression, "awaitPromise": True, "returnByValue": True}}))
        while True:
            message = json.loads(ws.recv(timeout=timeout))
            if message.get("id") == self._request_id:
                break
        result = message.get("result", {})
        if "exceptionDetails" in result:
            raise JlcError(result["exceptionDetails"].get("exception", {}).get("description", "JS error"))
        return result["result"]["value"]


def _number(value: str) -> str:
    """Refuse an id that is not a plain number, before it is put in an address."""
    if not str(value).isdigit():
        raise ValueError(f"Not a JLCPCB number: {value!r}")
    return str(value)


class DfmSite:
    """The calls allowed on jlcdfm.com, for one open tab (see ``JlcClient.dfm_site``)."""

    def __init__(self, client: JlcClient, tab: str) -> None:
        self._client, self._tab = client, tab

    def _record(self, method: str, path: str, record_id: str) -> Any:
        """Call ``path`` for one record."""
        return self._client._call(method, f"{path}?{urlencode({'dfmRecordKeyId': _number(record_id)})}", None, tab=self._tab)

    def start(self, record_id: str) -> None:
        """Start the analysis (button "DFM check"). Doing it twice only computes the same result again."""
        self._record("POST", DFM_START_PATH, record_id)

    def status(self, record_id: str) -> int:
        """Progress of the analysis: 1 = working, 2 = finished, 3 = failed."""
        return self._record("GET", DFM_STATUS_PATH, record_id)

    def files(self, record_id: str) -> list[dict[str, Any]]:
        """Files of the record: ``fileType`` and ``fileAccessId``. The analysis adds its result to them."""
        return self._record("GET", DFM_FILES_PATH, record_id) or []

    def download(self, file_access_id: str) -> bytes:
        """Content of one of these files. It comes back in base64, since DevTools only carries text."""
        address = json.dumps(f"{DFM_DOWNLOAD_PATH}?{urlencode({'fileAccessId': _number(file_access_id)})}")
        # Built by slices: a whole file as arguments of one call overflows the stack of the page.
        script = ("(async()=>{const r=await fetch(%s,{credentials:'include'});if(!r.ok)throw new Error('download: '+r.status);"
                  "const u=new Uint8Array(await r.arrayBuffer());let s='';"
                  "for(let i=0;i<u.length;i+=32768)s+=String.fromCharCode(...u.subarray(i,i+32768));return btoa(s);})()" % address)
        return base64.b64decode(self._client._throttled(script, self._tab))
