"""DFM report: the reading of JLCPCB's result, and the consent before a file is copied to jlcdfm.com.

The board below is invented; only the shape of the JSON was copied from a real answer (docs, section 7). If the real
format changes, correct ``result`` first, so that the tests fail before the code is repaired.
"""

import asyncio
import io
import json
import re
import zipfile
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from jlcpcb_account_mcp import client as api
from jlcpcb_account_mcp import dfm, server

BOX = {"left": 1.0, "right": 3.0, "bottom": -2.0, "top": -1.0}  # inches: 50.8 x 25.4 mm


def packed(files):
    """A zip archive from ``{name: text}``."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def segment(rule, length, x=1000):
    """One place found by JLCPCB: a horizontal segment of ``length`` mils."""
    return {"cat_num": rule, "meas_shape": [x, -500, "L", x + length, -500]}


def rule(name, limits=None, kind="CGT_LINE_SEGMENT", title="Title"):
    """One rule as JLCPCB describes it."""
    return {"name": name, "range": limits, "type": kind, "language": {"title": {"en": title}, "details": {"en": "Why"}}}


def result():
    """A two-layer board with a complete set of files and four remarks.

    ``pad2pad`` has a value in each colour and a list cut by JLCPCB (90 places, 3 given), ``acute_line`` has no limits,
    ``line2poly`` has no title, and one layer is empty: these are the four particular cases met on a real board.
    """
    kinds = [("a.gtl", "SIGNAL", "TOP"), ("a.gbl", "SIGNAL", "BOTTOM"), ("a.gts", "SOLDERMASK", "TOP"),
             ("a.gbs", "SOLDERMASK", "BOTTOM"), ("a.gm1", "ROUT", "NONE"), ("a.drl", "DRILL", "NONE")]
    return {
        "files": [{"file": f, "type": t, "side": s, "boundbox": dict(BOX)} for f, t, s in kinds],
        "check": {"board_base_info": {"cu_layers": 2, "size": {"x": 2.0, "y": 1.0}, "min_line_width": 0.01, "drill_sum": {
            "holes": {"min_ring": 0.005, "list": [{"count": 4, "dia": 0.0118, "npth": False}]}, "slots": {"list": None}}}},
        "actions": [{
            "name": "g", "last_time": 1700000000, "language": {"description": {"en": "Copper"}},
            "categories": [rule("acute_line", kind="CGT_WARNING_VALUE"), rule("pad2pad", [4, 6, 8]), rule("line2poly", [4, 6, 8], title="")],
            "results": [
                {"layer": "a.gtl", "meas": [segment(1, 3), segment(1, 5), segment(1, 7), segment(2, 7)],
                 "truncate": [{"cat_num": 1, "orig_num": 90}]},
                {"layer": "a.gbl", "meas": [segment(1, 5), {"cat_num": 0, "meas_shape": ["CIRCLE", 1000, -500, 4]}],
                 "truncate": None},
                {"layer": "empty.gbo", "meas": None, "truncate": None}]}]}


def by_rule(data):
    """``findings`` by name of rule."""
    return {f["rule"]: f for f in dfm.findings(data)}


def test_levels_and_real_totals():
    """The page of JLCPCB counts at most 50 places per layer: the report must give the real number, and the same
    colours as the page.
    """
    found = by_rule(result())
    pads = found["pad2pad"]
    assert (pads["errors"], pads["warnings"], pads["notices"], pads["total"]) == (1, 2, 1, 91)
    assert pads["layers"] == {"a.gtl": 90, "a.gbl": 1} and pads["limits_mm"] == [0.102, 0.152, 0.203]
    assert pads["places"][0] == {"layer": "a.gtl", "level": "error", "value_mm": 0.076, "x_mm": 25.4, "y_mm": -12.7}
    assert found["acute_line"]["warnings"] == 1 and found["acute_line"]["places"][0]["value_mm"] is None
    assert found["line2poly"]["title"] == "Trace to copper area spacing"  # JLCPCB gives no title
    assert dfm.findings(result())[0]["rule"] == "pad2pad"  # the errors come first


def test_a_cut_list_says_when_worse_may_be_hidden():
    """The list is sorted, so it is complete for errors and warnings only if it reaches a mere notice."""
    data = result()
    assert by_rule(data)["pad2pad"]["levels_complete"] is True
    data["actions"][0]["results"][0]["meas"] = [segment(1, 3), segment(1, 5)]
    assert by_rule(data)["pad2pad"]["levels_complete"] is False


def test_limits_can_decrease_and_a_limit_itself_is_accepted():
    """For a few rules a large value is the bad one. A value equal to the limit must not become an error by rounding."""
    # Limits taken from the configuration of JLCPCB. No real remark of this rule was seen yet.
    down = rule("tht2hole", [8, 6, 3])
    assert [dfm._level(down, v) for v in (9, 7, 4)] == ["error", "warning", "notice"]
    assert dfm._level(rule("x", [4, 6, 8]), 3.9999) == "warning"
    assert dfm._level(rule("x", kind="CGT_ERROR_VALUE"), None) == "error"


def test_layers_problems():
    """A file ignored, missing or empty is what the user must hear about first."""
    # The names come from the archive itself, so that a file JLCPCB does not mention can be noticed.
    names = [f["file"] for f in result()["files"]]
    assert dfm.layers(result(), names + ["a-job.gbrjob"])["problems"] == []  # the job file is not a drawing
    # Three faults at once: they must all be told, not only the first one.
    data = result()
    data["files"].pop()  # no drill
    data["files"][0]["boundbox"] = None
    data["check"]["board_base_info"]["cu_layers"] = 4
    problems = " / ".join(dfm.layers(data, names + ["Gerber/Inner1.xyz"])["problems"])
    for words in ("drill file: not recognised", "top copper: recognised, but the file is empty", "2 copper files read, but JLCPCB counts 4",
                  "Gerber/Inner1.xyz: file ignored", "a.drl: file ignored"):
        assert words in problems


def test_board_is_in_millimetres():
    """The units differ inside one answer (inches here, mils in the rules): a mix-up would give an absurd board."""
    board = dfm.board(result())
    assert board["size_mm"] == [50.8, 25.4] and board["min_trace_mm"] == 0.254
    assert board["holes"] == [{"diameter_mm": 0.3, "count": 4, "plated": True}] and board["slots"] == []
    assert dfm.board({})["size_mm"] == [None, None]  # a missing part must not stop the report


class FakeDfm:
    """JLCPCB for one project with Gerber files. The analysis ends after ``delay`` questions."""

    def __init__(self, gerbers=1, delay=1, analysed=False):
        self.gerbers, self.delay, self.analysed = gerbers, delay, analysed
        self.copies, self.starts, self.open_tabs = [], 0, 0

    def post(self, path, body):
        """Rows of the project and of its files."""
        rows = ([{"projectBizKey": "p1", "projectName": "Demo"}] if path == api.PROJECT_LIST_PATH and body["projectStatus"] == "IN_PROGRESS"
                else [{"projectFileBizKey": f"g{i}", "fileName": f"g{i}.zip", "fileAccessId": 100 + i} for i in range(self.gerbers)]
                if path == api.PROJECT_FILES_PATH else [])
        return {"list": rows, "pages": 1}

    def dfm_copy(self, file_access_id):
        """Keep the trace of what was copied."""
        self.copies.append(file_access_id)
        return "77"

    def dfm_copy_status(self, record_id):
        """The copy is ready at once."""
        return 2

    @contextmanager
    def dfm_site(self):
        """Count the open tabs, to prove that none is left."""
        self.open_tabs += 1
        try:
            yield self
        finally:
            self.open_tabs -= 1

    def start(self, record_id):
        """Start the analysis."""
        self.starts += 1

    def status(self, record_id):
        """Like the real site, says "finished" a moment before the new result replaces the first one."""
        self.delay -= 1
        self.analysed = self.delay < 0
        return 2 if self.delay < 1 else 1

    def files(self, record_id):
        """The same types before and after the analysis: their presence proves nothing."""
        return [{"fileType": k, "fileAccessId": k} for k in ("dfmGenber", "dfmPcbTop", "dfmPcbParseJson")]

    def download(self, name):
        """Content of each file. Before the analysis, the result has its layers but no remark, as the real one."""
        data = result()
        if not self.analysed:
            data["actions"][0].update(last_time=0, results=None)
        return {"dfmGenber": packed({f["file"]: "x" for f in result()["files"]}), "dfmPcbTop": b"PNG",
                "dfmPcbParseJson": packed({"dfm.json": json.dumps(data)})}[name]


def call(monkeypatch, site, answer=None, **arguments):
    """Call the MCP tool. ``answer``: what the user replies to the form, ``None`` for a client without forms."""
    monkeypatch.setattr(server, "_client", site)
    monkeypatch.setattr(dfm, "POLL", 0)  # the fake answers at once: waiting would only slow the tests down

    async def elicit(message, form):
        """Stand for the window of the client."""
        if answer is None:
            raise RuntimeError("no forms")
        return SimpleNamespace(action="accept", data=form(apply_change=answer))

    return asyncio.run(server.gerber_dfm_report(SimpleNamespace(elicit=elicit), **arguments))


def test_nothing_is_copied_without_a_yes(monkeypatch):
    """The copy leaves the project for another site of JLCPCB and cannot be removed here."""
    site = FakeDfm()
    assert call(monkeypatch, site, project_id="p1")["status"] == "needs_confirmation"
    assert call(monkeypatch, site, answer=False, project_id="p1")["status"] == "declined"
    assert site.copies == []
    report = call(monkeypatch, site, answer=True, project_id="p1")
    assert report["status"] == "done" and site.copies == ["100"] and site.starts == 1 and site.open_tabs == 0


def test_the_first_result_is_not_taken_for_a_clean_board(monkeypatch):
    """Seen on the real site: right after the copy a result exists, with no remark, because no rule was run. A report
    built on it said that a board with hundreds of remarks had none.
    """
    report = call(monkeypatch, FakeDfm(delay=3), project_id="p1", confirmed=True)
    assert report["findings"] and report["rules_run"] == ["g"]


def test_a_known_record_is_read_without_a_new_copy(monkeypatch, tmp_path):
    """Reading again must not fill the account with copies, nor compute again what is ready."""
    site = FakeDfm(analysed=True)
    report = call(monkeypatch, site, record_id="77", save_to=str(tmp_path))
    assert site.copies == [] and site.starts == 0
    assert {p.name for p in tmp_path.iterdir()} == {"dfm-77-top.png", "dfm-77.json"} and len(report["saved"]) == 2
    assert [f["rule"] for f in report["findings"]] == ["pad2pad", "acute_line"]
    assert report["notices"] == {"Trace to copper area spacing": 1}


def test_a_slow_analysis_can_be_resumed(monkeypatch):
    """When the time is over the number is given back, and no tab stays open."""
    # No time at all is allowed: the first "still working" must already give the hand back.
    monkeypatch.setattr(dfm, "MAX_WAIT", 0)
    site = FakeDfm(delay=10**6)
    answer = call(monkeypatch, site, project_id="p1", confirmed=True)
    assert (answer["status"], answer["record_id"], site.open_tabs) == ("pending", "77", 0)


def test_refusals_before_anything_is_sent(monkeypatch, tmp_path):
    """An ambiguous or impossible request stops before the copy."""
    for site, arguments in ((FakeDfm(gerbers=2), {"project_id": "p1"}), (FakeDfm(gerbers=0), {"project_id": "p1"}), (FakeDfm(), {}),
                            (FakeDfm(), {"project_id": "p1", "save_to": str(tmp_path / "absent")})):
        with pytest.raises((ValueError, api.JlcError)):
            call(monkeypatch, site, confirmed=True, **arguments)
        assert site.copies == []
    # The same project is accepted once the file is named, and it is that file which is copied.
    site = FakeDfm(gerbers=2)
    assert call(monkeypatch, site, confirmed=True, project_id="p1", gerber_file_id="g1")["status"] == "done"
    assert site.copies == ["101"]


def test_failures_are_told(monkeypatch):
    """A file that JLCPCB cannot read, or a new format, must not look like a board without remarks."""
    site = FakeDfm()
    site.dfm_copy_status = lambda record: 3
    with pytest.raises(api.JlcError, match="could not read"):
        call(monkeypatch, site, project_id="p1", confirmed=True)
    with pytest.raises(api.JlcError, match="unexpected format"):
        dfm._unzip_json(b"<html>")
    assert dfm._archive_names(b"Rar!") is None


def test_client_reaches_only_the_dfm_calls_and_closes_its_tab(monkeypatch):
    """The real client: right addresses in the right tab, an id that is not a number refused, and the tab closed even
    when the work fails, because each forgotten tab would stay in the browser of the user.
    """
    client, sent, closed = api.JlcClient(min_interval=0), [], []

    def evaluate(script, tab=None):
        """Answer as the page: ready, then JSON, then a file in base64."""
        sent.append((script, tab))
        return "true" if "readyState" in script else "QUI=" if "btoa" in script else json.dumps({"code": 200, "data": 2})

    monkeypatch.setattr(client, "_evaluate", evaluate)
    monkeypatch.setattr(client, "_open_tab", lambda address: "T1")
    monkeypatch.setattr(api.urllib.request, "urlopen", lambda url, timeout: closed.append(url) or io.BytesIO())
    with pytest.raises(RuntimeError), client.dfm_site() as site:
        assert site.status("5") == 2 and site.download("6") == b"AB"
        site.start("5")
        with pytest.raises(ValueError):
            site.files("5&x=1")
        raise RuntimeError("the work failed")
    # Closed once, and only the tab opened here: another id would close a page of the user.
    assert len(closed) == 1 and closed[0].endswith("/json/close/T1")
    assert {tab for _, tab in sent} == {"ws://127.0.0.1:9222/devtools/page/T1"}
    assert [re.search(r'fetch\("([^"?]+)', s)[1] for s, _ in sent[1:]] == [api.DFM_STATUS_PATH, api.DFM_DOWNLOAD_PATH, api.DFM_START_PATH]
    assert client.dfm_copy("9") == "2" and sent[-1][1] is None  # the copy is asked on jlcpcb.com
    with pytest.raises(ValueError):
        client.dfm_copy("9/../x")
