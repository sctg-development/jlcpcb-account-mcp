# jlcpcb-account-mcp

An [MCP](https://modelcontextprotocol.io) server that lets an AI
assistant work with **your own JLCPCB account**:

* **`my_inventory`** — the parts you own in *My Inventory* (JLCPCB's official API only exposes the balance).
* **`search_catalogue`** — catalogue search with stock, price tiers, MOQ and parametric filters
  ("1k, 0603, >= 75 mW, in stock"), flagging parts you already own.
* **`get_part`**, **`inventory_value`**, **`check_bom`** — lookup, replacement value, and "what must I buy" for a BOM.
* **`download_datasheets`** — saves the PDF datasheet of LCSC codes into a folder.
* **`list_projects`**, **`project_details`**, **`create_project`**, **`update_project`**, **`delete_project`**,
  **`upload_project_files`**, **`set_project_image`**, **`add_project_parts`** — manage your JLCPCB projects and their files (see [Projects](#projects)).
* **`gerber_dfm_report`** — how JLCPCB reads your Gerber files, and its manufacturability (DFM) opinion (see [DFM report](#dfm-report)).
* **`list_browsers`** — lists the installed Chromium-based browsers so you can choose one.
* **`launch_browser`** — starts the dedicated Edge/Chrome window the server needs, after your consent.

Goal: faster prototyping — pick parts you already hold, and when you must buy,
buy from JLCPCB/LCSC with the stock, price and MOQ checked up front.

## Transparency and intended use

* **Your own account only.** It acts as *you*, in *your* logged-in browser, on
  *your* data. It is not a scraper and must not be used to harvest the catalogue
  or to access anyone else's data.
* **Closed list of calls.** Hard allow-lists in [`client.py`](src/jlcpcb_account_mcp/client.py) name every endpoint. Most
  tools only read. Three groups change your account, each through its own door: the parts cart, the projects, and the copy of a file to jlcdfm.com. All show you
  the exact change and wait for your approval. No checkout, order or payment call exists.
* **Gentle.** Calls are serialised with >= 0.8 s between them; a typical question costs a handful of requests.
* **No credentials handled.** The server never sees your password, cookies or tokens
  (see below). What it reads is kept in a [local cache](#local-cache) on your computer.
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

## Cart from a project or a BOM

| Tool | Quantities |
|---|---|
| `cart_from_project` | the BOM of a project, for a number of boards, **with the losses JLCPCB counts** for its assembly |
| `cart_from_bom` | a BOM in CSV, without losses: for boards you assemble yourself |
| `add_to_cart` | codes and quantities you give |

* **What you own is not bought**: your inventory is subtracted. `cart_from_project` also subtracts the parts already in the cart, so
  it can be run twice. The two others add to the cart: look at `view_cart` first.
* **Free spare parts**: JLCPCB bills each line in whole cents, rounded up (at least 0.01 USD). The first two tools buy as many parts as
  the same amount pays, and never pass it.
* You see the exact list and **approve it** before anything is written. Nothing is ordered or paid.
* An equivalent part under another LCSC code is not recognised as owned: compare values yourself, or change the BOM.

`view_cart` reads the whole cart and `saved_lists` your "My Saved Lists" (read-only).

## Projects

A JLCPCB project is a folder for the files of a board. Creating one or sending files to it **orders nothing**.

| Tool | Effect |
|---|---|
| `list_projects`, `project_details` | read the projects (archived ones too) and their files |
| `create_project` | new project; a name already used is refused |
| `update_project` | name, description, archive or make active |
| `upload_project_files` | `gerber` (zip, rar), `bom` + `cpl` (csv, xls, xlsx), `documents` (pdf, xls, xlsx, zip, rar); 50 MiB each |
| `add_project_parts` | fills the "Components" tab: catalogue parts from a BOM, and parts bought elsewhere |
| `set_project_image` | picture of the project card (png, jpg; 2 MiB) |
| `delete_project` | deletes **one** project and its files, for good |

* JLCPCB takes a BOM and a placement file (CPL) together, on a Gerber file. A BOM alone can be stored as a document (not in csv).
* **Files leave your computer** and cannot be called back. Give full paths; you see the names, the sizes and the content of the
  archives before you accept.
* A BOM and a CPL attached to a Gerber file show in the tab "Files" only. The tab "Components" is a separate list: use `add_project_parts`.
  Its second table, "Component Placements", holds parts described by hand and no position.
* To delete, you type the name of the project after seeing its files. If only the archive is needed, use `update_project`.
* A lost answer is never sent again: the account is read, and the status `unknown` asks you to look before doing anything else.

> These endpoints were read in the code of the website. Creation, archiving, picture,
> uploads, part lists and deletion were proven on a real account: see
> [section 6](docs/jlcpcb-internal-api.md) and `tools/live_projects_test.py`.

## DFM report

`gerber_dfm_report` takes a Gerber file already in a project and answers two questions before you order:

1. **Was it read as intended?** Role, side and size of each layer, files that were ignored, board size, copper layers, holes and
   slots. `layers.problems` is empty when nothing looks wrong.
2. **What does the factory remark?** Each rule with its limits in mm, the number of errors and warnings, the real total
   and the worst places. The coordinates are those of the Gerber file: in KiCad, change the sign of y.

* It **copies the file to jlcdfm.com**, the analysis tool of JLCPCB, as the button of the website does: you are asked first. A
  copy cannot be removed from here, so keep the `record_id` of the answer to read the report again.
* It opens jlcdfm.com in a background tab, closed at the end. Allow about a minute.
* `save_to` keeps the pictures of both sides as JLCPCB sees them, and the list of the places. JLCPCB gives 50 places at
  most per rule and per layer.
* It is an automatic opinion, with cautious limits. It covers the bare board, not the assembly (BOM and placement), and
  does not replace the review of an order by JLCPCB.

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
