"""The doors of ``JlcClient``: what each one can reach, and what it says when the answer is lost."""

import base64
import json
import re

import pytest

from jlcpcb_account_mcp import client as api


@pytest.fixture
def jlc(monkeypatch):
    """Client whose browser is replaced: ``jlc.sent`` keeps the scripts, ``jlc.answer`` is what the page returns."""
    client = api.JlcClient(min_interval=0)
    client.sent, client.answer = [], json.dumps({"code": 200, "data": "ok"})

    def evaluate(script, tab=None):
        """Stand for the browser: keep the script, then answer or fail as the test asked."""
        client.sent.append(script)
        if isinstance(client.answer, Exception):
            raise client.answer
        return client.answer

    monkeypatch.setattr(client, "_evaluate", evaluate)
    return client


def test_each_door_only_opens_its_own_paths(jlc):
    """A path given to the wrong door must stop before anything is sent, so that a mistake in a tool that reads or
    fills the cart can never change a project, nor delete one.
    """
    for call in (lambda: jlc.post(api.PROJECT_CREATE_PATH, {}), lambda: jlc.write(api.PROJECT_CREATE_PATH, {}),
                 lambda: jlc.project_write(api.CART_ADD_PATH, {}), lambda: jlc.get(api.PROJECT_ANALYSE_PATH),
                 lambda: jlc.project_write(api.PROJECT_STATUS_PATH, {"deletedFlag": True, "projectBizKey": "x"}),
                 lambda: jlc.delete_project(""), lambda: jlc.delete_project(["a", "b"])):
        with pytest.raises(ValueError):
            call()
    assert jlc.sent == []


def test_no_path_of_the_package_orders_or_pays():
    """The promise of the README, checked on every path constant: a new one that orders, pays or gives an access to
    somebody makes this fail.
    """
    paths = [v for k, v in vars(api).items() if k.endswith("_PATH")]
    assert paths and not [p for p in paths if re.search(r"checkout|/order/|pay|invite|member", p, re.IGNORECASE)]


def test_the_deletion_flag_is_sent_for_one_id(jlc):
    """The body must hold the flag and one id only: the website sends nothing else."""
    assert jlc.delete_project("p1") == "ok"
    body = json.loads(json.loads(re.search(r"const o=(\{.*?\});const r", jlc.sent[0])[1])["body"])
    assert body == {"deletedFlag": True, "projectBizKey": "p1"}


def test_form_and_query_are_sent_as_the_website_does(jlc):
    """The file endpoints read multipart forms, not JSON; quotes and separators in a value must not change the
    script or the address.
    """
    jlc.project_write(api.FILE_DONE_PATH, form={"fileIndexId": "a'b"})
    assert "new FormData()" in jlc.sent[0] and '[["fileIndexId", "a\'b"]]' in jlc.sent[0]
    assert "content-type" not in jlc.sent[0]  # the browser must write it, with its separator
    jlc.project_write(api.PROJECT_ANALYSE_PATH, query={"projectFileBizKey": "a&b"})
    assert '"GET"' in jlc.sent[1] and "projectFileBizKey=a%26b" in jlc.sent[1]


def test_refused_lost_and_not_sent_are_three_different_errors(jlc):
    """The tools decide on these three errors: say no, read the account, or try again later. Mixing them up would
    lead to a double creation.
    """
    jlc.answer = json.dumps({"code": 4003, "message": "sheets"})
    with pytest.raises(api.JlcApiError) as refused:
        jlc.project_write(api.FILE_CHECK_PATH, form={})
    assert refused.value.code == 4003
    for lost in (TimeoutError(), "<html>", api.JlcError("Failed to fetch")):
        jlc.answer = lost
        with pytest.raises(api.UnknownOutcome):
            jlc.project_write(api.PROJECT_CREATE_PATH, {})
    jlc.answer = api.NoJlcTab("closed")
    with pytest.raises(api.NoJlcTab):
        jlc.delete_project("p1")
    assert len(jlc.sent) == 5  # one per request: nothing is repeated


class FakePage:
    """DevTools socket of a page that rebuilds the file from the chunks. ``put`` is its answer to the PUT."""

    def __init__(self, put):
        self.put, self.data, self.scripts, self.answers = put, b"", [], []

    def __enter__(self):
        """``connect`` is used as a context manager."""
        return self

    def __exit__(self, *_):
        """Never hide an error of the test."""
        return False

    def send(self, text):
        """Decode a chunk as the page would, and prepare the answer."""
        message = json.loads(text)
        script = message["params"]["expression"]
        self.scripts.append(script)
        chunk = re.search(r"atob\('([^']*)'\)", script)
        if chunk:
            self.data += base64.b64decode(chunk[1])
        value = json.dumps(self.put) if "fetch(" in script else ""
        # An answer to another request comes first: it must be skipped.
        self.answers += [{"id": -1}, {"id": message["id"], "result": {"result": {"value": value}}}]

    def recv(self, timeout):
        """Give the prepared answers, in order."""
        return json.dumps(self.answers.pop(0))


def upload(monkeypatch, page, data=b"x" * (api.UPLOAD_CHUNK * 2 + 5), url="https://bucket.aliyuncs.com/a?sig=1"):
    """Send ``data`` through a fake page. By default it needs three chunks, the last one short."""
    client = api.JlcClient(min_interval=0)
    monkeypatch.setattr(client, "_tab_ws_url", lambda: "ws://fake")
    monkeypatch.setattr(api, "connect", lambda *a, **k: page)
    client.upload_bytes(url, data, "bWQ1")


def test_upload_rebuilds_the_file_without_cookies_and_frees_the_page(monkeypatch):
    """All byte values over several chunks: a padding or an order fault would damage a real Gerber archive. The
    storage is another host, which must not receive the session.
    """
    page = FakePage({"status": 200})
    data = bytes(range(256)) * (api.UPLOAD_CHUNK // 100)
    upload(monkeypatch, page, data)
    put = next(s for s in page.scripts if "fetch(" in s)
    assert page.data == data and "credentials:'omit'" in put and '"Content-MD5": "bWQ1"' in put
    assert page.scripts[-1].startswith("delete window[")


@pytest.mark.parametrize("answer", [{"status": 403}, {"error": "TimeoutError"}, {"error": "incomplete transfer"}, {}])
def test_upload_not_confirmed_is_an_error_and_frees_the_page(monkeypatch, answer):
    """Anything but a clear success is a failure, and up to 50 MiB must not stay in the tab of the user."""
    page = FakePage(answer)
    with pytest.raises(api.JlcError, match="did not accept"):
        upload(monkeypatch, page)
    assert page.scripts[-1].startswith("delete window[")


@pytest.mark.parametrize("url", ["http://jlcpcb.com/a", "https://user:pw@jlcpcb.com/a", "file:///etc/hosts", "",
                                 "https://evil.example/jlcpcb.com", "https://notjlcpcb.com/a"])
def test_upload_refuses_a_strange_address(monkeypatch, url):
    """The address comes from an answer: a wrong one must not send a board to somebody else."""
    page = FakePage({"status": 200})
    with pytest.raises(api.JlcError, match="nothing was sent"):
        upload(monkeypatch, page, url=url)
    assert page.scripts == []
