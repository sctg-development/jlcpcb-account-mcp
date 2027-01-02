# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Tests for browser discovery (no browser is ever started)."""

from pathlib import Path

from jlcpcb_account_mcp import launcher


def test_macos_edge_canary_is_listed_before_opera(monkeypatch, tmp_path):
    """Regression: Edge Canary used to be invisible, so Opera was proposed instead."""
    # Empty files are enough: the browsers are searched for, never started.
    for app in ("Microsoft Edge Canary", "Opera"):
        exe = tmp_path / f"{app}.app" / "Contents" / "MacOS" / app
        exe.parent.mkdir(parents=True)
        exe.touch()
    # The system, the folders and the PATH are replaced: the browsers of this computer must not change the result.
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(launcher, "_macos_candidates",
                        lambda: [(n, tmp_path / f"{n}.app" / "Contents" / "MacOS" / n)
                                 for n in ("Microsoft Edge Canary", "Opera")])
    monkeypatch.setattr(launcher.shutil, "which", lambda _: None)
    assert [b["name"] for b in launcher.list_browsers()] == ["Microsoft Edge Canary", "Opera"]
    assert launcher.find_browser("microsoft edge canary").name == "Microsoft Edge Canary"
    # A name that is not installed gives nothing, rather than the first browser of the list.
    assert launcher.find_browser("Nope") is None
