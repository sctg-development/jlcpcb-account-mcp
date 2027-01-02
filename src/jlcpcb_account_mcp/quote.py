# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Price of a circuit board, bare or assembled, as the quote page of jlcpcb.com computes it. Orders nothing.

The page signs its calls with a key, and this project does not imitate that signature. So this module opens the page in a
tab of its own, fills the form as a person would, and reads the answers that the page receives. The price is the one that
the site shows, not a calculation made here.

What it can press is written in ``_BUTTONS``. "SAVE TO CART" is not in the list, on purpose: no path of this module
leads to the cart. The site keeps the last quote as a draft of the account, as when you leave the page yourself.

On the way, the site draws its preview and receives the pads of each part. They are given back as well: `placement.py`
uses them to check the angles.
"""

from __future__ import annotations

import base64
import json
import re
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .client import JlcClient, JlcError, Site, _Recorder
from .placement import catalogue_part

_API = "/api/overseas-core-platform/"
_HOST = "cart.jlcpcb.com"
FREIGHT_PATH = _API + "shoppingCart/calculateGoodsFreight"  # POST: computes only
# Answers that the page receives, named by host and path. They are read and never asked from here.
GERBER = _HOST + _API + "order/analysisGerber"
BOARD_PRICE = _HOST + _API + "shoppingCart/calculationGoodsCostsNew"
MATCHES = _HOST + _API + "bomCpl/analyze/result"
ASSEMBLY_PRICE = _HOST + _API + "newShoppingCart/calculation"
# The preview asks the drawings of the parts from EasyEDA, a site of the same group: codes first, then drawings.
NUMBERS, DRAWINGS = "easyeda.com/api/components/searchByNumbers", "easyeda.com/api/components/searchByUuids"

JLCQUOTE = Site(f"https://{_HOST}/", post=frozenset({FREIGHT_PATH}),
                # Everything that is read. An answer outside this list is not even kept in memory.
                watched=frozenset({GERBER, BOARD_PRICE, MATCHES, ASSEMBLY_PRICE, NUMBERS, DRAWINGS}))

ARCHIVES = (".zip", ".rar")
MAX_BYTES = 50 * 1024 * 1024
# Everything this module may press by its name. Anything else is refused, see `_press`.
_BUTTONS = frozenset({"NEXT", "Process BOM & CPL", "Confirm", "Do not place", "Switch to Standard PCBA", "Bottom", "Top"})
# Lines of the form that may be filled, with the parameter of `quote` that fills them.
_ROWS = {"finish": "Surface Finish", "color": "PCB Color", "thickness": "PCB Thickness"}

# Helpers of the page. `shown` finds the visible elements with this exact text, the innermost one last.
# The form has no stable names: its classes change with each version of the site, while the words that a customer reads do
# not. So a line is found by its label, and a value by its text at the same height. `90` leaves out the large blocks,
# whose text holds the whole page; `300` is the right edge of the column of the labels.
_TOOLS = """window.__q = {
  all: () => [...document.querySelectorAll('*')].filter(e => e.offsetParent && (e.innerText || '').length < 90),
  shown: text => __q.all().filter(e => e.innerText.trim() === text),
  row: name => { const l = __q.shown(name).filter(e => e.getBoundingClientRect().left < 300).pop();
                 if (!l) return null; const b = l.getBoundingClientRect(); return b.top + b.height / 2; },
  inRow: (name, text) => { const y = __q.row(name); return y === null ? undefined : __q.shown(text).filter(e => {
                 const b = e.getBoundingClientRect(); return Math.abs(b.top + b.height / 2 - y) < 30; }).pop(); },
  dialog: () => [...document.querySelectorAll('.el-dialog')].filter(e => e.getBoundingClientRect().width > 0).pop(),
}; true"""


class _Page:
    """The quote page in its tab. Each method is one gesture; a gesture that finds nothing is an error, never ignored."""

    def __init__(self, tab: _Recorder) -> None:
        """``tab``: a tab of ``JlcClient.record``, still empty."""
        self.tab = tab

    def js(self, expression: str) -> Any:
        """Run an expression with the helpers, which a change of page removes."""
        # Given again each time: it costs a millisecond, and nothing warns when the site has loaded another page.
        self.tab.evaluate(_TOOLS)
        return self.tab.evaluate(expression)

    def until(self, expression: str, seconds: float, what: str) -> None:
        """Wait until the expression is true. ``what`` completes the message of the error."""
        for _ in range(int(seconds * 4)):
            if self.js(expression):
                return
            self.tab.pause(0.25)
        raise JlcError(f"The quote page did not show {what} after {seconds:.0f} s. Open {JLCQUOTE.origin}quote to see why.")

    def press(self, label: str, inside: str = "document") -> None:
        """Press one of ``_BUTTONS``."""
        # Checked here and not by the callers: this is the only door to a click by name, so the only one to guard.
        if label not in _BUTTONS:
            raise ValueError(f"Button not allowed: {label}")
        text = json.dumps(label)
        find = f"__q.shown({text}).pop()" if inside == "document" else \
            f"[...__q.dialog().querySelectorAll('*')].filter(e => (e.innerText || '').trim() === {text}).pop()"
        self.until(f"!!({find})", 20, f"the button {label!r}")
        self.js(f"({find}).click()")

    def choose(self, row: str, value: str) -> None:
        """Choose one value of a line of the form, or raise with the name of the line."""
        # An error rather than a default: a price for another finish would look right and be wrong.
        names = json.dumps(row), json.dumps(value)
        if not self.js("(e => e ? (e.click(), true) : false)(__q.inRow(%s, %s))" % names):
            raise ValueError(f"The site does not offer {value!r} for {row!r} with this board")


def _open(page: _Page, gerbers: Path) -> dict[str, Any]:
    """Open the form, give the archive and wait for its analysis: ``layers`` and ``size_mm``."""
    page.tab.call("Emulation.setDeviceMetricsOverride",
                  # A tall window: the page only draws what is near the screen.
                  {"width": 1400, "height": 4600, "deviceScaleFactor": 1, "mobile": False})
    page.tab.call("Page.navigate", {"url": JLCQUOTE.origin + "quote"})
    page.until("document.querySelectorAll('input[type=file]').length > 0 && __q.row('PCB Qty') !== null", 40, "its form")
    page.tab.answer(BOARD_PRICE, 15)  # the form is ready once it has asked for its first price
    page.tab.forget()
    # The first box is the one of the board. The boxes of the assembly do not exist yet.
    page.tab.choose_files("input[type=file]", [gerbers])
    page.until("document.body.innerText.includes('Detected ')", 90, "the size of the board")
    return page.js("""(() => { const m = document.body.innerText.match(/Detected (\\d+) layer board of ([\\d.]+)x([\\d.]+)mm/);
                       return m && {layers: +m[1], size_mm: [+m[2], +m[3]]}; })()""") or {}


def _quantity(page: _Page, boards: int) -> None:
    """Choose the number of boards in the list of the site, which refuses the others."""
    # `textContent` and not `innerText`: the list is closed, and the text of a hidden element is empty for the second one.
    find = f"[...document.querySelectorAll('.qty-select-list button')].filter(e => e.textContent.trim() === '{boards}').pop()"
    if not page.js(f"(e => e ? (e.click(), true) : false)({find})"):
        offered = page.js("[...document.querySelectorAll('.qty-select-list button')].map(e => +e.textContent)")
        raise ValueError(f"The site does not sell {boards} boards. Choices: {offered}")


def _stackup(page: _Page, name: str) -> None:
    """Choose the thickness of the inner layers by its code, in the dialog that the site opens."""
    page.choose("Specify Stackup", "Yes")
    text = json.dumps(name)
    page.until("!!__q.dialog()", 15, "the list of stackups")
    found = page.js(f"(e => e ? (e.click(), true) : false)([...__q.dialog().querySelectorAll('*')]"
                    f".filter(e => (e.innerText || '').trim() === {text}).pop())")
    if not found:
        raise ValueError(f"The site does not offer the stackup {name!r} for this board")
    page.press("Confirm", "dialog")
    page.until("!__q.dialog()", 10, "the form after the choice of the stackup")


def _assembly(page: _Page, bom: Path, placement: Path, sides: str, only_two: bool = False,
              options: Callable[[], None] = lambda: None) -> dict[str, Any]:
    """Ask for the assembly and give its two files. Returns the answer of the site about the parts.

    ``options`` chooses the finish, the color and the thickness: the site can forget them when it adds rails for the assembly.
    """
    # The switch has no text, so it is the one element that is found by the name of its block.
    page.js("document.querySelector('#smtQuoteRef .switch-btn').click()")
    page.until("__q.row('Assembly Side') !== null", 15, "the options of the assembly")
    if sides == "both":
        # The economic assembly solders one side only.
        page.choose("PCBA Type", "Standard")
        page.tab.pause(1)
    if only_two:
        page.choose("PCBA Qty", "2")
    page.choose("Assembly Side", {"top": "Top Side", "bottom": "Bottom Side", "both": "Both Sides"}[sides])
    page.tab.pause(1)
    options()
    page.tab.answer(BOARD_PRICE, 10, quiet=1.5)
    page.press("NEXT")
    page.until("location.pathname.startsWith('/smt-order')", 30, "the pages of the assembly. Are you logged in?")
    # First a reminder of the board, then the page of the two files. The first one needs a moment before it accepts a click.
    for _ in range(4):
        page.tab.pause(3)
        if page.js("document.querySelectorAll('input[type=file]').length > 1"):
            break
        page.press("NEXT")
    page.until("document.querySelectorAll('input[type=file]').length > 1", 20, "the boxes for the parts list and the placement")
    # Both boxes look the same: numbers are written on them, in the order of the page, parts list first.
    page.js("document.querySelectorAll('input[type=file]').forEach((e, i) => e.setAttribute('data-box', i))")
    page.tab.choose_files("input[data-box='0']", [bom])
    page.until(f"document.body.innerText.includes({json.dumps(bom.name)})", 30, "the parts list")
    page.tab.choose_files("input[data-box='1']", [placement])
    page.until(f"document.body.innerText.includes({json.dumps(placement.name)})", 30, "the placement file")
    # The names of the files on the page prove that the site has them. The button does nothing before.
    page.tab.forget()
    page.press("Process BOM & CPL")
    answer = page.tab.answer(MATCHES, 90)
    if not answer or answer.get("code") != 200:
        raise JlcError(f"The site could not read the files of the assembly: {(answer or {}).get('message') or 'no answer'}")
    return answer["data"]


# Text of a window with a box "I have read...", or "". The buttons of these windows change ("Confirm", "Continue to place order"), the sentence
# does not. The window is the first block around the sentence that also holds a button.
_NOTICE = """(e => { while (e && !e.querySelector('button')) e = e.parentElement; return e ? e.innerText.replace(/\\s+/g, ' ').trim().slice(0, 400)
                    : '' })
             ([...document.querySelectorAll('label,span,p,div')].filter(e => e.getBoundingClientRect().width > 0
              && /^I have read/.test((e.innerText || '').trim())).pop())"""


# Notices that may be accepted for a user who asks for it. A sentence about risks is not here: it is read and accepted on the site.
_SENTENCES = frozenset({"I have read the design guide."})


def _to_preview(page: _Page, parts: list[dict[str, Any]], accepted: str | None = None) -> dict[str, Any]:
    """Leave the list of the parts for the preview, and answer the questions that the site asks on the way.

    Returns ``left_out``, the codes without enough stock, and ``standard``: True when a part cannot be soldered by the cheaper
    "Economic" line, so that the whole assembly moves to the "Standard" one. Both change the price, so the user must see them.
    ``accepted``: the sentence of a notice that the user accepts, word for word. Any other notice stops the quote.
    """
    page.until("__q.shown('NEXT').length > 0", 20, "the matched parts")
    page.tab.pause(2)  # the button exists before the page listens to it
    page.press("NEXT")
    done = {"left_out": [], "standard": False}
    for _ in range(12):
        page.tab.pause(1.5)
        # These windows are not built as the other ones of the page, hence the search by their buttons.
        if notice := page.js(_NOTICE):
            # Only the customer can say that something was read, or that a risk is accepted: with the sentence itself, so that a yes to one
            # notice never answers another one.
            if accepted and accepted in _SENTENCES and accepted in notice:
                page.js(f"__q.shown({json.dumps(accepted)}).pop().closest('label, [class*=checkbox]').click()")
                page.tab.pause(1)
                page.press("Confirm")
                continue
            raise JlcError("The site asks you to accept a notice, which this tool never does for you. Read it on the quote page: " + notice)
        if page.js("__q.shown('Do not place').length > 0"):
            # Yes, go on: a price without one part, which says so, is more useful than no price.
            page.press("Do not place")
            done["left_out"] = [part["code"] for part in parts if not part["in_stock"]]
        elif page.js("__q.shown('Switch to Standard PCBA').length > 0"):
            page.press("Switch to Standard PCBA")
            done["standard"] = True
        elif not page.js("__q.shown('Upload BOM/CPL').length > 0"):
            return done  # this button is only on the list of the parts
        elif done["standard"] and page.js("__q.shown('NEXT').length > 0"):
            page.press("NEXT")  # the change of line brings back to the list
    raise JlcError(f"The site stays on the list of the parts. Open {JLCQUOTE.origin}quote to see why.")


def _parts(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The parts as the site understood them. Named fields only: the answer also holds data of the customer."""
    return [{"code": c.get("componentCode"), "refs": ",".join(filter(None, (c.get("topDesignators"), c.get("bottomDesignators")))),
             "model": c.get("modelName"), "library": c.get("libType"), "quantity": c.get("totalNum"), "total_usd": c.get("totalCost"),
             "in_stock": c.get("stockStatus") == "inStock", "assembly": c.get("smtAssembly")} for c in data.get("componentList") or []]


def _drawings(page: _Page, codes: set[str]) -> dict[str, dict[str, Any] | None]:
    """Pads of the parts, from the answers that the preview receives. ``None`` for a part without a drawing."""
    drawings = [d for answer in page.tab.answers_of(DRAWINGS, 60, quiet=3) for d in answer.get("result") or []]
    numbers = [n for answer in page.tab.answers_of(NUMBERS, 1) for n in answer.get("result") or []]
    if not drawings or not numbers:
        return {}
    # Two answers to join: the code of a part leads to its package, and several parts share one package.
    by_id = {d["uuid"]: d for d in drawings}
    found = {n["number"]: by_id.get(n.get("puuid")) for n in numbers}
    return {code: catalogue_part(found[code]) if found.get(code) else None for code in codes}


def _message(page: _Page) -> str | None:
    """Text of the message that the site shows over its preview, closed afterwards: the button under it does not answer.

    Seen when a part has no drawing yet: "Footprints and models of C... will be completed after the order paid", with one more day.
    """
    text = page.js("(d => d && d.innerText.replace(/\\s+/g, ' ').trim())(__q.dialog())")
    if text:
        page.js("(__q.dialog().querySelector('.el-dialog__headerbtn, .el-dialog__close, [class*=close]') || {click() {}}).click()")
        page.until("!__q.dialog()", 10, "the preview without its message")
    return text or None


def _pictures(page: _Page, folder: Path) -> list[str]:
    """Save the preview of both sides. Only the drawing: the page around it shows the menu of the account."""
    folder.mkdir(parents=True, exist_ok=True)
    page.tab.call("Emulation.setDeviceMetricsOverride", {"width": 1800, "height": 1400, "deviceScaleFactor": 2, "mobile": False})
    page.js("window.scrollTo(0, 0)")
    saved = []
    for side in ("Top", "Bottom"):
        page.press(side)
        page.tab.pause(4)  # the models of the parts arrive one by one and nothing says when the last one is there
        box = page.js("""(b => b && {x: b.x, y: b.y, width: b.width, height: b.height})([...document.querySelectorAll('canvas,iframe')]
                         .map(e => e.getBoundingClientRect()).sort((a, b) => b.width * b.height - a.width * a.height)[0])""")
        # No large drawing: the site changed. Better no picture than one that shows the menu of the account.
        if not box or box["width"] < 300:
            break
        shot = page.tab.call("Page.captureScreenshot", {"format": "png", "clip": {**box, "scale": 1}})
        file = folder / f"placement-{side.lower()}.png"
        file.write_bytes(base64.b64decode(shot["data"]))
        saved.append(str(file))
    return saved


def _shipping(client: JlcClient, page: _Page, size: list[float], boards: int, goods_usd: float, weight_g: float) -> list[dict[str, Any]]:
    """Carriers and their prices to the country of the account, for this weight. The site counts in grams."""
    answer = client.post_from(page.tab, FREIGHT_PATH, {
        "batchNum": None, "boardWeight": None, "calculationCostsType": 0, "goodsMoney": goods_usd, "pcbWeight": 0,
        # The box of a small parcel. It only matters for boards that are larger than it.
        "specificationLength": 38, "specificationWidth": 28,
        "stencilCounts": boards, "stencilLength": size[0], "stencilWidth": size[1], "totalWeight": weight_g})
    # The last methods bill an account of the customer at the carrier: they have a price but no delay.
    return [{"method": s["showOptions"].replace("\uff08", "("), "usd": float(s["cost"]), "days": s["day"], "country": s.get("countryCode"),
             "duty_paid": "DDP" in s["showOptions"], "limits": [v for v in (s.get("weightLimit"), s.get("priceLimit")) if v]}
            for s in answer.get("orderShippingVoList") or [] if s.get("support") and s.get("cost") and s.get("day")
            and goods_usd <= _limit(s.get("priceLimit"))]


def _limit(text: str | None) -> float:
    """Highest value of the goods that a carrier takes, from "\u2264$150". The site lists the method even above this value."""
    found = re.search(r"\$\s*([\d,.]+)", text or "")
    return float(found[1].replace(",", "")) if found else float("inf")


# Names of the site, and ours. Amounts of zero are left out.
_FEES = {"smtProjectMoney": "setup", "smtSteelMoney": "stencil", "materialMoney": "parts", "speciesMoney": "feeders", "padMoney": "surface_joints",
         "manualWeldProjectMoney": "hand_soldering", "manualWeldMoney": "through_hole_joints", "fixtureMoney": "fixture", "packageMoney": "packing"}


def summarise(answer: dict[str, Any], assembled: bool) -> dict[str, Any]:
    """Shorten the price of the site. Named fields only: the answer also holds the code and the address of the customer.

    Returns ``board_usd``, ``assembly_usd``, ``total_usd``, ``fees_usd`` of the assembly, ``weight_g`` and the lead times.
    ``unexplained_usd`` is what the named fees do not explain, when it is more than a few cents: a new fee of the site.
    """
    # The two pages give the same numbers, but the one of the assembly wraps them once more.
    costs = answer.get("itemCosts") or answer
    board = answer.get("pcbRealMoney") or (costs.get("orderCountTolls") or {}).get("dummyMoney")
    if board is None:
        raise JlcError("The site gave no price for this board")
    result = {"board_usd": board, "assembly_usd": 0.0, "total_usd": board, "weight_g": costs.get("orderTotalWeight"),
              "lead_times": [{"days": d.get("holidayFrontDesc") if d.get("holidayStatus") else d.get("urgentFrontDesc") or d.get("name"),
                              "extra_usd": d.get("price")} for d in costs.get("achieveDateList") or []]}
    if assembled:
        fees = {ours: costs["smtPriceInfo"].get(theirs) for theirs, ours in _FEES.items() if costs["smtPriceInfo"].get(theirs)}
        # "Dummy" is the word of the site for a price before the coupons of the customer.
        assembly = answer["smtDummyMoney"]
        result.update(assembly_usd=assembly, total_usd=answer["totalRealMoney"], fees_usd={k: round(v, 2) for k, v in fees.items()})
        if abs(rest := round(assembly - sum(fees.values()), 2)) > 0.05:
            result["unexplained_usd"] = rest
    return result


def quote(client: JlcClient, gerbers: Path, bom: Path | None = None, placement: Path | None = None, boards: int = 5, sides: str = "top",
          finish: str = "ENIG", color: str = "Green", thickness: str = "1.6mm", stackup: str | None = None, vat_percent: float | None = None,
          pictures: Path | None = None, accepted: str | None = None, only_two: bool = False,
          progress: Callable[[str], None] = lambda step: None) -> dict[str, Any]:
    """Price of ``boards`` boards; with ``bom`` and ``placement``, assembled. The caller must have the user's consent.

    ``sides``: "top", "bottom" or "both". ``finish``, ``color``, ``thickness``, ``stackup``: as the site writes them.
    ``vat_percent``: when it is given, each delivery method gets ``delivered_usd``, VAT included. ``pictures``: folder for the
    preview of both sides.
    ``only_two``: with ``boards=5``, assemble two of them and receive the three others bare: the smallest order of the site.
    ``accepted``: sentence of a notice that the user has accepted, see `_to_preview`.
    Returns the price (see ``summarise``), ``shipping``, ``parts``, ``left_out`` (codes without enough stock: they are NOT in the price),
    ``standard`` (see `_to_preview`), and ``drawings`` for `placement.check`. Takes about a
    minute and a half with an assembly.
    """
    if (bom is None) != (placement is None):
        raise ValueError("An assembly needs both the parts list and the placement file")
    if only_two and (boards != 5 or bom is None):
        raise ValueError("The site assembles two boards only in an order of 5")
    if sides not in ("top", "bottom", "both"):
        raise ValueError("sides must be top, bottom or both")
    if gerbers.suffix.lower() not in ARCHIVES:
        raise ValueError(f"{gerbers.name}: the site wants {' or '.join(ARCHIVES)}")
    for file in filter(None, (gerbers, bom, placement)):
        if file.stat().st_size > MAX_BYTES:
            raise ValueError(f"{file.name}: the site refuses files of more than 50 MB")
    with client.record() as tab:
        page = _Page(tab)
        progress("board")
        board = _open(page, gerbers)
        tab.forget()
        if boards != 5:  # the choice of the site when the page opens
            _quantity(page, boards)

        def options() -> None:
            """The choices of the caller, made again after each change that can undo them."""
            for value, row in ((finish, _ROWS["finish"]), (color, _ROWS["color"]), (thickness, _ROWS["thickness"])):
                page.choose(row, value)
        options()
        if stackup:
            _stackup(page, stackup)
        answer = tab.answer(BOARD_PRICE, 20, quiet=2)
        result: dict[str, Any] = {"board": board, "boards": boards}
        if bom and placement:
            progress("assembly")
            matched = _assembly(page, bom, placement, sides, only_two, options)
            result["parts"] = _parts(matched)
            result.update(_to_preview(page, result["parts"], accepted))
            # Two sides are always made by the Standard line, without a question of the site.
            result["standard"] = result["standard"] or sides == "both"
            progress("preview")
            # A part that was left out is not drawn either. It must not be kept as "the catalogue has no drawing".
            result["drawings"] = _drawings(page, {p["code"] for p in result["parts"] if p["code"]} - set(result["left_out"]))
            if message := _message(page):
                result["message"] = message
            if pictures:
                result["pictures"] = _pictures(page, pictures)
            progress("price")
            page.press("NEXT")
            answer = tab.answer(ASSEMBLY_PRICE, 60)
        if not answer or answer.get("code") != 200:
            raise JlcError(f"The site gave no price: {(answer or {}).get('message') or 'no answer'}")
        result.update(summarise(answer["data"], bool(bom)))
        # Bare boards that come with two assembled ones have little value: the price is the one of the two.
        result["unit_usd"] = round(result["total_usd"] / (2 if only_two else boards), 2)
        # The site only shows the transport of the bare boards. Asked again here with the weight of the assembled ones.
        result["shipping"] = _shipping(client, page, board.get("size_mm") or [100, 100], boards, result["total_usd"], result["weight_g"] or 0)
    if vat_percent is not None:
        for method in result["shipping"]:
            method["delivered_usd"] = round((result["total_usd"] + method["usd"]) * (1 + vat_percent / 100), 2)
    return result


# --- learning the drawings of parts, without a board of the user --------------------------------------------------------

# Parts asked at once. The preview of some two hundred parts takes minutes, and one failure would lose them all.
BATCH = 80


def blank_board(file: Path) -> None:
    """Write the Gerber archive of an empty board of 100 x 100 mm, with one hole.

    The preview only gives the drawings of parts that stand on a board. This one shows nothing of anybody's work.
    """
    head = "%FSLAX46Y46*%\n%MOMM*%\n%LPD*%\n%ADD10C,0.100000*%\n%ADD11C,1.600000*%\nD10*\n"
    corners = [(0, 0), (100, 0), (100, -100), (0, -100), (0, 0)]
    outline = "".join(f"X{x * 10**6}Y{y * 10**6}D0{1 if i else 2}*\n" for i, (x, y) in enumerate(corners))
    # One pad on each layer: the site refuses an empty copper layer.
    pad = "D11*\nX50000000Y-50000000D03*\n"
    with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ("F_Cu.gtl", "B_Cu.gbl", "F_Mask.gts", "B_Mask.gbs"):
            archive.writestr(f"blank-{name}", head + pad + "M02*\n")
        archive.writestr("blank-Edge_Cuts.gm1", head + outline + "M02*\n")
        archive.writestr("blank.drl", "M48\nMETRIC\nT1C0.800\n%\nG90\nG05\nT1\nX50.0Y-50.0\nM30\n")


def learn(client: JlcClient, codes: set[str], save: Callable[[dict[str, dict[str, Any] | None]], None]) -> None:
    """Get the drawings of these parts of the catalogue, as `placement.check` wants them; ``None`` when there is no drawing.

    ``save`` receives them after each batch, so a failure later does not lose what was learnt.

    Only the codes are sent, on an empty board. About a minute for each ``BATCH`` parts. A code that the site does not know,
    or that is out of stock, is not saved. Nor is an RP2350: without its crystal and its coil on the board, the site asks to accept
    a notice, see `_to_preview`.
    """
    for start in range(0, len(codes), BATCH):
        some = sorted(codes)[start:start + BATCH]
        with tempfile.TemporaryDirectory() as folder, client.record() as tab:
            board, bom, places = (Path(folder) / name for name in ("blank.zip", "parts.csv", "places.csv"))
            blank_board(board)
            bom.write_text("Comment,Designator,Footprint,LCSC Part #\n"
                           + "".join(f"part,X{i},any,{code}\n" for i, code in enumerate(some)), "utf-8")
            # Side by side on a grid. They may overlap: only their drawings matter here.
            places.write_text("Designator,Mid X,Mid Y,Layer,Rotation\n"
                              + "".join(f"X{i},{5 + i % 10 * 10}mm,{-5 - i // 10 * 10}mm,Top,0\n" for i in range(len(some))), "utf-8")
            page = _Page(tab)
            _open(page, board)
            parts = _parts(_assembly(page, bom, places, "top"))
            alone = {part["code"] for part in parts if (part["model"] or "").startswith("RP2350")}
            if not alone:
                left_out = _to_preview(page, parts)["left_out"]
                save(_drawings(page, {part["code"] for part in parts} & set(some) - set(left_out)))
        if alone:
            learn(client, set(some) - alone, save)
