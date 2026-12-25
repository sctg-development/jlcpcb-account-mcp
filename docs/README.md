# JLCPCB inventory & catalogue tooling — design manual

This project reads the user's JLCPCB parts inventory and the JLCPCB parts
catalogue (price, MOQ, stock), fills the parts cart and manages the projects through the **internal, undocumented** JSON API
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
| `tools/cdp_capture.py` | Cross-platform capture of the API calls of **all** tabs (new tabs included) while you click; used to find the cart endpoints. |
| `tools/run.ps1` | Runs a JS async expression inside the jlcpcb tab (same-origin, uses the logged-in session) and saves the string result. |
| `tools/inv.js`, `tools/cat.js` | Inventory dump; catalogue price lookup for every inventory part. |
| `tools/query_resistor_example.js` | Worked example: 1k / 0603 / >=75 mW / in stock. |
| `tools/q4.js`, `tools/q6.js` | Experiments about what the list endpoint accepts (kept as evidence). |
| `tools/live_projects_test.py` | Tries the project tools on the real account with invented files, then deletes its test project. **Writes to the account**: only with the owner's agreement. |
| `jlc-probe.js` | Pure browser-console variant (paste into DevTools) that records fetch/XHR and ranks parts-list responses. |
| `data/` | Snapshots of the user's own data. **Git-ignored, never publish.** |

## Code layout (`src/jlcpcb_account_mcp/`)

| Module | Role |
|---|---|
| `client.py` | CDP client; read allow-list, and five separate doors for the writes: `write` (cart), `project_write`, `delete_project`, `upload_bytes`, `dfm_copy`. `dfm_site` opens jlcdfm.com in a tab of its own |
| `projects.py` | Projects: list, plan then apply each change, attach files, delete; reads the account after each write (API doc, section 6) |
| `dfm.py` | Gerber analysis on jlcdfm.com: layers recognised, board measured, remarks with their real count (API doc, section 7) |
| `local_files.py` | Checks of a file before it leaves the computer (path, extension, size, first bytes, content of an archive) |
| `cache.py` / `cached.py` | SQLite cache and the live-first / cache-fallback policy (see API doc, section 5) |
| `cart.py` | View the cart (paged), read saved lists, plan and add lines (also from a BOM) |
| `catalog.py`, `inventory.py`, `bom.py`, `datasheets.py`, `launcher.py`, `server.py` | Search, inventory, BOM analysis, datasheets, browser start, MCP tools |

## Security notes

* The Edge instance is started with `--remote-debugging-port=9222` and a
  **dedicated profile** (`--user-data-dir`) so only the jlcpcb session is exposed.
  Close it when finished: any local process can drive it while it is open.
* Scripts never persist request headers, cookies or tokens.
* All calls are throttled (800 ms between requests) and read-only, except **add to cart** and the
  **project tools**, which the user must approve each time (exact list, files or project shown); nothing is ever
  ordered or paid by this project.
* The DFM report copies a file from jlcpcb.com to jlcdfm.com (same company, same login), after approval. Only the tab opened
  for it is used there, and it is closed even after an error.
* An uploaded file cannot be called back. It is read once: the bytes sent are those that were checked and shown. They
  go to the storage address given by JLCPCB, without the cookies of the session.
* A client that cannot show a form sends back a `confirmation_code` for an upload or a deletion. It depends on the
  content shown, so it is worth nothing for another file or a project that has changed. It proves that the plan
  was read by the assistant, **not** that a person agreed: the assistant is still told to ask.
* A write whose answer is lost is never repeated: the account is read instead, and the status is `unknown` when that
  is not enough.
* The cache holds your inventory in clear text on disk (same sensitivity as `data/`).
