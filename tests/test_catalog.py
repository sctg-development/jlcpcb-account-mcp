from jlcpcb_account_mcp import bom, catalog, inventory
from jlcpcb_account_mcp.client import CATALOG_PATH, INVENTORY_PATH


def row(code, power, stock, lib="expand", typ="Chip Resistor - Surface Mount", price=0.002, moq=1):
    """One catalogue row as JLCPCB sends it, reduced to the fields that the package reads."""
    return {"componentCode": code, "componentModelEn": code + "-M", "componentTypeEn": typ,
            "componentSpecificationEn": "0603", "componentLibraryType": lib, "stockCount": stock,
            "minPurchaseNum": moq, "componentPrices": [{"startNumber": 1, "endNumber": -1, "productPrice": price}],
            "attributes": [{"attribute_name_en": "Resistance", "attribute_value_name": "1k\u03a9"},
                           {"attribute_name_en": "Power(Watts)", "attribute_value_name": power}]}


class FakeClient:
    """Serves canned API answers and records the calls made."""

    def __init__(self, rows, inv=None):
        self.rows, self.inv, self.calls = rows, inv or [], []

    def post(self, path, body):
        """Answer like the inventory or the catalogue, where a keyword such as ``C123`` finds one exact part."""
        self.calls.append((path, body))
        if path == INVENTORY_PATH:
            return {"total": len(self.inv), "list": self.inv}
        kw = body["keyword"]
        hit = [r for r in self.rows if kw.startswith("C") and r["componentCode"] == kw] if kw[:1] == "C" and kw[1:].isdigit() else self.rows
        return {"componentPageInfo": {"total": len(hit), "list": hit}}


def test_search_filters_power_type_stock_and_sorts_by_price():
    """The site ignores the filters on the parameters, so they are applied here: too weak, out of stock and of
    another type must all go, and the cheapest comes first.
    """
    rows = [row("C1", "62.5mW", 10), row("C2", "100mW", 10, price=0.003), row("C3", "125mW", 5, price=0.001),
            row("C4", "100mW", 0), row("C5", "100mW", 9, typ="Ferrite Beads")]
    res = catalog.search_parts(FakeClient(rows), "1k\u03a9 0603", package="0603", type_contains="Chip Resistor",
                               attributes={"Power(Watts)": ">=75mW", "Resistance": "1k\u03a9"})
    assert [p["code"] for p in res["matches"]] == ["C3", "C2"]


def test_keyword_is_sanitised_of_ohm_sign():
    """JLCPCB finds nothing when the keyword holds the ohm sign."""
    client = FakeClient([])
    catalog.search_parts(client, "1k\u03a9 0603")
    assert client.calls[0][1]["keyword"] == "1k 0603"


def test_only_read_endpoints_exist():
    """The guard of the allow-lists of the client."""
    from jlcpcb_account_mcp.client import (ALLOWED_PATHS, CART_ADD_PATH, CART_PAGE_PATH, DFM_COPY_PATH, DFM_START_PATH, GET_PATHS, OTHER_PARTS_PATH, PROJECT_FILES_PATH,
                                           PROJECT_LIST_PATH, PROJECT_PARTS_PATH, PROJECT_WRITE_PATHS, SAVED_LIST_ITEMS_PATH, WRITE_PATHS, JlcClient)
    # Written in full on purpose: a new endpoint must make this test fail, so that somebody decides.
    assert ALLOWED_PATHS == {INVENTORY_PATH, CATALOG_PATH, CART_PAGE_PATH, SAVED_LIST_ITEMS_PATH, PROJECT_LIST_PATH,
                             PROJECT_FILES_PATH, PROJECT_PARTS_PATH, OTHER_PARTS_PATH}
    # The write endpoints (cart, projects) must never be reachable through the read methods.
    assert WRITE_PATHS == {CART_ADD_PATH} and len(PROJECT_WRITE_PATHS) == 10
    assert not (WRITE_PATHS | PROJECT_WRITE_PATHS | {DFM_COPY_PATH, DFM_START_PATH}) & (ALLOWED_PATHS | GET_PATHS)
    try:
        JlcClient().post("/api/anything/delete", {})
    except ValueError:
        return
    raise AssertionError("write-looking endpoint was not rejected")


def test_bom_gap_cost_uses_moq():
    """What is owned is subtracted first, then the rest is raised to the minimum order: the cost must be that of
    the quantity really bought.
    """
    inv = [{"componentCode": "C1", "privateStock": 3}]
    client = FakeClient([row("C1", "100mW", 100, price=0.01, moq=10)], inv)
    items = inventory.fetch_inventory(client)
    out = bom.analyse_bom(client, {"C1": 5}, items, boards=2)  # needs 10, owns 3 -> buy 7, MOQ 10
    line = out["lines"][0]
    assert (line["required"], line["owned"], line["missing"], line["buy_qty"]) == (10, 3, 7, 10)
    assert out["total_buy_cost_usd"] == 0.1


def test_cheap_line_is_topped_up_to_the_minimum_line_price():
    """A line is billed 0.01 USD at least, so the spare parts below this price are free."""
    # 0.002 USD each: 4 parts cost 0.008 < 0.01, so JLCPCB bills 0.01 and 5 parts are free.
    prices = [{"from": 1, "to": None, "unit_price_usd": 0.002}]
    assert bom.fill_minimum_line(prices, 4, stock=10_000) == (5, 0.01)


def test_minimum_line_topup_is_capped_by_stock_and_never_below_need():
    """The spares must neither exceed the stock nor reduce what the board needs."""
    prices = [{"from": 1, "to": None, "unit_price_usd": 0.002}]
    assert bom.fill_minimum_line(prices, 4, stock=4) == (4, 0.01)
    assert bom.fill_minimum_line(prices, 20, stock=10_000) == (20, 0.04)  # already above the minimum


def test_parse_kicad_style_bom():
    """Several lines may hold the same part, and a line without code is not an error: it is a part bought
    elsewhere.
    """
    text = 'Designator,Quantity,LCSC Part #\n"R1,R2",2,C105637\nC1,1,\nR3,1,C105637\n'
    assert bom.parse_bom_csv(text) == {"C105637": 3}


def test_launcher_command_is_localhost_with_dedicated_profile(tmp_path):
    """Who reaches the debugging port controls the browser: it must stay on this computer and never open the
    everyday profile.
    """
    from pathlib import Path
    from jlcpcb_account_mcp import launcher
    cmd = launcher.build_command(Path("/x/browser"), 9333, tmp_path)
    assert "--remote-debugging-port=9333" in cmd and "--remote-debugging-address=127.0.0.1" in cmd
    assert f"--user-data-dir={tmp_path}" in cmd and cmd[-1] == launcher.START_URL


def test_find_browser_honours_override(tmp_path, monkeypatch):
    """A browser chosen by the user and absent must give nothing, not another browser."""
    from jlcpcb_account_mcp import launcher
    exe = tmp_path / "chrome.exe"
    exe.write_text("")
    assert launcher.find_browser(str(exe)) == exe
    assert launcher.find_browser(str(tmp_path / "missing.exe")) is None


def test_seed_profile_writes_name_once(tmp_path):
    """The profile gets a visible name, so that the user recognises the window, but only when it is new."""
    import json
    from jlcpcb_account_mcp import launcher
    launcher.seed_profile(tmp_path)
    prefs = tmp_path / "Default" / "Preferences"
    assert json.loads(prefs.read_text())["profile"]["name"] == launcher.window_name()
    prefs.write_text('{"kept": true}')
    launcher.seed_profile(tmp_path)  # an existing profile must never be overwritten
    assert json.loads(prefs.read_text()) == {"kept": True}


def test_browser_preference_order_is_edge_chrome_chromium_opera(monkeypatch):
    """The first found is started by default, so the order is a choice that must not change by accident."""
    from jlcpcb_account_mcp import launcher
    monkeypatch.setenv("PROGRAMFILES", "PF")
    monkeypatch.setenv("PROGRAMFILES(X86)", "PF86")
    monkeypatch.setenv("LOCALAPPDATA", "LA")
    paths = [str(p) for p in launcher._windows_candidates()]
    first = lambda word: next(i for i, p in enumerate(paths) if word in p)  # noqa: E731
    assert first("Edge") < first("Google") < first("Chromium") < first("Opera") < first("Brave")


def test_datasheet_url_allow_list_and_filename():
    """The links come from answers of the site: only its own hosts are followed, and a model name must not create a
    folder.
    """
    from jlcpcb_account_mcp import datasheets
    assert datasheets.is_allowed_url("https://www.lcsc.com/datasheet/x.pdf")
    assert datasheets.is_allowed_url("https://jlc-prod-smt.oss-eu-central-1.aliyuncs.com/a.pdf?x=1")
    assert not datasheets.is_allowed_url("http://www.lcsc.com/x.pdf")        # not https
    assert not datasheets.is_allowed_url("https://evil.example/lcsc.com")     # host does not match
    assert not datasheets.is_allowed_url("https://notlcsc.com/x.pdf")
    assert datasheets.safe_filename("C1", "KF301/5.0 2P") == "C1_KF301_5.0_2P.pdf"
