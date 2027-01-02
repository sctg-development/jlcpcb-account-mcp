# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Record the JSON API calls a jlcpcb.com tab makes while YOU click around (cross-platform).

Python twin of ``cdp-capture.ps1``. Usage::

    uv run python tools/cdp_capture.py data/cart-capture --seconds 180 [--match /api/]

Why: the cart endpoints are internal and undocumented; the reliable way to find
them is to watch the website do it. Do the action by hand in the debugging
browser (search a part, click "add to cart"...) while this runs.

Privacy: only URL, method, POST body, status and response body are saved. Request
and response HEADERS (cookies, tokens) are never read, and the output folder
(``data/``) is git-ignored.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

from websockets.sync.client import connect


def main() -> None:
    """Listen for the given time, write one file for each response, then ``index.json`` that lists the calls.

    Needs a browser already started with its debugging port open (``--port``). Ctrl+C loses the index, not the
    responses.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--seconds", type=int, default=120)
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--match", default="/api/", help="only keep URLs containing this text")
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    # Browser-level connection: new tabs opened by the site (e.g. target=_blank) are auto-attached,
    # which a single-tab connection would miss.
    version = json.load(urllib.request.urlopen(f"http://127.0.0.1:{args.port}/json/version", timeout=5))
    pending: dict[tuple[str, str], dict] = {}   # (sessionId, requestId) -> request info
    index: list[dict] = []
    calls: dict[int, tuple[str, str]] = {}      # our command id -> pending key
    next_id = [100]

    def send(ws, method, params=None, session=None) -> int:
        """Send one command and return its id: the answer comes later, among the events, with the same id."""
        next_id[0] += 1
        msg = {"id": next_id[0], "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        ws.send(json.dumps(msg))
        return next_id[0]

    # No size limit: a list of parts can be larger than what the library accepts by default.
    with connect(version["webSocketDebuggerUrl"], max_size=None) as ws:
        send(ws, "Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True})
        send(ws, "Target.setDiscoverTargets", {"discover": True})
        deadline = time.monotonic() + args.seconds
        while time.monotonic() < deadline:
            try:
                # A short wait, so that the end of the recording is respected even when the tabs are silent.
                msg = json.loads(ws.recv(timeout=1))
            except TimeoutError:
                continue
            method, p, sess = msg.get("method"), msg.get("params", {}), msg.get("sessionId")
            if method == "Target.attachedToTarget":
                info = p["targetInfo"]
                if info["type"] == "page":
                    print("attached to tab:", info["url"][:80], flush=True)
                    send(ws, "Network.enable", {}, p["sessionId"])
                    print("", end="")
            elif method == "Target.targetDiscovered" and p["targetInfo"]["type"] == "page":
                # Pages that already existed are not auto-attached: attach explicitly.
                send(ws, "Target.attachToTarget", {"targetId": p["targetInfo"]["targetId"], "flatten": True})
            elif method == "Network.requestWillBeSent" and args.match in p["request"]["url"] \
                    and p["request"]["method"] != "OPTIONS" and "analytics" not in p["request"]["url"]:
                pending[(sess, p["requestId"])] = {"url": p["request"]["url"], "method": p["request"]["method"],
                                                   "post": p["request"].get("postData")}
            # The body can only be asked for once it has arrived completely, not when the request leaves.
            elif method == "Network.loadingFinished" and (sess, p["requestId"]) in pending:
                calls[send(ws, "Network.getResponseBody", {"requestId": p["requestId"]}, sess)] = (sess, p["requestId"])
            elif msg.get("id") in calls:
                info = pending.pop(calls.pop(msg["id"]))
                body = msg.get("result", {}).get("body", "")
                n = len(index) + 1
                (args.out_dir / f"r{n:02d}.json").write_text(body, encoding="utf-8")
                index.append({"n": n, "method": info["method"], "url": info["url"], "post": info["post"],
                              "size": len(body)})
                print(f"r{n:02d} {info['method']} {info['url'].split('?')[0][-90:]}", flush=True)
    (args.out_dir / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")
    print("saved", len(index), "calls to", args.out_dir)


if __name__ == "__main__":
    main()
