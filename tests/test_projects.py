"""Projects: a fake JLCPCB keeps a state, so the tests check what ends in the account and not only the calls.

Everything here is invented. No test needs a browser or the network.

What the fake cannot prove: that the real endpoints take these bodies and give these answers. They were read in the
code of the website; tools/live_projects_test.py tries them for real, with the agreement of the owner. When
that run shows a difference, correct ``FakeSite`` first, so that the tests fail before the code is repaired.

Most tests call the MCP tools of ``server`` rather than the functions of ``projects``, because the consent is part
of what must be tested. ``site.writes == []`` is the usual proof that nothing was changed.
"""

import asyncio
import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from jlcpcb_account_mcp import client as api
from jlcpcb_account_mcp import local_files, projects, server

DATE = "2026-01-02 03:04:05"


def zipped(*names):
    """A small archive holding files with these names."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, "G04 invented*\n")
    return buffer.getvalue()


class FakeSite:
    """In-memory account answering like ``JlcClient``. ``fail`` maps a path to the exception it raises.

    ``lost`` holds the paths that do their work but whose answer never comes back.
    """

    def __init__(self):
        self.rows, self.files, self.writes, self.uploads = {}, {}, [], []
        self.parts, self.others = [], []  # one project at a time uses them
        self.fail, self.lost = {}, set()

    def add(self, pid, name, **more):
        """Put a project in the account, with the fields the website reads in a row."""
        self.rows[pid] = {"projectBizKey": pid, "projectName": name, "description": "", "projectStatus": "IN_PROGRESS",
                          "ownerId": "o1", "ownerName": "Owner", "startTime": DATE, "endTime": DATE, "createTime": DATE,
                          "coverAccessId": "", "projectPeriod": "", "pinFlag": False, "permission": "ADMIN", **more}
        self.files[pid] = []

    def add_file(self, pid, fid, kind="GERBER", **more):
        """Put a file in a project. BOM and CPL are given as ``bomFile`` / ``cplFile``, as in a real row."""
        self.files[pid].append({"projectFileBizKey": fid, "fileName": fid + ".zip", "bizFileType": kind, **more})

    def post(self, path, body):
        """The two lists, one row per page so that the paging is always exercised."""
        if path in self.fail:
            raise self.fail[path]
        if path == api.PROJECT_PARTS_PATH:
            return [dict(p) for p in self.parts] or {}  # this list has no pages
        if path == api.PROJECT_LIST_PATH:
            rows = [r for r in self.rows.values() if r["projectStatus"] == body["projectStatus"]]
        elif path == api.OTHER_PARTS_PATH:
            rows = self.others
        else:
            assert path == api.PROJECT_FILES_PATH
            rows = [f for f in self.files[body["projectBizKey"]] if f["bizFileType"] == body["bizFileType"]]
        page = rows[body["pageNum"] - 1:body["pageNum"]]
        return {"list": [dict(r) for r in page] or None, "pages": len(rows)}  # the site sends null when empty

    def project_write(self, path, body=None, *, form=None, query=None):
        """Record the call, then refuse it, do it, or do it and lose the answer."""
        assert path in api.PROJECT_WRITE_PATHS and "deletedFlag" not in (body or {})
        self.writes.append((path, body or form or query))
        if path in self.fail:
            raise self.fail[path]
        answer = self._work(path, body, form)
        if path in self.lost:
            raise api.UnknownOutcome("lost")
        return answer

    def _work(self, path, body, form):
        """Effect of each write on the account."""
        if path == api.PROJECT_CREATE_PATH:
            self.add(f"p{len(self.rows) + 1}", body["projectName"], description=body["description"])
        elif path == api.PROJECT_MODIFY_PATH:
            self.rows[body["projectBizKey"]].update(body)
        elif path == api.PROJECT_STATUS_PATH:
            self.rows[body["projectBizKey"]]["projectStatus"] = body["projectStatus"]
        elif path == api.PROJECT_PARTS_ADD_PATH:
            # C404 stands for a code that the catalogue does not know: the site is supposed to skip it.
            self.parts += [dict(i, componentModelEn="M") for i in body["componentItems"] if i["componentCode"] != "C404"]
        elif path == api.OTHER_PARTS_ADD_PATH:
            self.others.append(body)
        elif path == api.FILE_URL_PATH:
            return {"fileIndexId": len(self.uploads) + 100, "uploadUrl": "https://storage.invalid/x"}
        elif path == api.PROJECT_FILE_ADD_PATH:
            files = self.files[form["projectBizKey"]]
            if form["projectFileType"] in ("BOM", "CPL"):
                parent = next(f for f in files if f["projectFileBizKey"] == form["projectFileBizKey"])
                parent["bomFile" if form["projectFileType"] == "BOM" else "cplFile"] = form["fileIndexId"]
            else:
                self.add_file(form["projectBizKey"], "f" + form["fileIndexId"], form["projectFileType"])
                return "f" + form["fileIndexId"]
        return {}

    def delete_project(self, pid):
        """Deletion by id. It insists on the order of the website: archived first."""
        self.writes.append(("DELETE", pid))
        if "DELETE" in self.fail:
            raise self.fail["DELETE"]
        assert self.rows[pid]["projectStatus"] == "ARCHIVED"  # the order of the website
        del self.rows[pid]
        if "DELETE" in self.lost:
            raise api.UnknownOutcome("lost")

    def upload_bytes(self, url, data, md5):
        """The storage: keeps the bytes received."""
        if "PUT" in self.fail:
            raise self.fail["PUT"]
        self.uploads.append(data)

    def paths(self):
        """Paths written so far, in order."""
        return [p for p, _ in self.writes]


class Form:
    """MCP context whose user answers ``value``. ``None`` = a client without forms, ``"cancel"`` = declined."""

    def __init__(self, value):
        self.value, self.messages = value, []

    async def elicit(self, message, model):
        """Answer the only question of the form."""
        self.messages.append(message)
        if self.value is None:
            raise RuntimeError("no forms")
        if self.value == "cancel":
            return SimpleNamespace(action="decline", data=None)
        return SimpleNamespace(action="accept", data=model(**{next(iter(model.model_fields)): self.value}))


@pytest.fixture
def site(monkeypatch):
    """The fake account, already plugged in the MCP tools."""
    fake = FakeSite()
    monkeypatch.setattr(server, "_client", fake)
    return fake


@pytest.fixture
def disk(tmp_path):
    """Valid invented files, as text paths."""
    content = {"g.zip": zipped("top.gtl", "holes.drl"), "bom.csv": b"Comment,Designator\n1k,R1\n",
               "cpl.csv": b"Designator,Mid X\nR1,1\n", "notes.pdf": b"%PDF-1.4 x", "card.png": b"\x89PNG\r\n\x1a\n123"}
    for name, data in content.items():
        (tmp_path / name).write_bytes(data)
    return SimpleNamespace(dir=tmp_path, **{n.split(".")[0]: str(tmp_path / n) for n in content})


def run(coroutine):
    """Call an MCP tool from a plain test."""
    return asyncio.run(coroutine)


# ---- Reading: complete, or an error. The other tools decide on what is read here.


def test_list_reads_every_page_active_and_archived_and_filters_here(site):
    """The site lists active and archived projects separately; forgetting one half would hide a name already used."""
    site.add("a", "Alpha")
    site.add("b", "Beta")
    site.add("c", "alphabet", projectStatus="ARCHIVED")
    assert [(p["id"], p["archived"]) for p in run(server.list_projects("ALPHA"))] == [("a", False), ("c", True)]
    assert len(run(server.list_projects())) == 3 and site.writes == []


def test_details_show_the_files_of_every_tab_but_no_download_address(site):
    """A signed address opens the file for anybody who has it, so it must not reach the conversation."""
    site.add("a", "Alpha")
    site.add_file("a", "f1", bomFile="x", fileUrl="https://signed.invalid/secret")
    site.add_file("a", "f2", "CNC_FILE")
    details = run(server.project_details("a"))
    assert [(f["id"], f["has_bom"], f["has_cpl"]) for f in details["files"]] == [("f1", True, False), ("f2", False, False)]
    assert "secret" not in json.dumps(details)


def test_unknown_id_is_an_error(site):
    """No fallback on the name: it could designate another project."""
    with pytest.raises(projects.ProjectError, match="No project has the id"):
        run(server.project_details("nope"))


def test_endless_paging_raises_instead_of_returning_a_partial_list():
    """A deletion is approved on this list, so it must be complete or absent."""
    endless = SimpleNamespace(post=lambda path, body: {"list": [], "pages": 10**6})
    with pytest.raises(projects.ProjectError, match="incomplete"):
        projects.list_projects(endless)


# ---- Create
#
# Two risks: a project that nobody approved, and a duplicate after a lost answer.


def test_create_after_consent_and_id_read_in_the_account(site):
    """The website does not use the answer of the creation, hence the id read in the list."""
    form = Form(True)
    result = run(server.create_project(form, "  Test board ", "demo"))
    assert result["status"] == "created" and result["project"]["name"] == "Test board"
    assert '"Test board"' in form.messages[0]
    body = site.writes[0][1]
    # Same fields as the form of the website, with JavaScript dates.
    # The set is compared whole: the site may refuse an unknown field.
    assert set(body) == {"projectName", "coverAccessId", "projectPeriod", "startTime", "endTime", "description"}
    assert body["startTime"].endswith("Z") and "T" in body["startTime"]


@pytest.mark.parametrize("answer, status", [("cancel", "declined"), (False, "declined"), (None, "needs_confirmation")])
def test_create_writes_nothing_without_approval(site, answer, status):
    """Closing the form, leaving the box empty and having no form are three ways of not agreeing."""
    assert run(server.create_project(Form(answer), "Test"))["status"] == status
    assert site.writes == []


def test_create_with_confirmed_shows_no_form(site):
    """Second call of a client without forms: the user has already answered in the chat."""
    form = Form(None)
    assert run(server.create_project(form, "Test", confirmed=True))["status"] == "created" and not form.messages


@pytest.mark.parametrize("name, description", [("", ""), ("   ", ""), ("x" * 101, ""), ("a\u202eb", ""), ("a\nb", ""),
                                               ("ok", "x" * 201)])
def test_create_refuses_bad_texts(site, name, description):
    """Limits of the website, plus the characters that make a name look like another one."""
    with pytest.raises(projects.ProjectError):
        run(server.create_project(Form(True), name, description))
    assert site.writes == []


def test_create_refuses_a_name_already_used_even_archived(site):
    """With two projects of one name, nobody can tell which one a sentence is about."""
    site.add("a", "Taken", projectStatus="ARCHIVED")
    with pytest.raises(projects.ProjectError, match="already named"):
        run(server.create_project(Form(True), "Taken"))


def test_lost_answer_is_settled_by_reading_and_never_sent_twice(site):
    """The project was created although the answer was lost: a second request would make a duplicate."""
    site.lost.add(api.PROJECT_CREATE_PATH)
    assert run(server.create_project(Form(True), "Test"))["status"] == "created"
    assert site.paths() == [api.PROJECT_CREATE_PATH]


def test_lost_answer_without_trace_is_unknown(site):
    """Not seen does not mean not done: the site may show it later. The honest answer is "unknown"."""
    site.fail[api.PROJECT_CREATE_PATH] = api.UnknownOutcome("lost")
    result = run(server.create_project(Form(True), "Test"))
    assert result["status"] == "unknown" and "Do not repeat" in result["note"]
    assert site.paths() == [api.PROJECT_CREATE_PATH]


def test_refusal_of_jlcpcb_is_reported(site):
    """A clear refusal must not be presented as a doubt."""
    site.fail[api.PROJECT_CREATE_PATH] = api.JlcApiError("code=500", 500)
    result = run(server.create_project(Form(True), "Test"))
    assert result["status"] == "refused" and "code=500" in result["note"]


def test_account_unreadable_after_the_write_is_unknown(site):
    """The browser may be closed just after the write."""
    plan = projects.plan_create(site, "Test")
    site.fail[api.PROJECT_LIST_PATH] = api.NoJlcTab("closed")
    result = projects.create_project(site, plan)
    assert result["status"] == "unknown" and "could not be read" in result["note"]


# ---- Update
#
# The risk is to erase what the user did not ask to change, because the site replaces the whole form.


def test_rename_sends_back_every_other_field(site):
    """``modifyProject`` replaces the whole form: a field left out would be erased."""
    site.add("a", "Old", description="keep", pinFlag=True, coverAccessId="cover", projectPeriod="p")
    form = Form(True)
    result = run(server.update_project(form, "a", name="New"))
    assert result["status"] == "done" and result["project"]["name"] == "New"
    assert "'Old' -> 'New'" in form.messages[0]
    path, body = site.writes[0]
    assert path == api.PROJECT_MODIFY_PATH and len(site.writes) == 1
    assert (body["description"], body["pinFlag"], body["coverAccessId"], body["ownerId"]) == ("keep", True, "cover", "o1")


def test_archive_uses_only_the_status_endpoint(site):
    """Archiving must not rewrite the texts of the project."""
    site.add("a", "Alpha")
    assert run(server.update_project(Form(True), "a", archived=True))["project"]["archived"] is True
    assert site.writes == [(api.PROJECT_STATUS_PATH, {"projectStatus": "ARCHIVED", "projectBizKey": "a"})]


def test_update_without_real_change_writes_nothing(site):
    """Values equal to the present ones are not changes: no question, no write."""
    site.add("a", "Alpha")
    assert run(server.update_project(Form(True), "a", name="Alpha", archived=False))["status"] == "nothing_to_change"
    assert site.writes == []


@pytest.mark.parametrize("answer, status", [("cancel", "declined"), (None, "needs_confirmation")])
def test_update_writes_nothing_without_approval(site, answer, status):
    """Same rule as the creation."""
    site.add("a", "Alpha")
    assert run(server.update_project(Form(answer), "a", name="B"))["status"] == status and site.writes == []


def test_update_refuses_reader_same_name_and_incomplete_row(site):
    """Three cases found before the question: a project shared for reading, a name in use, and a row without its
    owner, which would be erased.
    """
    site.add("a", "Alpha", permission="VIEWER")
    site.add("b", "Beta")
    site.add("c", "Gamma", ownerId=None)
    for args in (("a", "X"), ("b", "Alpha"), ("c", "X")):
        with pytest.raises(projects.ProjectError):
            run(server.update_project(Form(True), *args))
    assert site.writes == []


def test_half_done_update_tells_the_present_state(site):
    """Name and archive are two calls. When the second is refused, the user must learn that the first was done."""
    site.add("a", "Alpha")
    site.fail[api.PROJECT_STATUS_PATH] = api.JlcApiError("code=1", 1)
    result = run(server.update_project(Form(True), "a", name="New", archived=True))
    assert result["status"] == "refused" and result["project"]["name"] == "New" and not result["project"]["archived"]


def test_dates_are_converted_like_javascript():
    """The site converts the dates with ``new Date``. The form of a real row is not known, so each plausible one is
    covered, and anything else is refused rather than guessed.
    """
    assert projects._date(0) == "1970-01-01T00:00:00.000Z"
    assert projects._date("2026-01-02") == "2026-01-02T00:00:00.000Z"
    assert projects._date("2026-01-02T03:04:05.678Z") == "2026-01-02T03:04:05.678Z"
    for bad in (None, "soon", True, {}):
        with pytest.raises(projects.ProjectError):
            projects._date(bad)


# ---- Delete
#
# The only change that cannot be undone. The tests cover each way of deleting the wrong thing: a name shared by two
# projects, an approval by reflex, a content that is not known, or that has changed since it was shown.


def test_delete_shows_content_and_needs_the_exact_name(site):
    """Main case: the user sees the files, types the name, and only the project with this id goes."""
    site.add("a", "Alpha")
    site.add("b", "Alpha")  # same name: only the id decides
    site.add_file("a", "f1")
    form = Form("Alpha")
    assert run(server.delete_project(form, "a"))["status"] == "deleted"
    assert list(site.rows) == ["b"]
    assert "f1.zip" in form.messages[0] and "id a" in form.messages[0] and "cannot be undone" in form.messages[0]
    # Archived first, as on the website, then deleted once.
    assert site.paths() == [api.PROJECT_STATUS_PATH, "DELETE"]


@pytest.mark.parametrize("answer", ["cancel", "", "alpha", "Alph"])
def test_delete_declined_when_the_name_is_not_typed(site, answer):
    """Almost the right name is a no: the person may be thinking of another project."""
    site.add("a", "Alpha")
    result = run(server.delete_project(Form(answer), "a"))
    assert result["status"] == "declined" and site.writes == [] and "confirmation_code" not in result


def test_delete_without_forms_needs_the_code_of_the_present_content(site):
    """The code cannot be guessed, and an approval given for a content is worth nothing for another one."""
    site.add("a", "Alpha", projectStatus="ARCHIVED")
    asked = run(server.delete_project(Form(None), "a"))
    assert asked["status"] == "needs_confirmation" and site.writes == []
    assert run(server.delete_project(Form(None), "a", "guess"))["status"] == "needs_confirmation"
    site.add_file("a", "late")  # added after the user has seen the plan
    again = run(server.delete_project(Form(None), "a", asked["confirmation_code"]))
    assert again["status"] == "needs_confirmation" and "a" in site.rows and site.writes == []
    assert run(server.delete_project(Form(None), "a", again["confirmation_code"]))["status"] == "deleted"


def test_delete_stops_when_a_file_appears_during_the_question(site):
    """A colleague may add a file while the user reads. The content is read again just before the deletion."""
    site.add("a", "Alpha")
    plan = projects.plan_delete(site, "a")
    site.add_file("a", "late", "OTHER_FILE")
    with pytest.raises(projects.ProjectError, match="has changed"):
        projects.delete_project(site, plan)
    assert site.writes == []


def test_delete_impossible_when_the_content_cannot_be_listed(site):
    """Without the list, the user would approve without knowing what disappears."""
    site.add("a", "Alpha")
    site.fail[api.PROJECT_FILES_PATH] = api.JlcApiError("code=500", 500)
    with pytest.raises(api.JlcApiError):
        run(server.delete_project(Form("Alpha"), "a"))
    assert site.writes == []


def test_delete_refused_or_lost(site):
    """Refused: the project remains, but it was archived on the way, which must be said. Lost: the account settles
    it.
    """
    site.add("a", "Alpha")
    # The archiving succeeds and the deletion is refused.
    site.fail["DELETE"] = api.JlcApiError("code=1", 1)
    refused = run(server.delete_project(Form("Alpha"), "a"))
    assert refused["status"] == "refused" and "perhaps archived" in refused["note"]
    site.fail.clear()
    site.lost.add("DELETE")
    assert run(server.delete_project(Form("Alpha"), "a"))["status"] == "deleted"
    assert site.paths().count("DELETE") == 2  # one per request of the user


def test_delete_refuses_a_reader(site):
    """A project shared for reading belongs to somebody else."""
    site.add("a", "Alpha", permission="VIEWER")
    with pytest.raises(projects.ProjectError, match="only look"):
        run(server.delete_project(Form("Alpha"), "a"))


# ---- Upload
#
# A file sent cannot be called back, and half a set is worse than none: an old BOM on a new Gerber would be assembled.
# So the tests look at the moment of each step as much as at the result.


def test_full_set_is_checked_then_attached_in_order(site, disk):
    """Complete board: everything the user must see is in the question, and nothing is visible in the project
    before all the files have passed the checks.
    """
    site.add("a", "Alpha")
    form = Form(True)
    result = run(server.upload_project_files(form, "a", disk.g, disk.bom, disk.cpl, [disk.notes]))
    assert result["status"] == "done" and [r["status"] for r in result["results"]] == ["attached"] * 4
    gerber = next(f for f in result["project_files"] if f["type"] == "GERBER")
    assert gerber["has_bom"] and gerber["has_cpl"]
    for text in (disk.g, "top.gtl, holes.drl", "Alpha", "servers of JLCPCB", "Nothing is ordered", f"{len(site.uploads[1])} bytes"):
        assert text in form.messages[0]
    # Nothing is attached before every file has been stored and checked; the analysis comes last.
    # A set refused half way would otherwise leave a Gerber without its BOM in the project.
    # ``max`` finds the last check: every one of them must come before the first attachment.
    paths = site.paths()
    assert paths.index(api.PROJECT_FILE_ADD_PATH) > max(i for i, p in enumerate(paths) if p == api.FILE_CHECK_PATH)
    assert paths[-1] == api.PROJECT_ANALYSE_PATH and paths.count(api.FILE_CHECK_PATH) == 2
    slot = site.writes[0][1]
    assert (slot["fileType"], slot["fileSuffix"], slot["fileName"]) == ("GERBER", "zip", "g.zip")
    assert slot["fileMd5"].endswith("==") and slot["fileSize"] == len(site.uploads[0])


def test_gerber_alone_asks_for_no_analysis(site, disk):
    """The website starts the analysis only when the BOM and the CPL are there."""
    site.add("a", "Alpha")
    assert run(server.upload_project_files(Form(True), "a", gerber=disk.g))["status"] == "done"
    assert api.PROJECT_ANALYSE_PATH not in site.paths() and api.FILE_CHECK_PATH not in site.paths()


def test_bom_and_cpl_on_a_gerber_already_there(site, disk):
    """Way to finish a set that was interrupted. Replacing a BOM is refused: it would lose the old one."""
    site.add("a", "Alpha")
    site.add_file("a", "f1")
    result = run(server.upload_project_files(Form(True), "a", bom=disk.bom, cpl=disk.cpl, gerber_file_id="f1"))
    assert result["status"] == "done" and result["project_files"][0]["has_bom"]
    with pytest.raises(projects.ProjectError, match="already has"):  # never replaced
        run(server.upload_project_files(Form(True), "a", bom=disk.bom, cpl=disk.cpl, gerber_file_id="f1"))


def test_sets_that_the_website_refuses(site, disk):
    """Each combination is stopped before the question, so that the user never approves something impossible."""
    site.add("a", "Alpha")
    site.add_file("a", "doc", "OTHER_FILE")
    for files, reason in (({}, "No file"), ({"bom": disk.bom}, "together"), ({"gerber": disk.g, "cpl": disk.cpl}, "together"),
                          ({"bom": disk.bom, "cpl": disk.cpl}, "one Gerber"), ({"gerber": disk.g, "gerber_file_id": "x"}, "only used"),
                          ({"bom": disk.bom, "cpl": disk.cpl, "gerber_file_id": "doc"}, "not a Gerber"),
                          ({"gerber": disk.g, "bom": disk.bom, "cpl": disk.cpl, "gerber_file_id": "x"}, "one Gerber"),
                          ({"documents": [disk.notes] * 11}, "At most 10")):
        with pytest.raises(projects.ProjectError, match=reason):
            run(server.upload_project_files(Form(True), "a", **files))
    assert site.writes == [] and site.uploads == []


@pytest.mark.parametrize("answer, status", [("cancel", "declined"), (False, "declined"), (None, "needs_confirmation")])
def test_no_byte_leaves_without_approval(site, disk, answer, status):
    """The central promise: without a yes, neither a call nor a byte."""
    site.add("a", "Alpha")
    assert run(server.upload_project_files(Form(answer), "a", gerber=disk.g))["status"] == status
    assert run(server.set_project_image(Form(answer), "a", disk.card))["status"] == status
    assert site.writes == [] and site.uploads == []


def test_the_code_only_approves_the_content_that_was_shown(site, disk):
    """The file is replaced under the same name between the two calls, as a new export would do."""
    site.add("a", "Alpha")
    # The first call gives a code for the first content.
    code = run(server.upload_project_files(Form(None), "a", gerber=disk.g))["confirmation_code"]
    (disk.dir / "g.zip").write_bytes(zipped("other.gtl"))
    changed = run(server.upload_project_files(Form(None), "a", gerber=disk.g, confirmation_code=code))
    assert changed["status"] == "needs_confirmation" and site.uploads == []
    done = run(server.upload_project_files(Form(None), "a", gerber=disk.g, confirmation_code=changed["confirmation_code"]))
    assert done["status"] == "done"


@pytest.mark.parametrize("code, words", [(4003, "several worksheets"), (4004, "parsed"), (4005, "extension"), (9, "code=9")])
def test_bad_bom_leaves_the_project_untouched(site, disk, code, words):
    """The three refusals known from the website get a clear sentence, any other one its number."""
    site.add("a", "Alpha")
    site.fail[api.FILE_CHECK_PATH] = api.JlcApiError(f"code={code}", code)
    result = run(server.upload_project_files(Form(True), "a", disk.g, disk.bom, disk.cpl))
    assert result["status"] == "nothing_attached" and words in result["note"] and site.files["a"] == []


def test_storage_failure_or_strange_answer_attaches_nothing(site, disk, monkeypatch):
    """Files stored but not attached are invisible: the project must be announced as unchanged."""
    site.add("a", "Alpha")
    site.fail["PUT"] = api.JlcError("storage")
    assert run(server.upload_project_files(Form(True), "a", gerber=disk.g))["status"] == "nothing_attached"
    assert run(server.set_project_image(Form(True), "a", disk.card))["status"] == "nothing_attached"
    site.fail.clear()
    monkeypatch.setattr(site, "_work", lambda *a: {})  # no address in the answer
    assert run(server.upload_project_files(Form(True), "a", gerber=disk.g))["status"] == "nothing_attached"


@pytest.mark.parametrize("error, status", [(api.UnknownOutcome("lost"), "unknown"), (api.JlcApiError("no", 1), "refused")])
def test_first_problem_stops_and_nothing_is_repeated(site, disk, error, status):
    """The website tries again up to three times; here an answer that was lost could hide a success, so nothing is
    repeated and the rest is not sent.
    """
    site.add("a", "Alpha")
    site.fail[api.PROJECT_FILE_ADD_PATH] = error
    result = run(server.upload_project_files(Form(True), "a", disk.g, disk.bom, disk.cpl))
    assert result["status"] == "partial" and [r["status"] for r in result["results"]] == [status, "not_sent", "not_sent"]
    assert site.paths().count(api.PROJECT_FILE_ADD_PATH) == 1


def test_missing_gerber_id_stops_before_the_bom(site, disk, monkeypatch):
    """The form of this answer is not proven. Without the id, the BOM must not be attached at random."""
    site.add("a", "Alpha")
    work = site._work
    monkeypatch.setattr(site, "_work", lambda p, b, f: work(p, b, f) if p != api.PROJECT_FILE_ADD_PATH else {})
    result = run(server.upload_project_files(Form(True), "a", disk.g, disk.bom, disk.cpl))
    assert [r["status"] for r in result["results"]] == ["attached", "not_sent", "not_sent"] and "gerber_file_id" in result["note"]


def test_failed_analysis_or_list_is_only_a_note(site, disk):
    """The files are in the project: a problem after that must not make the user send them again."""
    site.add("a", "Alpha")
    site.fail[api.PROJECT_ANALYSE_PATH] = api.UnknownOutcome("lost")
    result = run(server.upload_project_files(Form(True), "a", disk.g, disk.bom, disk.cpl))
    assert result["status"] == "done" and "analysis" in result["note"]
    # The browser is closed between the upload and the last look at the project.
    plan = projects.plan_upload(site, "a", local_files.read(disk.g, "gerber"))
    site.fail[api.PROJECT_FILES_PATH] = api.NoJlcTab("closed")
    result = projects.upload_files(site, plan, [local_files.read(disk.g, "gerber")])
    assert result["project_files"] is None and "could not be listed" in result["note"]


def test_image_becomes_the_cover_and_keeps_the_rest(site, disk):
    """The picture goes through the same form as the texts, which must survive."""
    site.add("a", "Alpha", description="keep", coverAccessId="old")
    form = Form(True)
    result = run(server.set_project_image(form, "a", disk.card))
    assert result["status"] == "done" and site.rows["a"]["coverAccessId"] == "100" and site.rows["a"]["description"] == "keep"
    assert "present picture of the project is replaced" in form.messages[0]
    site.fail[api.PROJECT_MODIFY_PATH] = api.UnknownOutcome("lost")
    assert run(server.set_project_image(form, "a", disk.card))["status"] == "unknown"


# ---- Files of the computer
#
# The path comes from an assistant, which may be wrong or misled by a text it has read. These checks do not depend on it.


def test_files_that_must_not_leave(tmp_path, monkeypatch):
    """One line per reason to refuse a file: vague or indirect path, wrong format, renamed, damaged, empty or too
    large.
    """
    def make(name, data=b"PK\x03\x04"):
        """Write one file and return its path."""
        (tmp_path / name).write_bytes(data)
        return str(tmp_path / name)

    (tmp_path / "folder.zip").mkdir()
    (tmp_path / "link.zip").symlink_to(make("real.zip", zipped("a.gtl")))
    cases = [("gerber", "relative.zip", "full path"), ("gerber", str(tmp_path / "none.zip"), "cannot be read"),
             ("gerber", str(tmp_path / "*.zip"), "cannot be read"), ("gerber", str(tmp_path / "folder.zip"), "not a file"),
             ("gerber", str(tmp_path / "link.zip"), "is a link"), ("gerber", make("a.7z"), "must be one of"),
             ("gerber", make("x" * 47 + ".zip"), "longer than 50"), ("gerber", make("empty.zip", b""), "is empty"),
             ("gerber", make("text.zip", b"hello"), "not a .zip"), ("gerber", make("cut.zip"), "damaged"),
             ("gerber", make("nothing.zip", zipped()), "not a .zip|archive is empty"), ("bom", make("b.csv", b"a\x00b"), "not a text"),
             ("image", make("i.png", b"\xff\xd8\xff"), "not a .png"), ("image", make("big.png", b"\x89PNG" + bytes(2 * 1024**2)), "larger than"),
             ("document", make("d.csv", b"a"), "must be one of")]
    for kind, path, reason in cases:
        with pytest.raises(local_files.FileRefused, match=reason):
            local_files.read(path, kind)


def test_long_archives_are_summed_up_and_excel_text_is_accepted(tmp_path):
    """The question must stay readable, and Excel writes its text files in UTF-16."""
    (tmp_path / "g.zip").write_bytes(zipped(*[f"f{i}" for i in range(35)]))
    assert local_files.read(str(tmp_path / "g.zip"), "gerber").detail.endswith("and 5 more")
    (tmp_path / "b.csv").write_bytes("a,b".encode("utf-16"))
    assert local_files.read(str(tmp_path / "b.csv"), "bom").file_type == "BOM"


# ---- Parts: the "Components" tab, which an attached BOM does not fill

BOM = "Comment,Designator,LCSC Part #\n1k,\"R1,R2\",C1234\n10u,C1,C5678\n"
CABLE = {"name": "Fibre module", "number": "X-1", "quantity": 2, "note": "bought elsewhere"}


def test_parts_fill_both_lists_after_consent(site):
    """The quantities come from the designators, times the boards; the user sees every line first."""
    site.add("a", "Alpha")
    form = Form(True)
    result = run(server.add_project_parts(form, "a", BOM, 3, [CABLE]))
    assert result["status"] == "done" and result["missing"] == []
    assert {p["code"]: p["quantity"] for p in result["parts"]} == {"C1234": 6, "C5678": 3}
    assert result["other_parts"][0]["name"] == "Fibre module" and result["other_parts"][0]["quantity"] == 2
    assert "6 x C1234" in form.messages[0] and "2 x Fibre module X-1" in form.messages[0]
    # One call for the catalogue parts, one per other part, and nothing towards the cart.
    assert site.paths() == [api.PROJECT_PARTS_ADD_PATH, api.OTHER_PARTS_ADD_PATH]
    assert run(server.project_details("a"))["parts"] == result["parts"]


def test_parts_already_listed_are_left_alone(site):
    """A second run must neither double a quantity nor change one that the user edited on the website."""
    site.add("a", "Alpha")
    run(server.add_project_parts(Form(True), "a", BOM, 1, [CABLE]))
    site.writes.clear()
    again = run(server.add_project_parts(Form(True), "a", BOM, 9, [CABLE]))
    assert again["status"] == "nothing_to_add" and site.writes == []
    assert {"code": "C1234", "asked": 18, "in_project": 2} in again["already_listed"]


@pytest.mark.parametrize("answer, status", [("cancel", "declined"), (None, "needs_confirmation")])
def test_parts_need_approval(site, answer, status):
    """Same rule as for every change of the account."""
    site.add("a", "Alpha")
    assert run(server.add_project_parts(Form(answer), "a", BOM))["status"] == status and site.writes == []


def test_part_skipped_by_the_site_is_reported(site):
    """The site gives no error for a code it does not know, so only the comparison can tell."""
    site.add("a", "Alpha")
    result = run(server.add_project_parts(Form(True), "a", BOM.replace("C5678", "C404")))
    assert result["status"] == "partial" and result["missing"] == ["C404"]


def test_parts_stop_at_the_first_failure(site):
    """After a lost answer nothing more is sent, and the account says what was done."""
    site.add("a", "Alpha")
    site.lost.add(api.PROJECT_PARTS_ADD_PATH)
    result = run(server.add_project_parts(Form(True), "a", BOM, 1, [CABLE]))
    assert result["status"] == "partial" and result["missing"] == ["Fibre module"] and result["note"] == "lost"


@pytest.mark.parametrize("other", [{"name": ""}, {"name": "x" * 151}, {"name": "a", "quantity": 0},
                                   {"name": "a", "quantity": True}, {"name": "a", "maker": "b"}])
def test_bad_other_parts_are_refused(site, other):
    """A misspelt field is refused rather than lost."""
    site.add("a", "Alpha")
    with pytest.raises(projects.ProjectError):
        run(server.add_project_parts(Form(True), "a", other_parts=[other]))
    assert site.writes == []


def test_parts_of_a_project_shared_for_reading_are_refused(site):
    """The site would refuse it as well, but later and less clearly."""
    site.add("a", "Alpha", permission="VIEWER")
    with pytest.raises(projects.ProjectError):
        run(server.add_project_parts(Form(True), "a", BOM))
