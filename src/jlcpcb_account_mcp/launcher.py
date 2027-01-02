# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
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

# Executable names looked up on the PATH, as (display name, executable), in order of preference.
_PATH_NAMES = (("Microsoft Edge", "msedge"), ("Microsoft Edge", "microsoft-edge"), ("Google Chrome", "chrome"),
               ("Google Chrome", "google-chrome"), ("Google Chrome", "google-chrome-stable"),
               ("Chromium", "chromium"), ("Chromium", "chromium-browser"), ("Opera", "opera"),
               ("Brave", "brave"), ("Brave", "brave-browser"), ("Vivaldi", "vivaldi"))

# Release channels shipped as separate installs by Edge/Chrome/Brave. Canary/Dev/Beta builds are
# distinct applications with their own names, so they must be listed explicitly: matching only the
# stable name made them invisible (a Mac with Edge Canary was offered Opera instead).
_CHANNELS = ("", " Beta", " Dev", " Canary", " Nightly")

# (display name, macOS app folder base name, macOS executable base name) per browser family, in
# order of preference. The executable inside the bundle carries the same name as the app.
_MACOS_BROWSERS = (("Microsoft Edge", "Microsoft Edge"), ("Google Chrome", "Google Chrome"),
                   ("Chromium", "Chromium"), ("Opera", "Opera"), ("Opera GX", "Opera GX"),
                   ("Brave", "Brave Browser"), ("Vivaldi", "Vivaldi"), ("Arc", "Arc"))

# (display name, relative path under a Windows install root) in order of preference. Channels live
# in sibling folders ("Edge Beta", "Edge SxS" for Canary, "Chrome SxS" for Canary...).
_WINDOWS_BROWSERS = (("Microsoft Edge", r"Microsoft\Edge\Application\msedge.exe"),
                     ("Microsoft Edge Beta", r"Microsoft\Edge Beta\Application\msedge.exe"),
                     ("Microsoft Edge Dev", r"Microsoft\Edge Dev\Application\msedge.exe"),
                     ("Microsoft Edge Canary", r"Microsoft\Edge SxS\Application\msedge.exe"),
                     ("Google Chrome", r"Google\Chrome\Application\chrome.exe"),
                     ("Google Chrome Beta", r"Google\Chrome Beta\Application\chrome.exe"),
                     ("Google Chrome Dev", r"Google\Chrome Dev\Application\chrome.exe"),
                     ("Google Chrome Canary", r"Google\Chrome SxS\Application\chrome.exe"),
                     ("Chromium", r"Chromium\Application\chrome.exe"),
                     ("Opera", r"Programs\Opera\opera.exe"), ("Opera GX", r"Programs\Opera GX\opera.exe"),
                     ("Brave", r"BraveSoftware\Brave-Browser\Application\brave.exe"),
                     ("Brave Beta", r"BraveSoftware\Brave-Browser-Beta\Application\brave.exe"),
                     ("Brave Nightly", r"BraveSoftware\Brave-Browser-Nightly\Application\brave.exe"),
                     ("Vivaldi", r"Vivaldi\Application\vivaldi.exe"))

# (display name, absolute path) of the usual Linux installs, in order of preference.
_LINUX_BROWSERS = (("Microsoft Edge", "/opt/microsoft/msedge/msedge"),
                   ("Microsoft Edge Beta", "/opt/microsoft/msedge-beta/msedge"),
                   ("Microsoft Edge Dev", "/opt/microsoft/msedge-dev/msedge"),
                   ("Google Chrome", "/opt/google/chrome/chrome"),
                   ("Google Chrome Beta", "/opt/google/chrome-beta/chrome"),
                   ("Google Chrome Unstable", "/opt/google/chrome-unstable/chrome"),
                   ("Brave", "/opt/brave.com/brave/brave"), ("Vivaldi", "/opt/vivaldi/vivaldi"))


def _windows_candidates() -> list[tuple[str, Path]]:
    """Usual install locations on Windows as ``(name, path)``, ordered by preference.

    The browser is the outer loop on purpose: Edge lives in "Program Files (x86)" and must win
    over a Chrome found earlier in "Program Files".
    """
    roots = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    return [(name, Path(r) / suffix) for name, suffix in _WINDOWS_BROWSERS for r in roots if r]


def _macos_candidates() -> list[tuple[str, Path]]:
    """Usual install locations on macOS as ``(name, path)``, system then per-user ``~/Applications``.

    Opera, Vivaldi and Arc have no release channel in the usual sense, so only the stable
    name is probed for them; Edge, Chrome and Brave also get Beta/Dev/Canary/Nightly.
    """
    found: list[tuple[str, Path]] = []
    for name, base in _MACOS_BROWSERS:
        channels = _CHANNELS if name in ("Microsoft Edge", "Google Chrome", "Brave", "Chromium") else ("",)
        for channel in channels:
            # Brave names its channels "Brave Browser Beta", Chromium has none: unknown ones simply
            # do not exist on disk and are skipped by the is_file() filter in list_browsers().
            app = f"{base}{channel}"
            for root in (Path("/Applications"), Path.home() / "Applications"):
                found.append((f"{name}{channel}", root / f"{app}.app" / "Contents" / "MacOS" / app))
    return found


def _linux_candidates() -> list[tuple[str, Path]]:
    """Usual install locations on Linux as ``(name, path)``; the PATH lookup covers the rest."""
    return [(name, Path(p)) for name, p in _LINUX_BROWSERS]


def list_browsers() -> list[dict[str, str]]:
    """Return every Chromium-based browser found on this machine, best default first.

    Each entry is ``{"name": ..., "path": ...}``. Install folders are tried first, then the
    PATH; a browser reachable through both is reported once (deduplicated on the resolved
    path). ``JLCPCB_BROWSER`` is not included: it is an override, not a discovery result.
    """
    if sys.platform == "win32":
        candidates = _windows_candidates()
    elif sys.platform == "darwin":
        candidates = _macos_candidates()
    else:
        candidates = _linux_candidates()
    candidates = [c for c in candidates if c[1].is_file()]
    for name, exe in _PATH_NAMES:
        found = shutil.which(exe)
        if found:
            candidates.append((name, Path(found)))
    seen: set[Path] = set()
    result: list[dict[str, str]] = []
    for name, path in candidates:
        key = path.resolve()
        if key not in seen:
            seen.add(key)
            result.append({"name": name, "path": str(path)})
    return result


def find_browser(override: str | None = None) -> Path | None:
    """Return the path of a Chromium-based browser, or ``None`` if none is found.

    ``override`` (or the ``JLCPCB_BROWSER`` environment variable) wins. It may be an
    executable path or a browser name as reported by :func:`list_browsers` (case-insensitive,
    e.g. ``"Microsoft Edge Canary"``). An override that matches nothing returns ``None``
    instead of silently falling back, so the user never gets a browser they did not ask for.
    Without override, the first entry of :func:`list_browsers` is used.
    """
    forced = override or os.environ.get("JLCPCB_BROWSER")
    browsers = list_browsers()
    if forced:
        if Path(forced).is_file():
            return Path(forced)
        wanted = forced.strip().lower()
        return next((Path(b["path"]) for b in browsers if b["name"].lower() == wanted), None)
    return Path(browsers[0]["path"]) if browsers else None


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
