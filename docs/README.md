# JLCPCB inventory & catalogue tooling — design manual

This project reads the user's JLCPCB parts inventory and the JLCPCB parts
catalogue (price, MOQ, stock) through the **internal, undocumented** JSON API
used by jlcpcb.com. JLCPCB's official API only exposes the account balance.

| Document | Content |
|---|---|
| [jlcpcb-internal-api.md](jlcpcb-internal-api.md) | Endpoints, request/response shapes, quirks, search recipes |
| [discovery-method.md](discovery-method.md) | How the endpoints were found (CDP capture) and how to re-discover them if they change |

Language: English (project convention).

## Repository layout

| Path | Role |
|---|---|
| `tools/cdp-capture.ps1` | Attaches to a tab of a dedicated Edge profile (port 9222) and saves XHR/fetch responses (no headers/cookies). |
| `tools/run.ps1` | Runs a JS async expression inside the jlcpcb tab (same-origin, uses the logged-in session) and saves the string result. |
| `tools/inv.js`, `tools/cat.js` | Inventory dump; catalogue price lookup for every inventory part. |
| `tools/query_resistor_example.js` | Worked example: 1k / 0603 / >=75 mW / in stock. |
| `tools/q4.js`, `tools/q6.js` | Experiments about what the list endpoint accepts (kept as evidence). |
| `jlc-probe.js` | Pure browser-console variant (paste into DevTools) that records fetch/XHR and ranks parts-list responses. |
| `data/` | Snapshots of the user's own data. **Git-ignored, never publish.** |

## Security notes

* The Edge instance is started with `--remote-debugging-port=9222` and a
  **dedicated profile** (`--user-data-dir`) so only the jlcpcb session is exposed.
  Close it when finished: any local process can drive it while it is open.
* Scripts never persist request headers, cookies or tokens.
* All calls are read-only and throttled (800 ms between requests).
