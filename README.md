# jlcpcb-account-mcp

An [MCP](https://modelcontextprotocol.io) server that lets an AI
assistant work with **your own JLCPCB account**. It never orders and never pays:

* **`my_inventory`** — the parts you own in *My Inventory* (JLCPCB's official API only exposes the balance).
* **`search_catalogue`** — catalogue search with stock, price tiers, MOQ and parametric filters
  ("1k, 0603, >= 75 mW, in stock"), flagging parts you already own.
* **`get_part`**, **`inventory_value`**, **`check_bom`** — lookup, replacement value, and "what must I buy" for a BOM.
* **`download_datasheets`** — saves the PDF datasheet of LCSC codes into a folder.
* **`my_orders`** — your past orders, by payment. Prices, addresses and telephone numbers are dropped.
* **`download_order_files`** — saves again the Gerber archive of a board you ordered, or the parts list and placement of
  an assembly.
* **`cnc_options`** — materials of [JLCCNC](https://jlccnc.com) and the finishes offered for each one.
* **`cnc_quote`** — automatic price of machined parts from their STEP files: material, finish, tolerance, quantity
  discounts, lead times and shipping. Nothing goes to the cart.
* **`pcb_dfm_check`** — sends the Gerber archive of a board to [JLCDFM](https://jlcdfm.com) and returns the errors and
  warnings of the manufacturer's own check, worst value first, in millimetres.
* **`pcb_quote`** — price of a circuit board, bare or **assembled with its parts**, and of its delivery to your country, from the
  Gerber archive, the parts list and the placement file. Fees one by one, stock of each part, pictures of the preview.
* **`check_placement`** — compares the placement file with your KiCad board and the catalogue, and gives the **angle and the
  move to correct** for each part that would be soldered turned or aside. Works offline for the parts it already knows.
* **`list_browsers`** — lists the installed Chromium-based browsers so you can choose one.
* **`launch_browser`** — starts the dedicated Edge/Chrome window the server needs, after your consent.

Goal: faster prototyping — pick parts you already hold, and when you must buy,
buy from JLCPCB/LCSC with the stock, price and MOQ checked up front.

## Transparency and intended use

* **Your own account only.** It acts as *you*, in *your* logged-in browser, on
  *your* data. It is not a scraper and must not be used to harvest the catalogue
  or to access anyone else's data.
* **Closed list of endpoints.** Hard allow-lists in [`client.py`](src/jlcpcb_account_mcp/client.py),
  [`cnc.py`](src/jlcpcb_account_mcp/cnc.py), [`dfm.py`](src/jlcpcb_account_mcp/dfm.py) and [`quote.py`](src/jlcpcb_account_mcp/quote.py) name every call that is
  possible, and every button that may be pressed.
  The only one that changes your account is *add to cart* (parts), after your approval. No order or payment call exists.
* **Files leave your computer only if you agree.** `cnc_quote`, `pcb_dfm_check` and `pcb_quote` upload a drawing: the server shows
  the file names and the destination, then waits for your approval. JLCPCB keeps uploads in the history of your
  account: delete them there if they are confidential.
* **Gentle.** Calls are serialised with >= 0.8 s between them; a typical question costs a handful of requests.
* **No credentials handled.** The server never sees your password, cookies or tokens
  (see below). Nothing is stored; there is no local copy of the catalogue.
* **Unofficial.** It uses the same internal JSON endpoints as the jlcpcb.com web
  pages. They are undocumented and may change at any time (see
  [`docs/jlcpcb-internal-api.md`](docs/jlcpcb-internal-api.md)). This project is
  **not affiliated with or endorsed by JLCPCB/LCSC**. The code is public so that
  JLCPCB can inspect it; if you represent JLCPCB and have concerns, please open an issue.
* For the **official**, documented, key-based catalogue API see e.g.
  [mageoch/JLCPCB-MCP-Server](https://github.com/mageoch/JLCPCB-MCP-Server)
  (public catalogue only; it has no access to your inventory).

## How it authenticates

You start a **dedicated** Edge/Chrome profile with the DevTools port enabled and log in to
jlcpcb.com yourself. The server connects to that browser on `127.0.0.1` and runs the
website's own `fetch` calls inside the logged-in tab.

```powershell
& "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" `
  --remote-debugging-port=9222 --user-data-dir="$env:TEMP\edge-jlc"
```

Instead of typing this, ask the assistant to call **`launch_browser`**: it finds Edge (also Canary/Beta/Dev), Chrome,
Chromium, Opera, Brave or Vivaldi (**`list_browsers`** shows them all so you can pick one), shows you the exact command, and starts it **only after you accept**. It
always uses a dedicated profile (`%LOCALAPPDATA%\jlcpcb-account-mcp\browser-profile`, or
`~/.local/share/...`), binds the port to `127.0.0.1`, leaves an already running browser alone
and never closes one. Log in to jlcpcb.com once in the window that opens. Overrides:
`JLCPCB_BROWSER` (executable) and `JLCPCB_PROFILE_DIR`.

> Anything that can reach port 9222 controls that browser. Use a dedicated profile
> (log in to JLCPCB only), keep it on localhost, and close it when finished.

## Install from the latest release (Windows, no clone needed)

Every push to `main` builds a wheel and publishes it as the **latest GitHub release**. The version is
the UTC build time (`YYYY.MM.DD.HHMMSS`), so a newer build always has a higher version. You only need
[uv](https://docs.astral.sh/uv/) (`winget install --id astral-sh.uv`).

In PowerShell, install (or upgrade to) the latest build:

```powershell
$url = (Invoke-RestMethod https://api.github.com/repos/sctg-development/jlcpcb-account-mcp/releases/latest).assets[0].browser_download_url
uv tool install --force $url
```

Register it in Claude Code, then ask the assistant to call `launch_browser` (or start the browser yourself, see above):

```powershell
claude mcp add jlcpcb -- jlcpcb-account-mcp
```

To update later, run the two `$url` / `uv tool install --force` lines again, then `/mcp` > Reconnect in Claude Code.
You can also download the `.whl` by hand from the [Releases page](https://github.com/sctg-development/jlcpcb-account-mcp/releases/latest)
and run `uv tool install --force <file>.whl`. The wheel is pure Python and has no Windows-specific code; Windows is
simply where it is built and tested.

## Install from a clone (development)

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest                      # unit tests (no network)
claude mcp add jlcpcb -- uv --directory /path/to/this/repo run jlcpcb-account-mcp
```

Environment: `JLCPCB_CDP_PORT` (default `9222`).

Repository: https://github.com/sctg-development/jlcpcb-account-mcp

Example questions: *"Which 1k 0603 resistors >= 75 mW are in stock, and do I already own any?"*,
*"Here is my BOM CSV: what do I still have to buy, and for how much?"*

## Local cache

Each live answer is saved in a local SQLite cache with its date. If JLCPCB cannot be reached the tools
answer from it (`source: "cache"`, `updated_at`). `refresh_cache` renews it globally or for given codes,
`cache_status` shows what it holds; `use_cache="only"` works fully offline. Folder: `JLCPCB_CACHE_DIR`.

## Cart from a BOM

`cart_from_bom` (or `add_to_cart` for explicit codes) builds your JLCPCB parts cart: it subtracts your
inventory, applies the 0.01 USD spares rule, shows the exact list and **asks your approval** before
writing. Nothing is ordered or paid. `view_cart` reads the whole cart and `saved_lists` your "My Saved Lists" (read-only). Adding is cumulative: check `view_cart` before re-running.

## Machined parts and board check

Both sites use the login of jlcpcb.com. Open <https://jlccnc.com> and <https://jlcdfm.com> once in the dedicated browser and
check that you are logged in; `pcb_dfm_check` then opens its own tab.

* **A CNC price is not an offer.** JLCCNC reviews every order by hand. The automatic price excludes VAT, duty and shipping
  (`cnc_quote` gives the shipping cost separately, for a country you choose).
* **Threads are not priced.** They need a 2D drawing (PDF, DWG or DXF) and a manual quote. Model the tapping drill in the STEP file.
* Automatic quotes stop above 20 pieces: `automatic: false` and no total means "ask the site", not "free".
* **The board check runs inside the page**, with the tab in front: leave the window visible for the minute it takes.
  Its rules are those of assembly in series; a warning about hand-soldered parts can be harmless.

## Board price and angles of the parts

`pcb_quote` fills the quote page in a tab of its own, reads the price that the page receives, and stops before the cart. It takes about
90 seconds with an assembly. Leave the window visible, and keep the site in English.

* **Delivered price**: with `vat_percent`, each carrier gets a total with VAT. Customs duty and the fee of the carrier are not in it.
* **Not all the parts may be in the price**: `left_out` names those without enough stock. `standard` says that a part moved the
  assembly from the "Economic" line to the dearer "Standard" one.
* The tool never accepts a notice on its own. It stops, and gives its text. When you have read the design guide of the RP2350, say so: the exact
  sentence goes in `accepted_notice`. A notice about risks is only accepted by you, on the site.
* The site keeps the last quote as a draft, as when you leave the page yourself.

`check_placement` answers a question that neither KiCad nor the site asks: *is each part turned the right way?* Both have their own angle
zero. The tool lays the pads of the catalogue on the pads of the board, number by number.

| Answer | Meaning | What to do |
|---|---|---|
| `corrections` | degrees to add for a part of the catalogue | put them in the script that makes the placement file |
| `moves` | mm to add to the position of a part of the catalogue, for a part at 0 degrees | the same script. KiCad counts parts with wires from their lead 1, the site from their middle |
| `look` | the leads fit, but nothing proves the direction, or pads or holes differ | look at the preview and at the data sheet |
| `misfit` | the leads miss the pads at every angle | wrong part or wrong footprint |
| `not_drawn` | the catalogue has no drawing | look at the data sheet |

The pads of new parts are learnt from the site, about a minute for 80 parts: only their codes are sent, on an empty board. Your files stay on
your computer. A clean answer does not replace the look at the first board: the catalogue can be wrong too.

## Caveats

* Inventory value is a **replacement cost** at current catalogue prices, not what you paid.
* The list endpoint ignores server-side parameter filters, so attributes are filtered
  client-side; broad keywords are truncated (`truncated: true`) — narrow them.
* Package keys are exact: `0603x2` is a resistor *array*, not a chip resistor.

## Documentation

See [`docs/`](docs/README.md): endpoint reference, discovery method, and the
`tools/` reconnaissance scripts (PowerShell/JS) used to find the endpoints.

## License

[MIT](LICENSE) — Copyright (c) 2026 SCTG Development - Ronan Le Meillat
