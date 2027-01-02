# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Price of a board: what is kept of the answers, and what the module can never do. No network, no browser."""
import json

import pytest

from jlcpcb_account_mcp import quote
from jlcpcb_account_mcp.cache import Cache
from jlcpcb_account_mcp.client import JlcClient, JlcError, _Recorder

# Invented amounts. The names are those of the site; the customer must never come out.
ANSWER = {"pcbRealMoney": 20.0, "smtDummyMoney": 100.0, "totalRealMoney": 120.0, "customerInfo": {"customerCode": "SECRET"}, "itemCosts": {
    "orderTotalWeight": 800, "customerOrderDetail": {"nickName": "SECRET"}, "achieveDateList": [
        {"name": "3 days", "urgentFrontDesc": "3 days", "holidayFrontDesc": "5 days", "holidayStatus": True, "price": 0}],
    "smtPriceInfo": {"smtProjectMoney": 60.0, "materialMoney": 30.0, "padMoney": 4.0}}}


def test_price_of_an_assembly_without_the_customer():
    """The fees are named, what they do not explain is shown, and nothing about the customer is kept."""
    result = quote.summarise(ANSWER, True)
    assert (result["board_usd"], result["assembly_usd"], result["total_usd"], result["weight_g"]) == (20.0, 100.0, 120.0, 800)
    assert result["fees_usd"] == {"setup": 60.0, "parts": 30.0, "surface_joints": 4.0}
    # 6 is what remains of 100 after 60, 30 and 4. The delay is the longer one, because the site says that holidays
    # count.
    assert result["unexplained_usd"] == 6.0 and result["lead_times"] == [{"days": "5 days", "extra_usd": 0}]
    assert "SECRET" not in json.dumps(result)


def test_price_of_a_bare_board():
    """The page of a bare board gives other fields. Without assembly, there are no fees to name."""
    result = quote.summarise({"orderCountTolls": {"dummyMoney": 25.1}, "orderTotalWeight": 199.5}, False)
    assert (result["total_usd"], result["assembly_usd"], result["weight_g"]) == (25.1, 0.0, 199.5) and "fees_usd" not in result


def test_nothing_here_reaches_the_cart_or_presses_another_button():
    """Guards the lists of the module: no address and no button may lead to the cart or to a payment."""
    site = quote.JLCQUOTE
    assert not site.write and not site.upload
    assert not any("cart/add" in path.lower() or "order/submit" in path.lower() for path in site.post | site.get | site.watched)
    assert not any("CART" in label.upper() or "PAY" in label.upper() for label in quote._BUTTONS)
    # Refused before the page is touched: there is none here.
    with pytest.raises(ValueError):
        quote._Page(None).press("SAVE TO CART")


def test_a_carrier_above_its_limit_is_not_offered():
    """The site lists a carrier even above the value that it takes. Without a limit, any value is accepted."""
    assert quote._limit("\u2264$150") == 150 and quote._limit("\u2264$1,500") == 1500 and quote._limit(None) == float("inf")


def test_wrong_requests_never_open_the_browser(tmp_path):
    """A parts list alone, an unknown side and a wrong archive are refused first: there is no client here."""
    gerbers = tmp_path / "a.zip"
    gerbers.write_bytes(b"x")
    for changes in ({"bom": gerbers}, {"sides": "left"}):
        with pytest.raises(ValueError):
            quote.quote(None, gerbers, **changes)
    with pytest.raises(ValueError):
        quote.quote(None, tmp_path / "a.kicad_pcb")


class Socket:
    """A browser that answers each command and sends the events of ``script`` before the answer."""

    def __init__(self, script):
        """``script``: for each command, the events that come before its first answer."""
        self.script, self.queue = script, []

    def send(self, text):
        """Take a command, then prepare its events and its answer. The two bodies tell an old price from a new one."""
        message = json.loads(text)
        self.queue += [json.dumps(e) for e in self.script.pop(message["method"], [])]
        bodies = {"r1": '{"code": 200, "data": "old"}', "r2": '{"code": 200, "data": "new"}'}
        self.queue.append(json.dumps({"id": message["id"], "result": {"body": bodies.get(message["params"].get("requestId"))}}))

    def recv(self, timeout=None):
        """Next message. When there is none, the wait ends at once, as if its time were over."""
        if not self.queue:
            raise TimeoutError
        return self.queue.pop(0)


def events(request, url):
    """The two events of one request: it leaves, then its answer is complete."""
    return [{"method": "Network.requestWillBeSent", "params": {"requestId": request, "request": {"url": url}}},
            {"method": "Network.loadingFinished", "params": {"requestId": request}}]


def test_the_recorder_keeps_the_last_watched_answer_only():
    """The form asks for a price at each change: only the last one is right. Other addresses are never kept."""
    url = "https://" + quote.BOARD_PRICE
    tab = _Recorder(Socket({"Page.navigate": events("r1", url) + events("x", "https://cart.jlcpcb.com/api/other") + events("r2", url + "?_t=1")}),
                    quote.JLCQUOTE.watched)
    tab.call("Page.navigate")
    assert tab.answer(quote.BOARD_PRICE, 1)["data"] == "new"
    # Given once only: the next action must not receive the answer to this one.
    assert tab.answer(quote.BOARD_PRICE, 0) is None
    with pytest.raises(ValueError):
        tab.answer("cart.jlcpcb.com/api/other", 1)


def test_a_path_outside_the_list_is_refused_from_a_held_tab():
    """A caller that already holds a tab goes through the same list of addresses."""
    with pytest.raises(ValueError):
        JlcClient(site=quote.JLCQUOTE).post_from(None, "/api/overseas-core-platform/newShoppingCart/addCart", {})


def test_drawings_in_the_cache(tmp_path):
    """What was learnt about a part is kept, even when it is "the catalogue does not draw it"."""
    cache = Cache(tmp_path / "c.sqlite3")
    cache.save_drawings({"C1": {"title": "t"}, "C2": None})
    # "Not drawn" and "never seen" are two answers.
    assert cache.load_drawings({"C1", "C2", "C3"}) == {"C1": {"title": "t"}, "C2": None}


class Window:
    """A page that shows one notice after the list of the parts, and leaves the list once it is accepted."""

    def __init__(self, notice):
        # The window is also its own tab: the module waits on the tab and presses on the page.
        self.notice, self.pressed, self.tab = notice, [], self

    def until(self, *_):
        """Everything is already there."""

    def pause(self, _):
        """No time passes in a test."""

    def press(self, label, *_):
        """Keep the name of the button. "Confirm" closes the notice."""
        self.pressed.append(label)
        if label == "Confirm":
            self.notice = ""

    def js(self, script):
        """Text of the notice, or "no" to any other question about the page."""
        # The list of the parts is left as soon as no notice covers it.
        return self.notice if script == quote._NOTICE else False


def test_only_the_sentence_that_the_user_accepts_is_ticked():
    """A yes to one sentence never answers another one: with any other notice, the quote stops."""
    guide, risks = "I have read the design guide.", "I have read the guide and understand the potential risks of using other designs."
    page = Window(guide)
    quote._to_preview(page, [], guide)
    assert page.pressed == ["NEXT", "Confirm"]
    # Nothing accepted, then another sentence than the one shown, then one about risks, which is only accepted on the
    # site.
    for notice, accepted in ((guide, None), (risks, guide), (risks, risks)):
        page = Window(notice)
        with pytest.raises(JlcError, match="accept a notice"):
            quote._to_preview(page, [], accepted)
        assert "Confirm" not in page.pressed
