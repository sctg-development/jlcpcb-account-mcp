# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Past orders: personal data must never come out, and a name chosen by the website must never leave the folder."""
import json

import pytest

from jlcpcb_account_mcp import orders
from jlcpcb_account_mcp.client import BATCH_ORDERS_PATH, ORDER_BATCHES_PATH, JlcClient

SECRET = "12 Private Street"
BOARD = {"orderCode": "Y1", "myOrdersRecord": {"linkAddress": SECRET, "orderFileName": "../../my board",
                                               "orderFileUrl": "/file/download?uuid=abc&businessType=example"}}
ASSEMBLY = {"orderCode": "SMT1", "myOrdersRecord": {"orderFileName": "my board", "bomFileUrl": "/file/smtFileDownload?uuid=d&fileType=bom",
                                                    "coordinateFileUrl": "/file/smtFileDownload?uuid=d&fileType=coordinate"}}


class FakeSite:
    """Two pages of one payment each; the files are in ``answers``, by the value of ``uuid`` and ``fileType``."""

    def __init__(self, answers=None):
        self.answers, self.asked = answers or {}, []

    def post(self, path, body):
        """Direct calls: the list of the payments only. The detail must come from ``watch``."""
        if path == ORDER_BATCHES_PATH:
            code = {1: "Y2", 2: "Y1"}[body["currentPage"]]
            return {"pages": 2, "list": [{"batchNum": "W" + code, "batchCreateTime": 1688557346000, "batchStatus": "shipped",
                    "createSubCustomerName": SECRET, "payUnionSecondVO": {"totalFee": 99.5, "orderInfoVOList": [
                        {"orderCode": c, "orderType": "order_pcb", "orderStatus": "shipped"} for c in (code, "SMT1")[:body["currentPage"]]]}}]}
        raise AssertionError(f"direct call of {path}")

    def watch(self, page, path, wanted, action):
        """The page of the orders, which receives the detail of one payment after the search ``action``."""
        assert (page, path) == (orders.ORDERS_PAGE, BATCH_ORDERS_PATH) and "call(box, \"" in action
        data = {"unionOrderInfoVOList": [BOARD, ASSEMBLY]}
        assert wanted(data) and not wanted({"unionOrderInfoVOList": []})
        return data

    def download(self, path, params):
        """Keeps the request, to check that the link of the website is followed as it is."""
        self.asked.append((path, params))
        return self.answers[params.get("fileType", "gerber")]


def test_every_page_is_read_and_nothing_personal_comes_out():
    """The assistant reads what the tool returns, so an address or an amount must be dropped before.

    The two pages check that an old order is found too: the website shows fifteen payments at once.
    """
    found = orders.list_batches(FakeSite())
    assert [b["batch"] for b in found] == ["WY2", "WY1"]
    assert found[0]["date"] == "2023-07-05"
    assert SECRET not in json.dumps(found) and "99.5" not in json.dumps(found)


def test_gerbers_are_saved_inside_the_folder(tmp_path):
    """The name of the archive was typed by a person on the website: it may hold ``../``.

    The number is given as the website prints it, with the customer code, and in lower case.
    """
    folder = tmp_path / "files"
    site = FakeSite({"gerber": b"PK\x03\x04zip"})
    result = orders.download_files(site, "y1-1234567A", folder)
    assert site.asked == [("/file/download", {"uuid": "abc", "businessType": "example"})]
    assert [p.name for p in folder.iterdir()] == ["Y1_gerber_.._.._my_board.zip"]
    assert SECRET not in json.dumps(result)
    # The second run asks for nothing.
    assert orders.download_files(site, "Y1", folder)["files"][0]["status"] == "exists" and len(site.asked) == 1


def test_an_assembly_gives_its_two_lists(tmp_path):
    """The website keeps the format that was sent, text or Excel, but does not say which: the first bytes do."""
    result = orders.download_files(FakeSite({"bom": b"Comment,Designator\n", "coordinate": b"PK\x03\x04"}), "SMT1", tmp_path)
    assert [(f["kind"], f["file"].rsplit(".")[-1]) for f in result["files"]] == [("bom", "csv"), ("placement", "xlsx")]


def test_a_message_of_the_site_is_not_saved_as_a_file(tmp_path):
    """A closed session answers with a page and the status 200. Saved as Gerbers, it would be found much later."""
    result = orders.download_files(FakeSite({"gerber": b"<html>login"}), "Y1", tmp_path)
    assert result["files"][0]["status"] == "failed" and not list(tmp_path.iterdir())


def test_unknown_order(tmp_path):
    """An error, and not an empty list of files, which would look like an order without files."""
    with pytest.raises(LookupError):
        orders.download_files(FakeSite(), "Y99", tmp_path)


def test_only_the_file_addresses_can_be_downloaded():
    """The lists of addresses are the promise of the README: they must refuse before anything is sent.

    No browser runs during the tests, so a request that passed the list would raise another error.
    """
    with pytest.raises(ValueError, match="not allowed"):
        JlcClient().download("/user-center/invoice", {})
    with pytest.raises(ValueError, match="not allowed"):
        JlcClient().watch("user-center/", "/api/other", bool, "")
