"""JLCPCB projects: list, create, change, delete, and attach files to them (never order).

Each change has two halves. ``plan_...`` reads the account, checks everything and returns what will be
done, in words that can be shown to the user. The second half does it, then READS the account again: the
status returned is what was seen there, not what was hoped.

A write is never sent twice. When its answer is lost, the state read afterwards decides, and when
that does not settle the question the status is ``unknown``.

Endpoints, and what is proven about them: docs/jlcpcb-internal-api.md, section 6.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from .client import (FILE_CHECK_PATH, FILE_DONE_PATH, FILE_URL_PATH, OTHER_PARTS_ADD_PATH, OTHER_PARTS_PATH,
                     PROJECT_ANALYSE_PATH, PROJECT_CREATE_PATH, PROJECT_FILE_ADD_PATH, PROJECT_FILES_PATH,
                     PROJECT_LIST_PATH, PROJECT_MODIFY_PATH, PROJECT_PARTS_ADD_PATH, PROJECT_PARTS_PATH, PROJECT_STATUS_PATH, JlcApiError, JlcError, UnknownOutcome)
from .local_files import LocalFile

ACTIVE, ARCHIVED = "IN_PROGRESS", "ARCHIVED"
# Limits of the form of the website.
MAX_NAME, MAX_DESCRIPTION, MAX_DOCUMENTS = 100, 200, 10
# The four tabs of a project. A BOM and a CPL are not in a tab: they hang on their Gerber file.
FILE_TABS = ("GERBER", "OTHER_FILE", "TDP_FILE", "CNC_FILE")
# Length of each text of an "other part".
MAX_PART_TEXT = 150
# Far above any real account: reaching it means that the paging of the site has changed.
MAX_PAGES = 100
# Refusals of the BOM / CPL check whose meaning is known from the website.
CHECK_CODES = {4003: "it has several worksheets and only the first would be read: save one worksheet per file",
               4004: "it could not be parsed", 4005: "its extension does not match its real format"}


class ProjectError(JlcError):
    """The request cannot be carried out; nothing was changed. The message is meant for the user."""


class _Projects(Protocol):
    """Part of ``JlcClient`` used here, so that the tests can replace it."""

    def post(self, path: str, body: dict[str, Any]) -> Any: ...
    def project_write(self, path: str, body: dict[str, Any] | None = None, *, form: dict[str, str] | None = None,
                      query: dict[str, str] | None = None) -> Any: ...
    def delete_project(self, project_id: str) -> Any: ...
    def upload_bytes(self, url: str, data: bytes, md5_base64: str) -> None: ...


# ---- Reading ---------------------------------------------------------------------------------------


def _all_pages(client: _Projects, path: str, body: dict[str, Any]) -> list[dict[str, Any]]:
    """Every row of a paged list. An incomplete list raises: a deletion is decided on what is read here."""
    rows: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        data = client.post(path, {**body, "pageNum": page})
        rows += data.get("list") or []  # ``list`` is null, not [], when there is nothing
        if page >= (data.get("pages") or 0):
            return rows
    raise ProjectError("JLCPCB returns more pages than expected; the list would be incomplete.")


def _rows(client: _Projects, name: str = "") -> list[dict[str, Any]]:
    """Raw rows of all the projects, active then archived (the site lists them separately)."""
    return [row for status in (ACTIVE, ARCHIVED) for row in _all_pages(client, PROJECT_LIST_PATH, {
        "pageSize": 20, "projectStatus": status, "projectName": name, "sortField": "createTime", "descFlag": True})]


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    """Compact form of a project row."""
    return {"id": row["projectBizKey"], "name": row.get("projectName"), "description": row.get("description") or "",
            "archived": row.get("projectStatus") == ARCHIVED, "permission": row.get("permission"),
            "has_image": bool(row.get("coverAccessId")), "created": row.get("createTime")}


def list_projects(client: _Projects, name_contains: str = "") -> list[dict[str, Any]]:
    """All the projects, archived ones included, whose name contains ``name_contains`` (any case).

    The filter is applied here, not by the site, whose way of matching names is not documented.
    """
    wanted = name_contains.casefold()
    return [p for p in map(_summary, _rows(client)) if wanted in (p["name"] or "").casefold()]


def _find(client: _Projects, project_id: str) -> dict[str, Any]:
    """Raw row of one project, by id only: two projects may have the same name."""
    for row in _rows(client):
        if row["projectBizKey"] == project_id:
            return row
    raise ProjectError(f"No project has the id {project_id!r}. Use list_projects to get the id.")


def _writable(client: _Projects, project_id: str) -> dict[str, Any]:
    """``_find`` for a change: refuses a project shared with the user for reading only."""
    row = _find(client, project_id)
    if row.get("permission") == "VIEWER":
        raise ProjectError(f"You may only look at the project {row.get('projectName')!r}.")
    return row


def project_files(client: _Projects, project_id: str) -> list[dict[str, Any]]:
    """Files of a project, tab after tab. The signed download addresses are left out on purpose."""
    return [{"id": f["projectFileBizKey"], "name": f.get("fileName"), "type": f.get("bizFileType") or tab,
             "has_bom": bool(f.get("bomFile")), "has_cpl": bool(f.get("cplFile")), "created": f.get("createTime")}
            for tab in FILE_TABS for f in _all_pages(client, PROJECT_FILES_PATH, {
                "pageSize": 10, "projectBizKey": project_id, "fileName": "", "bizFileType": tab,
                "sortField": "createTime", "descFlag": True})]


def project_parts(client: _Projects, project_id: str) -> dict[str, list[dict[str, Any]]]:
    """The two lists of the "Components" tab: parts of the JLCPCB catalogue, and parts described by hand.

    The website titles them "Bill of Materials" and "Component Placements". The second title misleads: it holds no
    position, only a name, a reference, a maker, a quantity and a note.
    """
    listed = client.post(PROJECT_PARTS_PATH, {"projectBizKey": project_id}) or []
    others = _all_pages(client, OTHER_PARTS_PATH, {"projectBizKey": project_id, "pageSize": 10, "keyword": ""})
    return {"parts": [{"code": p.get("componentCode"), "name": p.get("componentModelEn") or p.get("componentNameEn"),
                       "quantity": p.get("stockNumber")} for p in listed],
            "other_parts": [{"name": p.get("partName"), "number": p.get("partNumber"), "quantity": p.get("requiredNumber"),
                             "manufacturer": p.get("manufacturer"), "note": p.get("note")} for p in others]}


def project_details(client: _Projects, project_id: str) -> dict[str, Any]:
    """One project with its files and its parts."""
    return {**_summary(_find(client, project_id)), "files": project_files(client, project_id),
            **project_parts(client, project_id)}


# ---- Create and change -----------------------------------------------------------------------------


def _check_text(name: str | None, description: str | None) -> None:
    """Apply the limits of the website's form, and refuse characters that would disguise a name."""
    if name is not None and not 1 <= len(name.strip()) <= MAX_NAME:
        raise ProjectError(f"The name must have 1 to {MAX_NAME} characters.")
    if name is not None and not name.isprintable():
        raise ProjectError("The name contains a character that cannot be displayed.")
    if description is not None and len(description) > MAX_DESCRIPTION:
        raise ProjectError(f"The description must have at most {MAX_DESCRIPTION} characters.")


def _refuse_same_name(rows: list[dict[str, Any]], name: str, except_id: str = "") -> None:
    """JLCPCB may accept two projects with one name, but then nobody can tell which one is meant."""
    if any(r.get("projectName") == name and r["projectBizKey"] != except_id for r in rows):
        raise ProjectError(f"A project is already named {name!r} (perhaps an archived one).")


def _settle(write: Callable[[], Any], check: Callable[[], Any]) -> tuple[Any, dict[str, str]]:
    """Send a write once, then read the account, whatever the answer was.

    ``check`` returns something true when the change is visible. Returns what it found, and the failure
    to report when that is not enough: ``refused`` (JLCPCB said no) or ``unknown`` (answer lost, or
    accepted but not visible), with a note.
    """
    status, note = "unknown", ""
    try:
        write()
    except JlcApiError as exc:
        # The account is read even so: a change made of two calls may be half done.
        status, note = "refused", f"JLCPCB refused: {exc}"
    except UnknownOutcome as exc:
        note = str(exc)
    try:
        found = check()
    except JlcError as exc:
        found, note = None, f"{note} The account could not be read afterwards ({exc}).".strip()
    return found, {"status": status, "note": note if status == "refused" else f"{note} {_LOOK}".strip()}


_LOOK = "Not visible in the account yet. Do not repeat the request: look with list_projects first."


def plan_create(client: _Projects, name: str, description: str = "") -> dict[str, Any]:
    """Check a new project. Raises ``ProjectError`` when the name is not valid or already used."""
    _check_text(name, description)
    _refuse_same_name(_rows(client), name.strip())
    return {"name": name.strip(), "description": description}


def create_project(client: _Projects, plan: dict[str, Any]) -> dict[str, Any]:
    """Create the planned project. ``status`` is ``created``, ``refused`` or ``unknown``."""
    # The form of the website sends the current time for both dates when the user leaves them alone.
    now = _iso(datetime.now(timezone.utc))
    body = {"projectName": plan["name"], "coverAccessId": "", "projectPeriod": "", "startTime": now, "endTime": now,
            "description": plan["description"]}
    # The website ignores the answer, so its content is not known: the id is read in the list. The
    # name was free just before, so the project that has it now is the new one.
    found, failure = _settle(lambda: client.project_write(PROJECT_CREATE_PATH, body),
                             lambda: [r for r in _rows(client) if r.get("projectName") == plan["name"]])
    if found:
        return {"status": "created", "project": _summary(found[0])}
    return failure


def _iso(moment: datetime) -> str:
    """Date written as JavaScript does (UTC, milliseconds, final Z), which is what the site sends."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _date(value: Any) -> str:
    """Convert a date of a project row as ``new Date(value)`` does on the website.

    A number is a time in milliseconds; a text without time zone is a local time, except a date
    alone, which JavaScript reads as UTC. Anything else raises rather than writing a wrong date.
    """
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return _iso(datetime.fromtimestamp(value / 1000, timezone.utc))
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return _iso(moment.replace(tzinfo=timezone.utc) if len(value) == 10 else moment)
    except (AttributeError, TypeError, ValueError, OverflowError, OSError) as exc:
        raise ProjectError("The dates of this project have an unknown form; it is left unchanged.") from exc


def _modify_body(row: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """Body of ``modifyProject``: the endpoint replaces the whole form, so every field is sent back.

    A missing field would erase a value of the user, hence the refusal when one is not in the row.
    """
    missing = [k for k in ("projectName", "ownerId", "ownerName", "startTime", "endTime") if row.get(k) is None]
    if missing:
        raise ProjectError(f"JLCPCB no longer returns {', '.join(missing)}; changing the project could erase them.")
    body = {k: row[k] for k in ("projectBizKey", "projectName", "ownerId", "ownerName", "coverAccessId",
                                "projectPeriod", "description", "pinFlag") if k in row}
    return {**body, "startTime": _date(row["startTime"]), "endTime": _date(row["endTime"]), **changes}


def plan_update(client: _Projects, project_id: str, name: str | None = None, description: str | None = None,
                archived: bool | None = None) -> dict[str, Any]:
    """Compare the wanted values with the present ones. ``changes`` maps a field to ``[before, after]``."""
    _check_text(name, description)
    row = _writable(client, project_id)
    before = _summary(row)
    if name is not None:
        name = name.strip()
        _refuse_same_name(_rows(client), name, project_id)
    wanted = {"name": name, "description": description, "archived": archived}
    changes = {k: [before[k], v] for k, v in wanted.items() if v is not None and v != before[k]}
    if "name" in changes or "description" in changes:
        _modify_body(row)  # find a refusal now rather than after the user has agreed
    return {"project": before, "changes": changes}


def update_project(client: _Projects, plan: dict[str, Any]) -> dict[str, Any]:
    """Apply ``plan_update``. ``status`` is ``done``, ``refused`` or ``unknown``, with the project as it is now."""
    project_id = plan["project"]["id"]
    wanted = {k: after for k, (_, after) in plan["changes"].items()}

    def write() -> None:
        texts = {api: wanted[k] for k, api in (("name", "projectName"), ("description", "description")) if k in wanted}
        if texts:
            # Read again: the row must hold the present values of the fields that are not changed.
            client.project_write(PROJECT_MODIFY_PATH, _modify_body(_writable(client, project_id), **texts))
        if "archived" in wanted:
            _set_archived(client, project_id, wanted["archived"])

    after, failure = _settle(write, lambda: _summary(_find(client, project_id)))
    if after and all(after[k] == v for k, v in wanted.items()):
        return {"status": "done", "project": after}
    return {**failure, "project": after}


def _set_archived(client: _Projects, project_id: str, archived: bool) -> None:
    """Archive a project or make it active again."""
    client.project_write(PROJECT_STATUS_PATH, {"projectStatus": ARCHIVED if archived else ACTIVE,
                                               "projectBizKey": project_id})


# ---- Delete ----------------------------------------------------------------------------------------


def _code(*parts: Any) -> str:
    """Short code that changes with ``parts``.

    A client that cannot show a form must send it back. It can only be known by asking for the plan
    first, and it is no longer valid when the content has changed since the user saw it.
    """
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:10]


def plan_delete(client: _Projects, project_id: str) -> dict[str, Any]:
    """Show ONE project, with its files and its parts, before its deletion."""
    project = _summary(_writable(client, project_id))
    files = project_files(client, project_id)
    parts = project_parts(client, project_id)
    return {"project": project, "files": files, **parts,
            "warning": "JLCPCB removes all the data of the project, also its tasks and the access of the team, "
                       "which are not listed here. This cannot be undone.",
            "confirmation_code": _code("delete", project["id"], project["name"], sorted(f["id"] for f in files), parts)}


def delete_project(client: _Projects, plan: dict[str, Any]) -> dict[str, Any]:
    """Delete the planned project. ``status`` is ``deleted``, ``refused`` or ``unknown``.

    The account is read again first: when a file was added since the user agreed, nothing is deleted.
    """
    project_id = plan["project"]["id"]
    now = plan_delete(client, project_id)
    if now["confirmation_code"] != plan["confirmation_code"]:
        raise ProjectError("The project has changed since it was shown; nothing was deleted. Ask again.")

    def write() -> None:
        # The website only offers the deletion of an archived project: the same order is followed.
        if not now["project"]["archived"]:
            _set_archived(client, project_id, True)
        client.delete_project(project_id)

    gone, failure = _settle(write, lambda: all(r["projectBizKey"] != project_id for r in _rows(client)))
    if gone:
        return {"status": "deleted", "project": plan["project"]}
    return {**failure, "note": f"{failure['note']} The project may still exist, perhaps archived."}


# ---- Files -----------------------------------------------------------------------------------------


def plan_upload(client: _Projects, project_id: str, gerber: LocalFile | None = None, bom: LocalFile | None = None,
                cpl: LocalFile | None = None, documents: list[LocalFile] | None = None,
                gerber_file_id: str | None = None) -> dict[str, Any]:
    """Check a set of files for one project. Raises ``ProjectError`` when JLCPCB would refuse the set.

    A BOM and a CPL (placement file) go together, on a Gerber file sent with them or already in the
    project (``gerber_file_id``): it is a rule of the website.
    """
    documents = documents or []
    files = [f for f in (gerber, bom, cpl) if f] + documents
    if not files:
        raise ProjectError("No file was given.")
    if len(documents) > MAX_DOCUMENTS:
        raise ProjectError(f"At most {MAX_DOCUMENTS} documents at a time.")
    if (bom is None) != (cpl is None):
        raise ProjectError("JLCPCB takes a BOM and a placement file (CPL) together. To store a BOM alone, "
                           "send it as a document (.xlsx, .xls or .zip).")
    if bom and (gerber is None) == (gerber_file_id is None):
        raise ProjectError("A BOM belongs to one Gerber file: give either a new one or gerber_file_id.")
    if gerber_file_id and not bom:
        raise ProjectError("gerber_file_id is only used to add a BOM and a CPL to that Gerber file.")
    project = _summary(_writable(client, project_id))
    if gerber_file_id:
        target = [f for f in project_files(client, project_id) if f["id"] == gerber_file_id and f["type"] == "GERBER"]
        if not target:
            raise ProjectError("gerber_file_id is not a Gerber file of this project.")
        if target[0]["has_bom"] or target[0]["has_cpl"]:
            raise ProjectError("This Gerber file already has a BOM or a CPL; they are not replaced.")
    described = [f.describe() for f in files]
    return {"project": project, "files": described, "gerber_file_id": gerber_file_id,
            "confirmation_code": _code("upload", project_id, gerber_file_id, [(f["kind"], f["path"], f["sha256"])
                                                                              for f in described])}


def _store(client: _Projects, file: LocalFile) -> str:
    """Send the content of a file to the storage of JLCPCB; return its index. No project shows it yet."""
    slot = client.project_write(FILE_URL_PATH, {
        "fileType": file.file_type, "fileMd5": file.md5_base64, "fileName": file.name,
        "fileSuffix": file.path.suffix[1:], "fileSize": len(file.data)})
    index = str(slot["fileIndexId"])
    client.upload_bytes(slot["uploadUrl"], file.data, file.md5_base64)
    client.project_write(FILE_DONE_PATH, form={"fileIndexId": index})
    if file.kind in ("bom", "cpl"):
        try:
            client.project_write(FILE_CHECK_PATH, form={"fileIndexId": index, "fileType": file.file_type,
                                                        "fileName": file.name, "multiSheetCheckFlag": "true"})
        except JlcApiError as exc:
            raise ProjectError(f"JLCPCB refuses {file.name}: {CHECK_CODES.get(exc.code, exc)}") from exc
    return index


def upload_files(client: _Projects, plan: dict[str, Any], files: list[LocalFile]) -> dict[str, Any]:
    """Send ``files`` (those of the plan) and attach them to the project.

    All the contents are stored and checked first, so a bad BOM leaves the project untouched. Then
    the files are attached one by one, the Gerber first because the BOM and the CPL need its id. The
    first problem stops everything. ``status`` is ``done``, ``partial`` or ``nothing_attached``;
    ``results`` gives the state of each file: attached, refused, unknown, or not_sent.
    """
    project_id = plan["project"]["id"]
    try:
        stored = [(file, _store(client, file)) for file in files]
    except (JlcError, KeyError, TypeError) as exc:
        return {"status": "nothing_attached", "note": f"The project is unchanged. {exc!s}"}
    results = [{"file": f.name, "kind": f.kind, "status": "not_sent"} for f in files]
    gerber_id, note = plan["gerber_file_id"], ""
    for (file, index), result in zip(stored, results):
        if file.kind in ("bom", "cpl") and not gerber_id:
            # Without it the BOM would hang on nothing, and guessing which Gerber is the new one is unsafe.
            note = "JLCPCB did not give the id of the Gerber file; add the BOM and the CPL with gerber_file_id."
            break
        form = {"fileIndexId": index, "projectFileType": file.file_type, "projectBizKey": project_id}
        if file.kind in ("bom", "cpl"):
            form["projectFileBizKey"] = gerber_id
        try:
            answer = client.project_write(PROJECT_FILE_ADD_PATH, form=form)
        except JlcError as exc:
            result["status"], note = "unknown" if isinstance(exc, UnknownOutcome) else "refused", str(exc)
            break
        result["status"] = "attached"
        if file.kind == "gerber":
            gerber_id = answer if isinstance(answer, str) else None
    done = all(r["status"] == "attached" for r in results)
    if done and any(f.kind == "bom" for f in files):
        note = _analyse(client, gerber_id)
    try:
        present: Any = project_files(client, project_id)
    except JlcError as exc:
        present, note = None, f"{note} The files could not be listed ({exc}).".strip()
    return {"status": "done" if done else "partial", "results": results, "note": note, "project_files": present}


def _analyse(client: _Projects, gerber_id: str) -> str:
    """Ask for the manufacturing analysis, as the website does once the three files are there.

    It is not an order. A failure only delays the analysis, so it becomes a note, not an error.
    """
    try:
        client.project_write(PROJECT_ANALYSE_PATH, query={"projectFileBizKey": gerber_id})
        return ""
    except JlcError as exc:
        return f"The files are attached, but their analysis was not confirmed ({exc})."


def plan_image(client: _Projects, project_id: str, image: LocalFile) -> dict[str, Any]:
    """Check the picture of a project card. A project has one picture: the present one is replaced."""
    row = _writable(client, project_id)
    _modify_body(row)
    described = image.describe()
    return {"project": _summary(row), "files": [described],
            "confirmation_code": _code("image", project_id, described["path"], described["sha256"])}


def set_image(client: _Projects, plan: dict[str, Any], image: LocalFile) -> dict[str, Any]:
    """Store the picture, then make it the cover of the project."""
    project_id = plan["project"]["id"]
    try:
        index = _store(client, image)
    except (JlcError, KeyError, TypeError) as exc:
        return {"status": "nothing_attached", "note": f"The project is unchanged. {exc!s}"}

    def write() -> None:
        client.project_write(PROJECT_MODIFY_PATH, _modify_body(_writable(client, project_id), coverAccessId=index))

    row, failure = _settle(write, lambda: _find(client, project_id))
    if row and str(row.get("coverAccessId")) == index:
        return {"status": "done", "project": _summary(row)}
    return failure


# ---- Parts (tab "Components") ----------------------------------------------------------------------


def _other_part(part: dict[str, Any]) -> dict[str, Any]:
    """One part described by hand, checked and completed. Raises ``ProjectError`` on a bad field."""
    unknown = set(part) - {"name", "number", "manufacturer", "quantity", "note"}
    if unknown:
        # Ignoring a misspelt field would lose what the user wrote in it.
        raise ProjectError(f"Unknown field of a part: {', '.join(sorted(unknown))}.")
    checked = {k: str(part.get(k) or "").strip() for k in ("name", "number", "manufacturer", "note")}
    if not checked["name"] or any(len(text) > MAX_PART_TEXT for text in checked.values()):
        raise ProjectError(f"Each other part needs a name, and its texts have at most {MAX_PART_TEXT} characters.")
    quantity = part.get("quantity", 1)
    if type(quantity) is not int or quantity < 1:
        raise ProjectError(f"{checked['name']}: the quantity must be a whole number, 1 or more.")
    return {**checked, "quantity": quantity}


def plan_parts(client: _Projects, project_id: str, parts: dict[str, int] | None = None,
               other_parts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Check the parts to add to the two lists of a project (see ``project_parts``).

    ``parts``: LCSC code -> quantity. What is already listed is never added again nor changed, so a second run after a
    lost answer is harmless; it is returned in ``already_listed``, with the quantity of the account.
    """
    for code, quantity in (parts or {}).items():
        if not re.fullmatch(r"C\d{3,9}", code) or type(quantity) is not int or quantity < 1:
            raise ProjectError(f"{code}: an LCSC code (C1234) and a quantity of 1 or more are expected.")
    wanted = [_other_part(p) for p in other_parts or []]
    # Two lines with the same name and reference could not be told apart when the account is read afterwards.
    if len({(p["name"], p["number"]) for p in wanted}) < len(wanted):
        raise ProjectError("Two other parts have the same name and number: group them, with the total quantity.")
    project = _summary(_writable(client, project_id))
    present = project_parts(client, project_id)
    codes = {p["code"]: p["quantity"] for p in present["parts"]}
    known = {(p["name"], p["number"] or "") for p in present["other_parts"]}
    return {"project": project,
            "parts": {c: q for c, q in (parts or {}).items() if c not in codes},
            "other_parts": [p for p in wanted if (p["name"], p["number"]) not in known],
            "already_listed": [{"code": c, "asked": q, "in_project": codes[c]} for c, q in (parts or {}).items() if c in codes]
            + [{"name": p["name"], "number": p["number"]} for p in wanted if (p["name"], p["number"]) in known]}


def add_parts(client: _Projects, plan: dict[str, Any]) -> dict[str, Any]:
    """Add the planned parts, then compare the lists of the account with the plan.

    ``status`` is ``done``, or ``partial`` with the parts not seen in ``missing``. These lists are notes in the
    project: the cart, the inventory and the orders are not touched.
    """
    project_id, notes = plan["project"]["id"], []
    now = _iso(datetime.now(timezone.utc))
    writes: list[tuple[str, dict[str, Any]]] = []
    if plan["parts"]:
        writes.append((PROJECT_PARTS_ADD_PATH, {"projectBizKey": project_id, "componentItems": [
            {"componentCode": code, "stockNumber": quantity} for code, quantity in plan["parts"].items()]}))
    # Same fields as the form of the website; it has no call for several of these parts at once.
    writes += [(OTHER_PARTS_ADD_PATH, {
        "otherPartsBizKey": "", "projectBizKey": project_id, "customerId": "", "partName": p["name"], "partNumber": p["number"],
        "img": "", "manufacturer": p["manufacturer"], "requiredNumber": p["quantity"], "stockNumber": 0, "note": p["note"],
        "createTime": now, "updateTime": now}) for p in plan["other_parts"]]
    for path, body in writes:
        try:
            client.project_write(path, body)
        except JlcError as exc:
            # Stop here: what follows would probably fail too, and the lists read below tell what was done.
            notes.append(str(exc))
            break
    present = project_parts(client, project_id)
    codes = {p["code"]: p["quantity"] for p in present["parts"]}
    others = {(p["name"], p["number"] or "", p["quantity"]) for p in present["other_parts"]}
    # The quantity is compared too: a part listed with another quantity is not what was asked.
    missing = [c for c, q in plan["parts"].items() if codes.get(c) != q]
    missing += [p["name"] for p in plan["other_parts"] if (p["name"], p["number"], p["quantity"]) not in others]
    return {"status": "partial" if missing else "done", "missing": missing, "note": " ".join(notes), **present}
