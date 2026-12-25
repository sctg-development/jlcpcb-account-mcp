"""Cart of a project: price of a line, spare parts, stock and present cart subtracted, consent.

The account is invented. The rounding rule is not: JLCPCB writes it nowhere, it was found by comparing real amounts
(docs/jlcpcb-internal-api.md, "Ordering rule"), and it decides all the quantities.
"""

import asyncio
from types import SimpleNamespace

import pytest

from jlcpcb_account_mcp import bom, cart, server
from jlcpcb_account_mcp import client as api


def tiers(*steps):
    """Price tiers from ``(first quantity, unit price)`` pairs."""
    ends = [start - 1 for start, _ in steps[1:]] + [None]
    return [{"from": start, "to": end, "unit_price_usd": price} for (start, price), end in zip(steps, ends)]


@pytest.mark.parametrize("quantity, unit, amount", [(22, 0.0201, "0.45"), (300, 0.0137, "4.11"), (301, 0.0137, "4.13"), (3, 1.2341, "3.71")])
def test_a_line_is_billed_in_cents_rounded_up(quantity, unit, amount):
    """Ordinary rounding would give 0.44 for the first one: the plan would announce less than what is asked."""
    assert str(bom.billed(quantity, unit)) == amount


def test_the_amount_paid_is_never_passed():
    """0.0101 USD costs two cents. The exact limit must stay at one, whatever the errors of binary numbers."""
    assert str(bom.billed(100, 0.0001)) == "0.01" and str(bom.billed(101, 0.0001)) == "0.02"
    assert bom.fill_minimum_line(tiers((1, 0.0014)), 2, 10_000) == (7, 0.01)  # 8 would be 0.0112
    assert bom.fill_minimum_line(tiers((1, 0.0014)), 50, 10_000) == (50, 0.07)  # 0.0700: the cent is full
    assert bom.fill_minimum_line(tiers((1, 0.0015)), 35, 10_000) == (40, 0.06)  # 0.0525 billed 0.06
    assert bom.fill_minimum_line(tiers((1, 5.0)), 3, 10_000) == (3, 15.0)


def test_a_cheaper_tier_is_used_when_it_costs_no_more():
    """90 parts at 0.02 cost 1.80, and so do 180 at 0.01."""
    assert bom.fill_minimum_line(tiers((1, 0.02), (100, 0.01)), 90, 10_000) == (180, 1.8)
    assert bom.fill_minimum_line(tiers((1, 0.02), (100, 0.01)), 90, 95) == (90, 1.8)  # the stock stops before the tier


BOM = {"componentInfoList": [
    {"componentCode": "C1", "selectStatus": 1, "topDesignators": "R1,R2", "bottomDesignators": "", "totalNum": 14, "name": "10k"},
    {"componentCode": "C1", "selectStatus": 1, "topDesignators": "", "bottomDesignators": "R9", "totalNum": 9, "name": "10k"},
    {"componentCode": "C2", "selectStatus": 1, "topDesignators": "U1", "totalNum": 2, "name": "chip"},
    {"componentCode": "C3", "selectStatus": 1, "topDesignators": "U2", "totalNum": 2, "name": "rare"},
    {"componentCode": "C4", "selectStatus": 2, "topDesignators": "J1", "totalNum": 2, "name": "unticked"},
    {"componentCode": None, "selectStatus": 2, "topDesignators": "J2", "totalNum": None, "name": "elsewhere"}]}


class FakeShop:
    """Account with one project, a stock and a cart. ``writes`` keeps what is sent to the cart."""

    def __init__(self, stock=None, in_cart=None):
        self.stock, self.in_cart, self.writes, self.queries = stock or {}, in_cart or {}, [], []

    def get(self, path, query=None):
        """Only the BOM is asked with GET here."""
        assert path == api.PROJECT_BOM_PATH
        self.queries.append(query)
        return BOM

    def post(self, path, body):
        """Project, Gerber file, stock and cart."""
        rows = {api.PROJECT_LIST_PATH: [{"projectBizKey": "p", "projectName": "Demo"}] if body.get("projectStatus") == "IN_PROGRESS" else [],
                api.PROJECT_FILES_PATH: [{"projectFileBizKey": "g", "fileName": "g.zip", "fileAccessId": 1}],
                api.INVENTORY_PATH: [{"componentCode": c, "privateStock": n} for c, n in self.stock.items()],
                api.CART_PAGE_PATH: [{"goodsResultVOList": [{"componentCode": c, "presaleNumber": n}]} for c, n in self.in_cart.items()]}[path]
        return {"list": rows, "pages": 1, "total": len(rows)}

    def write(self, path, body):
        """Fill the cart, as the site does: what is sent is ADDED."""
        for line in body["smtComponentAddCartGoodsVOS"]:
            self.writes.append((line["componentCode"], line["presaleNumber"]))
            self.in_cart[line["componentCode"]] = self.in_cart.get(line["componentCode"], 0) + line["presaleNumber"]


def run(monkeypatch, shop, answer=None, **options):
    """Call the tool for 2 boards. ``answer`` = reply to the form, ``None`` for a client without forms."""
    catalogue = {"C1": (0.0014, 10_000), "C2": (3.0, 50), "C3": (1.0, 1)}

    def get_part(_, code):
        """Catalogue of three parts. C3 has a single one left."""
        price, stock = catalogue[code]
        return {"model": code, "component_id": 7, "channel": "stock", "moq": 1, "stock": stock, "prices": tiers((1, price))}

    async def elicit(message, form):
        """Stand for the window of the client."""
        if answer is None:
            raise RuntimeError("no forms")
        return SimpleNamespace(action="accept", data=form(add_to_cart=answer))

    monkeypatch.setattr(server, "_client", shop)
    monkeypatch.setattr(server.catalog, "get_part", get_part)
    return asyncio.run(server.cart_from_project(SimpleNamespace(elicit=elicit), project_id="p", **{"boards": 2, **options}))


def test_only_what_is_missing_is_bought(monkeypatch):
    """The losses of the machines count, the stock is subtracted, and the user hears of each part that will lack."""
    shop = FakeShop(stock={"C1": 4, "C2": 2})
    plan = run(monkeypatch, shop)
    assert plan["status"] == "needs_confirmation" and shop.writes == []
    assert shop.queries == [{"projectFileBizKey": "g", "patchNum": 2}]
    (line,) = plan["lines"]
    # Two lines of the BOM share the code: 14 + 9 required for 6 placed. 23 - 4 = 19, billed 0.03, which pays 21.
    assert [line[k] for k in ("code", "placed", "required", "owned", "missing", "quantity", "spare", "line_usd")] == ["C1", 6, 23, 4, 19, 21, 2, 0.03]
    assert [c["code"] for c in plan["covered"]] == ["C2"]
    assert [s["code"] for s in plan["skipped"]] == ["C3"] and "stock 1" in plan["skipped"][0]["reason"]
    assert [u["references"] for u in plan["unmatched"]] == ["J1", "J2"]  # neither unticked nor unknown parts are bought


def test_running_twice_buys_once(monkeypatch):
    """The site adds to the cart: without looking at it, a second run would double the order."""
    shop = FakeShop()
    assert run(monkeypatch, shop, answer=False)["status"] == "declined" and shop.writes == []
    assert run(monkeypatch, shop, answer=True)["status"] == "done"
    assert shop.writes == [("C1", 28), ("C2", 2)]  # 23 required, billed 0.04, which pays 28
    assert run(monkeypatch, shop, answer=True)["status"] == "nothing_to_add" and len(shop.writes) == 2


def test_a_refused_cart_is_not_called_done(monkeypatch):
    """Seen on the real site: every request was refused (403) and the tool still answered "done", over an empty cart."""
    shop = FakeShop()

    def refuse(path, body):
        """Answer as the server did when the address had changed."""
        raise api.JlcApiError("code=403 message=Forbidden")

    shop.write = refuse
    answer = run(monkeypatch, shop, answer=True)
    assert answer["status"] == "failed" and "403" in answer["results"][0]["error"] and answer["cart"]["lines"] == []


def test_one_bad_part_does_not_block_the_others():
    """Seen on the real site: 16 lines were refused together because one part was no longer made. A lost answer is
    different: nothing is sent again, since the lines may already be in the cart.
    """
    sent = []

    class Site:
        """Refuses every request that holds C2, as JLCPCB does for a withdrawn part."""

        def write(self, path, body):
            """Keep the trace of each request."""
            codes = [line["componentCode"] for line in body["smtComponentAddCartGoodsVOS"]]
            sent.append(codes)
            if "LOST" in codes:
                raise api.JlcError("no answer")
            if "C2" in codes:
                raise api.JlcApiError("C2 is no longer manufactured", 500)

    def lines(*codes):
        """Minimal planned lines."""
        return [{"code": c, "component_id": 1, "quantity": 1, "channel": "stock"} for c in codes]

    results = cart.add_lines(Site(), lines("C1", "C2", "C3"))
    assert [(r["codes"], r["status"]) for r in results] == [(["C1"], "added"), (["C2"], "failed"), (["C3"], "added")]
    sent.clear()
    assert cart.add_lines(Site(), lines("C1", "LOST"))[0]["status"] == "failed" and len(sent) == 1


def test_a_withdrawn_part_is_told_before_the_cart_refuses_it():
    """The catalogue still shows a large stock for it. The proposed code is only reported, never bought instead."""
    row = {"componentCode": "C1", "componentId": 1, "componentModelEn": "M", "stockCount": 48_000, "minPurchaseNum": 1,
           "noBuyReason": "no longer made", "componentAlternativesCode": "C9"}
    part = server.catalog.to_part(row)
    plan = cart.plan_lines(lambda code: part, {"C1": 5})
    assert plan["lines"] == [] and plan["skipped"][0]["alternative"] == "C9" and "no longer made" in plan["skipped"][0]["reason"]
    assert server.catalog.to_part({**row, "noBuyReason": None})["not_buyable"] is None


def test_refusals(monkeypatch):
    """Without a number of boards or a BOM there is nothing to compute: say it rather than give an empty cart."""
    with pytest.raises(ValueError, match="boards"):
        run(monkeypatch, FakeShop(), boards=0)
    shop = FakeShop()
    shop.get = lambda path, query=None: {}
    with pytest.raises(ValueError, match="No matched BOM"):
        run(monkeypatch, shop)


def test_the_total_is_the_sum_of_the_rounded_lines():
    """Fifty lines at a fraction of a cent cost fifty cents, not one."""
    part = {"model": "m", "component_id": 1, "channel": "stock", "moq": 1, "stock": 100, "prices": tiers((1, 0.0001))}
    assert cart.plan_lines(lambda code: part, {f"C{i}": 1 for i in range(50)})["estimated_total_usd"] == 0.5
