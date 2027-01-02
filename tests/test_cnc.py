# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""Quotes: the request must have the shape of the website, and a doubtful price must never look firm."""
import pytest

from jlcpcb_account_mcp import cnc
from jlcpcb_account_mcp.client import JlcClient, JlcError

# Answers of the site, shortened to the fields that are read. Identifiers and amounts are invented.
# "uploadFlag" is true for a choice that the site only accepts with a 2D drawing.
MATERIALS = [{"materialCategoryName": "Aluminum", "cncMaterialVoList": [{
    "materialName": "Aluminum 6061", "materialAccessId": "m1", "thicknessLimitMin": 0.5, "thicknessLimitMax": 9999.99,
    "cncToleranceVOS": [{"toleranceValue": "ISO 2768 medium", "toleranceAccessId": "t1", "uploadFlag": False},
                        {"toleranceValue": "±0.05mm", "toleranceAccessId": "t2", "uploadFlag": True}],
    "cncRoughnessList": [{"roughnessValue": "Standard", "roughnessAccessId": "r1", "uploadFlag": False}]}]}]
# A finish is a tree: anodizing asks for a colour, and each colour then asks for a gloss.
GLOSS = {"optionName": "Gloss", "attributes": [{"parameterValue": "Matte", "craftAttributeAccessId": "g1", "option": None},
                                               {"parameterValue": "Glossy", "craftAttributeAccessId": "g2", "option": None}]}
FINISHES = [{"craftName": "Anodizing", "craftAccessId": "c1", "option": {"optionName": "Color", "attributes": [
    {"parameterValue": "Natural", "craftAttributeAccessId": "a1", "option": GLOSS},
    {"parameterValue": "Black", "craftAttributeAccessId": "a2", "option": GLOSS}]}}]
# One model with its two lead times and its fees. A fee of zero must not be shown.
PRICE = {"chargeWeight": 0.5, "deliveryTypeVOList": [
    {"deliveryTypeName": "Standard", "deliveryHour": 121, "totalGoodsPrice": 20.0},
    {"deliveryTypeName": "Expedited", "deliveryHour": 72, "totalGoodsPrice": 40.0}],
    "calculateCncGoodsInfoResponseList": [{"netWeightG": 95.0, "deliveryHours": 121, "goodsLimitValidate": True,
        "cncGoodsFeeDetailVO": {"autoPriceFlag": True, "goodsPrice": 20.0, "processFee": 15.0, "clampFee": 0.0},
        "quantityGoodsFeeTable": [{"quantity": 1, "unitPrice": 12.0, "totalPrice": 12.0}]}]}
# Only the first one is an offer: the second bills an account of the customer, the third has no price.
SHIPPING = [{"showOptions": "DHL", "cost": "21.84", "day": "2-4 business days", "support": True},
            {"showOptions": "My DHL Account", "cost": "2.00", "day": None, "support": True},
            {"showOptions": "Sea", "cost": None, "day": "34-40 business days", "support": False}]
# What `upload_model` returns.
MODEL = {"file": "a.step", "model_id": "p1", "volume_mm3": 1000.0, "size_mm": [10.0, 20.0, 30.0]}


class FakeSite:
    """Answers like jlccnc.com and keeps the requests."""

    def __init__(self, price=PRICE, states=(0, 2)):
        """``states``: state of the analysis at each question, 0 while it runs and 2 when it is finished."""
        self.price, self.states, self.sent = price, list(states), []

    def get(self, path, params=None):
        """Materials and finishes. Any other address is a fault of the module."""
        return {cnc.MATERIALS_PATH: MATERIALS, cnc.FINISHES_PATH: FINISHES}[path]

    def upload(self, path, field, file):
        """Accept a file at the right address and in the right field of the form only."""
        assert (path, field) == (cnc.UPLOAD_PATH, "files")
        return [{"fileInfoAccessId": "f1", "errorMsg": None}]

    def post(self, path, body):
        """Keep the request, then answer it."""
        self.sent.append((path, body))
        if path == cnc.RESULT_PATH:
            return {"parseStatus": self.states.pop(0), "productModelAccessId": "p1", "volume": 1000.0, "surfaceArea": 9.0,
                    "sizeX": 10.0, "sizeY": 20.0, "sizeZ": 30.0, "thinWall": False}
        return {cnc.PRICE_PATH: self.price, cnc.SHIPPING_PATH: SHIPPING, cnc.ANALYSE_PATH: True}[path]


def test_quote_sends_the_ids_of_the_chosen_options():
    """The user writes names and the site wants identifiers: a mistake here would price another part."""
    site = FakeSite()
    # The case of the letters is wrong on purpose: names are typed by hand.
    result = cnc.quote(site, MODEL, "aluminum 6061", "Anodizing / black / Glossy", quantity=2)
    line = dict(site.sent)[cnc.PRICE_PATH]["calculateCncGoodsInfoRequestList"][0]
    assert line["craftAttributeRelationDTOList"] == [{"craftAccessId": "c1", "craftAttributeAccessId": ["a2", "g2"]}]
    assert (line["materialAccessId"], line["toleranceAccessId"], line["sizeZ"], line["goodsQuantity"]) == ("m1", "t1", 30.0, 2)
    assert result["unit_usd"] == 10.0 and result["fees_usd"] == {"process": 15.0}


def test_a_level_left_out_takes_the_first_choice():
    """As in the form of the site: "Black" alone is black and matte."""
    assert cnc._finish_request(cnc.finishes(FakeSite(), "m1"), "Anodizing / Black")["craftAttributeAccessId"] == ["a2", "g1"]


@pytest.mark.parametrize("finish", ["Gold plating", "Anodizing / Purple", "Anodizing / Black / Matte / Thick"])
def test_an_unknown_finish_is_refused(finish):
    """Unknown finish, unknown colour, one level too many: an error, never the price of something else."""
    with pytest.raises(ValueError):
        cnc.quote(FakeSite(), MODEL, "Aluminum 6061", finish)


def test_only_real_shipping_methods_and_lead_times_in_days():
    """A method that cannot be chosen is not shown. 121 hours are 6 days, because a day that is started counts."""
    result = cnc.quote(FakeSite(), MODEL, "Aluminum 6061")
    assert [s["method"] for s in result["shipping"]] == ["DHL"]
    assert [(d["name"], d["days"]) for d in result["lead_times"]] == [("Standard", 6), ("Expedited", 3)]


def test_a_price_that_needs_a_person_is_not_automatic():
    """When the site refuses to price a model by itself, the result says so, and its reason comes first."""
    line = PRICE["calculateCncGoodsInfoResponseList"][0]
    refused = {**line, "goodsLimitValidate": False, "goodsLimitMessage": "Too large"}
    result = cnc.quote(FakeSite({**PRICE, "calculateCncGoodsInfoResponseList": [refused]}), MODEL, "Aluminum 6061")
    assert result["automatic"] is False and result["notes"][0] == "Too large"


def test_a_tight_tolerance_reminds_of_the_drawing():
    """This tolerance needs a 2D drawing, which the price asked here does not include."""
    assert any("only accepted" in n for n in cnc.quote(FakeSite(), MODEL, "Aluminum 6061", tolerance="±0.05mm")["notes"])


def test_upload_waits_for_the_analysis(tmp_path):
    """The identifier comes once the analysis is finished. Too long a wait and a wrong kind of file are errors."""
    part = tmp_path / "a.step"
    part.write_text("ISO-10303-21;")
    assert cnc.upload_model(FakeSite(), part, pause=0)["model_id"] == "p1"
    # Still running when the time is over: the time is negative, so the first question is also the last one.
    with pytest.raises(JlcError):
        cnc.upload_model(FakeSite(states=[0]), part, timeout=-1, pause=0)
    with pytest.raises(ValueError):
        cnc.upload_model(FakeSite(), tmp_path / "a.pdf")


def test_each_client_only_knows_its_own_site():
    """A client refuses the addresses of the other site. The one of the CNC site can write nothing, so no cart."""
    client = JlcClient(site=cnc.JLCCNC)
    # The cart of the CNC site, a price asked as a write, and a CNC price asked from the client of jlcpcb.com.
    for call in (lambda: client.post("/api/overseas3dpOrderPlatform/cncCart/addCart", {}), lambda: client.write(cnc.PRICE_PATH, {}),
                 lambda: JlcClient().post(cnc.PRICE_PATH, {})):
        with pytest.raises(ValueError):
            call()
    assert not cnc.JLCCNC.write
