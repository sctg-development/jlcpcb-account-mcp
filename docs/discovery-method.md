# Discovery method

The endpoints are internal and may change without notice. To re-discover them:

1. Start Edge with a dedicated profile:
   `msedge.exe --remote-debugging-port=9222 --user-data-dir=%TEMP%\edge-jlc`
   and log in to jlcpcb.com.
2. Open the page whose data you want (e.g. *My Inventory*, or
   `https://jlcpcb.com/parts/componentSearch?searchTxt=C105637`).
3. Run `tools/cdp-capture.ps1 -OutDir <dir> -Seconds N [-NoReload]`.
   With `-NoReload`, click filters in the UI during the capture window.
   The script writes `index.json` (url, method, POST body, size, number of
   `C123456` codes in the response) and one `rNN.json` per response.
4. Sort `index.json` by `codes` and look at the POST bodies.
5. Replay with `tools/run.ps1 <script.js> <out>` — the JS runs inside the tab
   so the session cookies are used automatically. No special header is needed.

## Pitfalls met while building the tooling

* Windows PowerShell 5.1 collapses a top-level JSON array returned by
  `Invoke-RestMethod` into one object: use `ConvertFrom-Json` on the raw text.
* A timed-out `ReceiveAsync().Wait(ms)` must not be followed by a second
  `ReceiveAsync` on the same WebSocket: keep one pending receive task.
* Non-ASCII characters (e.g. `Ω`) in JS files are corrupted when read with
  `Get-Content` without `-Encoding UTF8`. Prefer `\u03a9` escapes in JS.
* `ConvertTo-Json` serialises a `Get-Content -Raw` string as an object:
  cast with `[string]`.
