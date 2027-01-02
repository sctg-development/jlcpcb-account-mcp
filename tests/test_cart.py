# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Cart: what is sent to the site, and what is refused before. No network: false clients replace the browser."""
from jlcpcb_account_mcp import cart
from jlcpcb_account_mcp.client import CART_ADD_PATH


def part(code, stock=100, moq=1, price=0.005):
    """One part as the catalogue module gives it, with one price for any quantity. ``moq``: smallest quantity sold."""
    return {"code": code, "model": code + "-M", "component_id": 7, "channel": "stock", "stock": stock, "moq": moq,
            "prices": [{"from": 1, "to": None, "unit_price_usd": price}]}


class FakeCart:
    """Keeps what would be written in the cart."""
    def __init__(self):
        self.writes = []

    def write(self, path, body):
        """Note the request. Any address but the one that adds to the cart is a fault."""
        assert path == CART_ADD_PATH
        self.writes.append(body)


def test_plan_raises_to_moq_and_skips_unknown_or_short_stock():
    """The site refuses less than the MOQ. A stock that is too short is left to the user, never cut in silence."""
    catalogue = {"C1": part("C1", moq=10), "C2": part("C2", stock=3)}
    plan = cart.plan_lines(catalogue.get, {"C1": 2, "C2": 5, "C3": 1})
    assert plan["lines"][0]["quantity"] == 10
    assert {s["code"] for s in plan["skipped"]} == {"C2", "C3"}


def test_add_lines_chunks_requests_and_uses_site_payload_shape():
    """45 lines make three requests, with the names of fields that the site expects."""
    lines = [{"code": f"C{i}", "component_id": i, "quantity": 1, "channel": "stock"} for i in range(45)]
    fake = FakeCart()
    results = cart.add_lines(fake, lines)
    assert [len(w["smtComponentAddCartGoodsVOS"]) for w in fake.writes] == [20, 20, 5]
    # 5 is what the "add to cart" button of the parts page sends.
    assert fake.writes[0]["goodsType"] == 5 and all(r["status"] == "added" for r in results)
    assert fake.writes[0]["smtComponentAddCartGoodsVOS"][1] == {
        "componentCode": "C1", "lcscComponentId": 1, "presaleNumber": 1, "presaleType": "stock"}


def test_bom_wanted_subtracts_inventory_and_tops_up_cheap_lines():
    """Parts already owned are not bought again, and a very cheap line is filled with free spares."""
    csv_text = '"Reference","Qty","LCSC"\n"R1,R2","2","C100"\n"C1","1","C200"\n'
    wanted = cart.bom_wanted(csv_text, 1, {"C200": 1}, True, True, {"C100": part("C100", price=0.002)}.get)
    # C200 is already owned; C100 is topped up to what 0.01 USD buys (5 x 0.002).
    assert "C200" not in wanted and wanted["C100"] == 5


class FakeSite:
    """Serves a two-page cart and a saved-list endpoint."""

    def __init__(self):
        self.bodies = []

    def post(self, path, body):
        """One line for each page, C100 then C200: a reader that stops too early loses the second one."""
        self.bodies.append(body)
        # The cart and the saved lists do not name the number of the page in the same way.
        page = body["currentPage"] if "currentPage" in body else body["pageNum"]
        row = {"componentCode": f"C{page}00", "presaleNumber": page, "goodsMoney": 0.5}
        return {"list": [{"goodsResultVOList": [row]}], "pages": 2}


def test_view_cart_reads_every_page_and_flattens():
    """Both pages are read, and the total is the sum of their lines."""
    result = cart.view_cart(FakeSite())
    assert [l["code"] for l in result["lines"]] == ["C100", "C200"] and result["total_usd"] == 1.0


def test_saved_list_items_filters_by_name_and_pages():
    """Each request names the list: without it, the site would give the items of all the lists."""
    site = FakeSite()
    out = cart.saved_list_items(site, "TestList")
    assert all(b["listNames"] == ["TestList"] for b in site.bodies) and len(out["items"]) == 2
