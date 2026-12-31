# JLCPCB inventory & catalogue tooling — design manual

This project reads the user's JLCPCB parts inventory and the JLCPCB parts
catalogue (price, MOQ, stock) through the **internal, undocumented** JSON API
used by jlcpcb.com. It also asks JLCCNC for prices of machined parts and JLCDFM for a
manufacturing check of a board, and reads the price of an assembled board. JLCPCB's official API only exposes the account balance.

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
| `jlc-probe.js` | Pure browser-console variant (paste into DevTools) that records fetch/XHR and ranks parts-list responses. |
| `data/` | Snapshots of the user's own data. **Git-ignored, never publish.** |

## Code layout (`src/jlcpcb_account_mcp/`)

| Module | Role |
|---|---|
| `client.py` | CDP client. A `Site` names an origin and its allowed endpoints, one list per kind of call (`post`, `get`, `write`, `upload`). Add to cart is the only `write` |
| `cnc.py` | JLCCNC: materials, finishes, upload of a STEP file, quote. No cart endpoint in its `Site`, on purpose |
| `dfm.py` | JLCDFM: upload of a Gerber archive, run of the check in the page, summary in millimetres |
| `quote.py` | Price of a board, bare or assembled. Drives the quote page and reads the answers it receives. `_BUTTONS` lists what it may press |
| `placement.py` | Angles of the parts: pads of the catalogue against pads of the KiCad board. Pure calculation, no network |
| `cache.py` / `cached.py` | SQLite cache and the live-first / cache-fallback policy (see API doc, section 5) |
| `orders.py` | Past orders and download of their files. Personal data and amounts are dropped before the answer |
| `cart.py` | View the cart (paged), read saved lists, plan and add lines (also from a BOM) |
| `catalog.py`, `inventory.py`, `bom.py`, `datasheets.py`, `launcher.py`, `server.py` | Search, inventory, BOM analysis, datasheets, browser start, MCP tools |

## Security notes

* The Edge instance is started with `--remote-debugging-port=9222` and a
  **dedicated profile** (`--user-data-dir`) so only the jlcpcb session is exposed.
  Close it when finished: any local process can drive it while it is open.
* Scripts never persist request headers, cookies or tokens.
* All calls are throttled (800 ms between requests) and read-only, except the uploads below and **add to cart**, which the
  user must approve (exact list shown) each time; nothing is ever ordered or paid by this project.
* **Uploads** (`cnc_quote`, `pcb_dfm_check`, `pcb_quote`) publish a design to a third party. The user approves file names and destination
  each time. The rule lives in `server.py` (`_ask_upload`): a new tool that uploads must use it.
* **`check_placement` uploads no file of the user**: `quote.learn` sends the codes of the parts on an empty board made by `blank_board`.
* **A notice to accept** is only ticked when the caller gives its exact sentence, one of `_SENTENCES`. Never add there a
  sentence about risks. Else `_to_preview` stops with its text.
* **The quote page** receives the name, the address and the code of the customer with each price. `quote.py` copies named fields only: never return
  or log a whole answer. Its pictures are cut around the drawing for the same reason.
* The cache holds your inventory in clear text on disk (same sensitivity as `data/`).
