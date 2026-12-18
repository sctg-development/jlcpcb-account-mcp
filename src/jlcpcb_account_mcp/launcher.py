"""Find and start a Chromium-based browser with the DevTools port this server needs.

The server never touches your password or cookies: it drives a browser *you* logged in
with (see ``client.py``). This module only saves you from typing the command line. It is
deliberately conservative, because a browser with ``--remote-debugging-port`` can be
controlled by any local process:

* It never starts anything by itself; ``server.launch_browser`` asks the user first and
  shows the exact command.
* It always uses a **dedicated profile directory** (Chrome >= 136 refuses the debugging
  port on the default profile anyway, and a dedicated profile exposes only JLCPCB).
* It binds the port to ``127.0.0.1`` and never closes or touches a browser it did not start.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

START_URL = "https://jlcpcb.com/"

# Executable names looked up on the PATH, in order of preference.
_PATH_NAMES = ("msedge", "chrome", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
               "opera", "brave", "brave-browser", "vivaldi")


def _windows_candidates() -> list[Path]:
    """Usual install locations on Windows, ordered by preference: Edge, Chrome, Chromium, Opera, others.

    The browser is the outer loop on purpose: Edge lives in "Program Files (x86)" and must win
    over a Chrome found earlier in "Program Files".
    """
    roots = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    suffixes = (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe",
                r"Chromium\Application\chrome.exe", r"Programs\Opera\opera.exe", r"Programs\Opera GX\opera.exe",
                r"BraveSoftware\Brave-Browser\Application\brave.exe", r"Vivaldi\Application\vivaldi.exe")
    return [Path(r) / suffix for suffix in suffixes for r in roots if r]


def _macos_candidates() -> list[Path]:
    """Usual install locations on macOS."""
    apps = ("Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "Google Chrome.app/Contents/MacOS/Google Chrome",
            "Chromium.app/Contents/MacOS/Chromium", "Opera.app/Contents/MacOS/Opera",
            "Brave Browser.app/Contents/MacOS/Brave Browser", "Vivaldi.app/Contents/MacOS/Vivaldi")
    return [Path("/Applications") / a for a in apps]


def find_browser(override: str | None = None) -> Path | None:
    """Return the path of a Chromium-based browser, or ``None`` if none is found.

    ``override`` (or the ``JLCPCB_BROWSER`` environment variable) wins when it points to a
    file, so a user with an unusual install can still use the tool. Otherwise the usual
    install folders are tried, then the PATH.
    """
    forced = override or os.environ.get("JLCPCB_BROWSER")
    if forced:
        return Path(forced) if Path(forced).is_file() else None
    if sys.platform == "win32":
        candidates = _windows_candidates()
    elif sys.platform == "darwin":
        candidates = _macos_candidates()
    else:
        candidates = []
    for path in candidates:
        if path.is_file():
            return path
    for name in _PATH_NAMES:
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def default_profile_dir() -> Path:
    """Dedicated profile folder, kept between sessions so the JLCPCB login is remembered."""
    forced = os.environ.get("JLCPCB_PROFILE_DIR")
    if forced:
        return Path(forced)
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "jlcpcb-account-mcp" / "browser-profile"


def window_name() -> str:
    """Profile name shown by the browser, so the window with the open debugging port stands out."""
    return os.environ.get("JLCPCB_WINDOW_NAME", "JLCPCB MCP - debug port open")


def seed_profile(profile: Path) -> None:
    """Give a *new* profile a recognisable name and a dark scheme (never touches an existing one).

    Chromium reads ``Default/Preferences`` at start-up. We write it only when it does not exist yet,
    so we never overwrite what the browser (or the user) saved later. ``JLCPCB_WINDOW_COLOR``
    (``#RRGGBB``) sets the theme colour; browsers that ignore these keys simply keep their defaults.
    """
    prefs = profile / "Default" / "Preferences"
    if prefs.exists():
        return
    theme: dict = {"color_scheme2": 2}  # 2 = dark
    color = os.environ.get("JLCPCB_WINDOW_COLOR", "#B00020").lstrip("#")
    try:
        rgb = int(color, 16)
        theme["user_color2"] = (0xFF000000 | rgb) - (1 << 32)  # signed ARGB, as Chromium stores it
    except ValueError:
        pass
    prefs.parent.mkdir(parents=True, exist_ok=True)
    prefs.write_text(json.dumps({"profile": {"name": window_name()}, "browser": {"theme": theme}}), encoding="utf-8")


def build_command(browser: Path, port: int, profile: Path) -> list[str]:
    """Return the argument list that starts the browser for this server."""
    return [str(browser), f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile}", "--force-dark-mode", "--no-first-run", "--no-default-browser-check",
            START_URL]


def debug_port_answers(port: int, timeout: float = 2.0) -> bool:
    """Return True if something already serves the DevTools protocol on ``port`` (localhost)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as r:
            return "webSocketDebuggerUrl" in json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError):
        return False


def start_browser(command: list[str], port: int, wait_seconds: float = 20.0) -> subprocess.Popen:
    """Start ``command`` detached and wait until the DevTools port answers.

    Raises ``TimeoutError`` if the port does not answer in ``wait_seconds``. The process is
    not killed on failure: it may just be slow, and closing windows is the user's call.
    """
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    process = subprocess.Popen(command, **kwargs)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if debug_port_answers(port):
            return process
        time.sleep(0.5)
    raise TimeoutError(f"The browser was started but port {port} did not answer within {wait_seconds:.0f}s")
