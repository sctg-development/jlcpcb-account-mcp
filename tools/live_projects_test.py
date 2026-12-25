"""Try the project tools on the REAL account, with invented files. It writes to the account: ask the owner first.

    uv run python tools/live_projects_test.py --write-to-my-account

Why it exists: the endpoints were read in the code of the website, and only a real run proves them. It creates
ONE project with a name nobody uses, changes it, sends five small invented files, and deletes that project by the id
received at its creation. It touches no other project, and it neither orders nor fills a cart.

Not part of ``pytest``. Without the option it only prints the list of the writes. Ids are not printed, so
the output can be shown.
"""

from __future__ import annotations

import argparse
import io
import struct
import sys
import tempfile
import zipfile
import zlib
from datetime import datetime
from pathlib import Path

from jlcpcb_account_mcp import local_files, projects
from jlcpcb_account_mcp.client import JlcClient

WRITES = """createProject             1  the test project
modifyProject             2  new name and description, then the picture
updateProjectStatus       3  archive, make active, archive again before the deletion
getUploadFileUrl          5  Gerber, BOM, CPL, one document, one picture
PUT to the storage        5  the content of these five files
updateFileUploadSucceed   5
checkOrReUploadBomCplFile 2  BOM, CPL
uploadProjectFile         4  Gerber, BOM, CPL, document
noticeDFMAnalyze          1  analysis of the Gerber file (not an order)
updateProjectStatus       1  with deletedFlag: deletes the test project"""


# The files are generated rather than stored: nobody can then replace them by a real board without
# the change being visible here, and the repository keeps no binary file.
def _gerber(shapes: str) -> str:
    """Smallest valid Gerber layer: millimetres, one round aperture, then ``shapes``."""
    return f"%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.200000*%\nD10*\n{shapes}M02*\n"


def make_files(folder: Path) -> dict[str, str]:
    """Write the invented files: a 20 x 20 mm board with two pads and one hole, and what goes with it."""
    outline = _gerber("X0Y0D02*\nX20000000Y0D01*\nX20000000Y20000000D01*\nX0Y20000000D01*\nX0Y0D01*\n")
    # Two flashes are enough for the site to recognise a copper layer.
    pads = _gerber("X8000000Y10000000D03*\nX12000000Y10000000D03*\n")
    # The usual extensions: JLCPCB recognises the layers by them.
    layers = {"test.gko": outline, "test.gtl": pads, "test.gbl": pads, "test.gts": pads, "test.gbs": pads,
              "test.drl": "M48\nMETRIC,TZ\nT1C0.600\n%\nG90\nT1\nX4.0Y4.0\nM30\n"}
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in layers.items():
            z.writestr(name, text)

    def chunk(kind: bytes, data: bytes) -> bytes:
        """One block of a PNG file: length, kind, data, checksum."""
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    # A plain grey square: the PNG is written by hand to avoid a dependency for one picture.
    side = 120
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 0, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress((b"\x00" + b"\x90" * side) * side)) + chunk(b"IEND", b""))
    # The LCSC column is empty on purpose: no real part can be matched, reserved or bought.
    content = {"gerber": ("live-test-gerber.zip", archive.getvalue()),
               "bom": ("live-test-bom.csv", b"Comment,Designator,Footprint,LCSC Part #\n1k,R1,0603,\n"),
               "cpl": ("live-test-cpl.csv", b"Designator,Mid X,Mid Y,Layer,Rotation\nR1,10mm,10mm,Top,0\n"),
               "document": ("live-test-notes.zip", _zip_of("notes.txt", "Invented file of a test.\n")),
               "image": ("live-test-card.png", png)}
    for name, data in content.values():
        (folder / name).write_bytes(data)
    return {kind: str(folder / name) for kind, (name, _) in content.items()}


def _zip_of(name: str, text: str) -> bytes:
    """Archive with one text file."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr(name, text)
    return buffer.getvalue()


def main() -> int:
    """Run the scenario; exit code 0 only when every step was seen in the account and the project is gone."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write-to-my-account", action="store_true")
    if not parser.parse_args().write_to_my_account:
        print("Nothing done. With --write-to-my-account, these calls are sent:\n" + WRITES)
        return 2
    # The functions behind the tools are called directly: their forms need an assistant, and the option of the
    # command line is the consent of the owner here.
    client, failures = JlcClient(), []

    def step(label: str, result: dict, wanted: str) -> bool:
        """Print one verdict and remember a failure. The following steps still run: each proves another endpoint."""
        good = result["status"] == wanted
        print(f"{'PASS' if good else 'FAIL'}  {label}: {result['status']} {result.get('note', '')}".rstrip())
        if not good:
            failures.append(label)
        return good

    # The time makes the name unique, so that it cannot be taken for a project of the owner.
    name = f"MCP live test {datetime.now():%Y%m%d-%H%M%S}"
    created = projects.create_project(client, projects.plan_create(client, name, "Invented, to be deleted"))
    if not step("create", created, "created"):
        print(f"Look for a project named {name!r} on the website and delete it by hand if it is there.")
        return 1
    project_id = created["project"]["id"]
    try:
        # Texts and archiving use two endpoints: one request with both proves the two calls and their order.
        plan = projects.plan_update(client, project_id, name + " b", "Changed", True)
        step("rename, describe, archive", projects.update_project(client, plan), "done")
        step("make active", projects.update_project(client, projects.plan_update(client, project_id, archived=False)), "done")
        with tempfile.TemporaryDirectory() as folder:
            files = {kind: local_files.read(path, kind) for kind, path in make_files(Path(folder)).items()}
            step("picture", projects.set_image(client, projects.plan_image(client, project_id, files["image"]),
                                               files["image"]), "done")
            # Same order as the server: the Gerber first, since the BOM and the CPL need its id.
            board = [files[k] for k in ("gerber", "bom", "cpl", "document")]
            plan = projects.plan_upload(client, project_id, *board[:3], board[3:])
            sent = projects.upload_files(client, plan, board)
            step("Gerber, BOM, CPL, document", sent, "done")
            # "done" only says that no call failed; the list read afterwards shows that the BOM and the CPL are
            # really tied to the Gerber.
            seen = sent.get("project_files") or []
            whole = len(seen) == 2 and any(f["type"] == "GERBER" and f["has_bom"] and f["has_cpl"] for f in seen)
            step("files seen in the project", {"status": "seen" if whole else "different"}, "seen")
    except Exception as exc:  # the project must still be deleted
        step("unexpected error", {"status": type(exc).__name__, "note": str(exc)}, "none")
    finally:
        # By the id of the project created above, never by name.
        try:
            gone = projects.delete_project(client, projects.plan_delete(client, project_id))
        except Exception as exc:  # say it clearly: a trace would hide that a project is left behind
            gone = {"status": type(exc).__name__, "note": str(exc)}
        if not step("delete", gone, "deleted"):
            print(f"Delete the project whose name starts with {name!r} by hand on the website.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
