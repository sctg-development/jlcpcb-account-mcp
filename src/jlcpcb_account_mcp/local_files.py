"""Check a file of this computer before it is sent to a JLCPCB project.

A file that leaves the computer cannot be called back, so everything that can be verified is
verified here, before the user is asked: the path is exactly one that was named, the extension,
the size and the first bytes agree with the kind of file expected.

The limits are those of the website (docs/jlcpcb-internal-api.md, section 6).
"""

from __future__ import annotations

import base64
import hashlib
import io
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path

MIB = 1024 * 1024
# The website refuses longer names; the same check here avoids a failure in the middle of an upload.
MAX_NAME = 50

# First bytes of each format. The website reports "extension does not match the actual format" for a
# renamed file, but only after the upload: here the file does not leave the computer.
_ZIP, _RAR, _OLE = b"PK\x03\x04", b"Rar!\x1a\x07", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_SIGNATURES = {".zip": _ZIP, ".rar": _RAR, ".xlsx": _ZIP, ".xls": _OLE, ".pdf": b"%PDF-",
               ".png": b"\x89PNG\r\n\x1a\n", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff"}

# kind -> (extensions, size limit in MiB, ``fileType`` sent to JLCPCB)
KINDS: dict[str, tuple[tuple[str, ...], int, str]] = {
    "gerber": ((".zip", ".rar"), 50, "GERBER"),
    "bom": ((".xls", ".xlsx", ".csv"), 50, "BOM"),
    "cpl": ((".xls", ".xlsx", ".csv"), 50, "CPL"),
    "document": ((".xls", ".xlsx", ".pdf", ".zip", ".rar"), 50, "OTHER_FILE"),
    # The picture of the project card. The website sends it with the type of an ordinary document.
    "image": ((".jpg", ".jpeg", ".png"), 2, "OTHER_FILE"),
}


class FileRefused(ValueError):
    """The file must not be sent; the message says why, in words meant for the user."""


@dataclass(frozen=True)
class LocalFile:
    """A checked file, with its content.

    The bytes are kept so that what is sent is exactly what was checked and approved, even when the
    file changes on the disk while the user reads the question.
    """

    kind: str
    path: Path
    data: bytes
    detail: str = ""

    @property
    def name(self) -> str:
        """Name shown in the project."""
        return self.path.name

    @property
    def file_type(self) -> str:
        """``fileType`` / ``projectFileType`` of the JLCPCB API."""
        return KINDS[self.kind][2]

    @property
    def md5_base64(self) -> str:
        """Checksum in the form required by the ``Content-MD5`` header (base64, not hexadecimal)."""
        return base64.b64encode(hashlib.md5(self.data, usedforsecurity=False).digest()).decode("ascii")

    def describe(self) -> dict[str, object]:
        """What the user has to see before approving. ``sha256`` ties the approval to this content."""
        return {"kind": self.kind, "path": str(self.path), "size_bytes": len(self.data), "detail": self.detail,
                "sha256": hashlib.sha256(self.data).hexdigest()}


def read(path: str, kind: str) -> LocalFile:
    """Read and check one file. ``kind`` is a key of ``KINDS``. Raises ``FileRefused``.

    The path must be absolute, because the working folder of the server is not the one the user has in
    mind. Folders, patterns and links are refused: a link would send another file than the one named.
    """
    file = Path(path).expanduser()
    extensions, limit, _ = KINDS[kind]
    if not file.is_absolute():
        raise FileRefused(f"{path}: give the full path of the file")
    try:
        info = file.lstat()
    except OSError as exc:
        raise FileRefused(f"{path}: cannot be read ({exc.strerror})") from exc
    if stat.S_ISLNK(info.st_mode):
        raise FileRefused(f"{path}: is a link; name the real file")
    if not stat.S_ISREG(info.st_mode):
        raise FileRefused(f"{path}: is not a file")
    extension = file.suffix.lower()
    if extension not in extensions:
        raise FileRefused(f"{file.name}: a {kind} must be one of {', '.join(extensions)}")
    if len(file.name) > MAX_NAME:
        raise FileRefused(f"{file.name}: the name is longer than {MAX_NAME} characters, JLCPCB refuses it")
    # Before reading: a huge file named by mistake must not fill the memory.
    if info.st_size > limit * MIB:
        raise FileRefused(f"{file.name}: larger than the {limit} MiB accepted by JLCPCB")
    try:
        data = file.read_bytes()
    except OSError as exc:
        raise FileRefused(f"{path}: cannot be read ({exc.strerror})") from exc
    if not data:
        raise FileRefused(f"{file.name}: is empty")
    if len(data) > limit * MIB:  # it grew since the first look
        raise FileRefused(f"{file.name}: larger than the {limit} MiB accepted by JLCPCB")
    return LocalFile(kind, file, data, _check_content(file.name, extension, data))


def _check_content(name: str, extension: str, data: bytes) -> str:
    """Compare the content with the extension; return a short description of an archive for the user."""
    if extension == ".csv":
        # A CSV has no signature. UTF-16 is accepted because Excel writes it; a NUL byte otherwise
        # means that the file is not text.
        if not data.startswith((b"\xff\xfe", b"\xfe\xff")) and b"\x00" in data:
            raise FileRefused(f"{name}: is not a text file")
        return ""
    if not data.startswith(_SIGNATURES[extension]):
        raise FileRefused(f"{name}: the content is not a {extension} file")
    if extension != ".zip":
        return ""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [i.filename for i in archive.infolist() if not i.is_dir()]
    except zipfile.BadZipFile as exc:
        raise FileRefused(f"{name}: damaged archive") from exc
    if not names:
        raise FileRefused(f"{name}: the archive is empty")
    # The names are shown because an archive can carry more than the user remembers (sources, notes).
    more = f", and {len(names) - 30} more" if len(names) > 30 else ""
    return f"{len(names)} files: {', '.join(names[:30])}{more}"
