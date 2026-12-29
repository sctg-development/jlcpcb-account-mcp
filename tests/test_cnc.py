"""Quotes: the request must have the shape of the website, and a doubtful price must never look firm."""
import pytest

from jlcpcb_account_mcp import cnc
from jlcpcb_account_mcp.client import JlcClient, JlcError

MATERIALS = [{"materialCategoryName": "Aluminum", "cncMaterialVoList": [{
    "materialName": "Aluminum 6061", "materialAccessId": "m1", "thicknessLimitMin": 0.5, "thicknessLimitMax": 9999.99,
    "cncToleranceVOS": [{"toleranceValue": "ISO 2768 medium", "toleranceAccessId": "t1", "uploadFlag": False},
                        {"toleranceValue": "±0.05mm", "toleranceAccessId": "t2", "uploadFlag": True}],
    "cncRoughnessList": [{"roughnessValue": "Standard", "roughnessAccessId": "r1", "uploadFlag": False}]}]}]
GLOSS = {"optionName": "Gloss", "attributes": [{"parameterValue": "Matte", "craftAttributeAccessId": "g1", "option": None},
                                               {"parameterValue": "Glossy", "craftAttributeAccessId": "g2", "option": None}]}
FINISHES = [{"craftName": "Anodizing", "craftAccessId": "c1", "option": {"optionName": "Color", "attributes": [
    {"parameterValue": "Natural", "craftAttributeAccessId": "a1", "option": GLOSS},
    {"parameterValue": "Black", "craftAttributeAccessId": "a2", "option": GLOSS}]}}]
PRICE = {"chargeWeight": 0.5, "deliveryTypeVOList": [
    {"deliveryTypeName": "Standard", "deliveryHour": 121, "totalGoodsPrice": 20.0},
    {"deliveryTypeName": "Expedited", "deliveryHour": 72, "totalGoodsPrice": 40.0}],
    "calculateCncGoodsInfoResponseList": [{"netWeightG": 95.0, "deliveryHours": 121, "goodsLimitValidate": True,
        "cncGoodsFeeDetailVO": {"autoPriceFlag": True, "goodsPrice": 20.0, "processFee": 15.0, "clampFee": 0.0},
        "quantityGoodsFeeTable": [{"quantity": 1, "unitPrice": 12.0, "totalPrice": 12.0}]}]}
SHIPPING = [{"showOptions": "DHL", "cost": "21.84", "day": "2-4 business days", "support": True},
            {"showOptions": "My DHL Account", "cost": "2.00", "day": None, "support": True},
            {"showOptions": "Sea", "cost": None, "day": "34-40 business days", "support": False}]
MODEL = {"file": "a.step", "model_id": "p1", "volume_mm3": 1000.0, "size_mm": [10.0, 20.0, 30.0]}


class FakeSite:
    """Answers like jlccnc.com and keeps the requests."""

    def __init__(self, price=PRICE, states=(0, 2)):
        self.price, self.states, self.sent = price, list(states), []

    def get(self, path, params=None):
        return {cnc.MATERIALS_PATH: MATERIALS, cnc.FINISHES_PATH: FINISHES}[path]

    def upload(self, path, field, file):
        assert (path, field) == (cnc.UPLOAD_PATH, "files")
        return [{"fileInfoAccessId": "f1", "errorMsg": None}]

    def post(self, path, body):
        self.sent.append((path, body))
        if path == cnc.RESULT_PATH:
            return {"parseStatus": self.states.pop(0), "productModelAccessId": "p1", "volume": 1000.0, "surfaceArea": 9.0,
                    "sizeX": 10.0, "sizeY": 20.0, "sizeZ": 30.0, "thinWall": False}
        return {cnc.PRICE_PATH: self.price, cnc.SHIPPING_PATH: SHIPPING, cnc.ANALYSE_PATH: True}[path]


def test_quote_sends_the_ids_of_the_chosen_options():
    site = FakeSite()
    result = cnc.quote(site, MODEL, "aluminum 6061", "Anodizing / black / Glossy", quantity=2)
    line = dict(site.sent)[cnc.PRICE_PATH]["calculateCncGoodsInfoRequestList"][0]
    assert line["craftAttributeRelationDTOList"] == [{"craftAccessId": "c1", "craftAttributeAccessId": ["a2", "g2"]}]
    assert (line["materialAccessId"], line["toleranceAccessId"], line["sizeZ"], line["goodsQuantity"]) == ("m1", "t1", 30.0, 2)
    assert result["unit_usd"] == 10.0 and result["fees_usd"] == {"process": 15.0}


def test_a_level_left_out_takes_the_first_choice():
    assert cnc._finish_request(cnc.finishes(FakeSite(), "m1"), "Anodizing / Black")["craftAttributeAccessId"] == ["a2", "g1"]


@pytest.mark.parametrize("finish", ["Gold plating", "Anodizing / Purple", "Anodizing / Black / Matte / Thick"])
def test_an_unknown_finish_is_refused(finish):
    with pytest.raises(ValueError):
        cnc.quote(FakeSite(), MODEL, "Aluminum 6061", finish)


def test_only_real_shipping_methods_and_lead_times_in_days():
    result = cnc.quote(FakeSite(), MODEL, "Aluminum 6061")
    assert [s["method"] for s in result["shipping"]] == ["DHL"]
    assert [(d["name"], d["days"]) for d in result["lead_times"]] == [("Standard", 6), ("Expedited", 3)]


def test_a_price_that_needs_a_person_is_not_automatic():
    line = PRICE["calculateCncGoodsInfoResponseList"][0]
    refused = {**line, "goodsLimitValidate": False, "goodsLimitMessage": "Too large"}
    result = cnc.quote(FakeSite({**PRICE, "calculateCncGoodsInfoResponseList": [refused]}), MODEL, "Aluminum 6061")
    assert result["automatic"] is False and result["notes"][0] == "Too large"


def test_a_tight_tolerance_reminds_of_the_drawing():
    assert any("only accepted" in n for n in cnc.quote(FakeSite(), MODEL, "Aluminum 6061", tolerance="±0.05mm")["notes"])


def test_upload_waits_for_the_analysis(tmp_path):
    part = tmp_path / "a.step"
    part.write_text("ISO-10303-21;")
    assert cnc.upload_model(FakeSite(), part, pause=0)["model_id"] == "p1"
    with pytest.raises(JlcError):
        cnc.upload_model(FakeSite(states=[0]), part, timeout=-1, pause=0)
    with pytest.raises(ValueError):
        cnc.upload_model(FakeSite(), tmp_path / "a.pdf")


def test_each_client_only_knows_its_own_site():
    client = JlcClient(site=cnc.JLCCNC)
    for call in (lambda: client.post("/api/overseas3dpOrderPlatform/cncCart/addCart", {}), lambda: client.write(cnc.PRICE_PATH, {}),
                 lambda: JlcClient().post(cnc.PRICE_PATH, {})):
        with pytest.raises(ValueError):
            call()
    assert not cnc.JLCCNC.write
