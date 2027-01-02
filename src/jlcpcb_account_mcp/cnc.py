# Copyright (c) 2026 SCTG Development - Ronan Le Meillat
# SPDX-License-Identifier: MIT
"""CNC machining quotes of jlccnc.com: materials, finishes, prices and shipping for your own 3D models.

The site prices a STEP file by itself, in seconds. This module asks for the same prices and never goes further: no
cart, no order. The model has to be sent to the site first (``upload_model``), which is the only thing here that
leaves your computer.

What the automatic price does not know: threads, a tolerance for one surface, a masked area, an inspection report.
They go in a 2D drawing that a person reads after the order; the final price may then change. ``quote`` repeats this
in its ``notes`` so that nobody takes the number for a firm offer.
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from .client import JlcClient, JlcError, Site

_API = "/api/overseas3dpOrderPlatform/"
MATERIALS_PATH = _API + "cncMaterial/listCncMaterial"  # GET
FINISHES_PATH = _API + "craftOption/listCraftOptionByMaterialAccessId"  # GET
ANALYSE_PATH = _API + "file/analysisFile"  # POST: starts the analysis of an uploaded file
RESULT_PATH = _API + "file/pollAnalysisFileResult"  # POST
PRICE_PATH = _API + "cncCart/calculateBatchGoodsInfoForFront"  # POST: computes, does not touch the cart
SHIPPING_PATH = _API + "cncCart/calculateShippingCost"  # POST: computes only
UPLOAD_PATH = _API + "file/uploadDrawFile"  # multipart, field "files"

JLCCNC = Site("https://jlccnc.com/", get=frozenset({MATERIALS_PATH, FINISHES_PATH}),
              post=frozenset({ANALYSE_PATH, RESULT_PATH, PRICE_PATH, SHIPPING_PATH}), upload=frozenset({UPLOAD_PATH}))

# The site also takes 2D drawings and archives, but it only prices a STEP model by itself.
MODEL_TYPES = (".step", ".stp")
MAX_BYTES = 100 * 1024 * 1024
# "CNC" among the products that share this API (3D printing, sheet metal...).
_BUSINESS_TYPE = 8
# State of the analysis: 0 = running, 2 = finished.
_FINISHED = 2


def materials(client: JlcClient) -> list[dict[str, Any]]:
    """Materials on offer: ``name``, ``category``, ``id``, thickness limits, tolerances and appearance levels.

    An option in ``needs_drawing`` is only accepted with a 2D drawing.
    """
    found = []
    for category in client.get(MATERIALS_PATH):
        for m in category["cncMaterialVoList"]:
            tolerances, looks = m["cncToleranceVOS"], m["cncRoughnessList"]
            # Names lead to identifiers: the user writes names, and the price is asked with identifiers.
            found.append({
                "name": m["materialName"], "category": category["materialCategoryName"], "id": m["materialAccessId"],
                "thickness_mm": [m["thicknessLimitMin"], m["thicknessLimitMax"]],
                "tolerances": {t["toleranceValue"]: t["toleranceAccessId"] for t in tolerances},
                "appearances": {r["roughnessValue"]: r["roughnessAccessId"] for r in looks},
                "needs_drawing": [t["toleranceValue"] for t in tolerances if t["uploadFlag"]]
                                 + [r["roughnessValue"] for r in looks if r["uploadFlag"]]})
    return found


def finishes(client: JlcClient, material_id: str) -> list[dict[str, Any]]:
    """Surface finishes of a material: ``name``, ``id``, ``remark`` and the tree of its ``options`` (colour, gloss...)."""
    def tree(option: dict[str, Any] | None) -> dict[str, Any] | None:
        """Keep the name of the option and its choices, each with its own next option."""
        if not option:
            return None
        return {"name": option["optionName"], "choices": [
            {"value": a.get("parameterValue") or a.get("value"), "id": a["craftAttributeAccessId"], "next": tree(a.get("option"))}
            for a in option["attributes"]]}

    answer = client.get(FINISHES_PATH, {"materialAccessId": material_id, "businessType": _BUSINESS_TYPE})
    return [{"name": c["craftName"], "id": c["craftAccessId"], "remark": c.get("craftDesc"), "options": tree(c.get("option"))}
            for c in answer]


def _pick(items: list[dict[str, Any]], key: str, wanted: str, what: str) -> dict[str, Any]:
    """The item whose ``key`` is ``wanted``, without regard to case; an error that lists the choices otherwise."""
    for item in items:
        if str(item[key]).lower() == wanted.strip().lower():
            return item
    raise ValueError(f"Unknown {what} {wanted!r}. Choices: {', '.join(str(i[key]) for i in items)}")


def _finish_request(offered: list[dict[str, Any]], finish: str) -> dict[str, Any]:
    """Turn ``"Anodizing / Black / Matte"`` into what the site expects.

    A level that is left out takes its first choice, as the form of the site does.
    """
    name, *wanted = [part.strip() for part in finish.split("/")]
    chosen = _pick(offered, "name", name, "finish")
    ids, option = [], chosen["options"]
    # Each choice carries the next level, so the number of levels depends on the choices themselves.
    while option:
        choice = _pick(option["choices"], "value", wanted.pop(0), option["name"].lower()) if wanted else option["choices"][0]
        ids.append(choice["id"])
        option = choice["next"]
    # A level that this finish does not have. Ignored in silence, it would give the price of another finish.
    if wanted:
        raise ValueError(f"The finish {name!r} has no option for {' / '.join(wanted)!r}")
    return {"craftAccessId": chosen["id"], "craftAttributeAccessId": ids}


def upload_model(client: JlcClient, file: Path, timeout: float = 120, pause: float = 3) -> dict[str, Any]:
    """Send a STEP model to jlccnc.com and wait for its analysis. The caller must have the user's consent.

    Returns ``model_id``, the ``size_mm`` of its box, ``volume_mm3``, ``area_mm2`` and ``thin_wall`` (a wall that the
    site judges fragile). The identifier stays valid: ask for as many prices as needed without sending the file again.
    """
    if file.suffix.lower() not in MODEL_TYPES:
        raise ValueError(f"{file.name}: only {' and '.join(MODEL_TYPES)} models get an automatic price")
    if file.stat().st_size >= MAX_BYTES:
        raise ValueError(f"{file.name}: the site refuses files of 100 MB and more")
    sent = client.upload(UPLOAD_PATH, "files", file)[0]
    if sent.get("errorMsg"):
        raise JlcError(f"{file.name}: {sent['errorMsg']}")
    ids = [sent["fileInfoAccessId"]]
    # The upload only stores the file. The size and the volume, which the price needs, come from this analysis.
    client.post(ANALYSE_PATH, ids)
    end = time.monotonic() + timeout
    while True:
        found = client.post(RESULT_PATH, ids)
        if found.get("errorMsg"):
            raise JlcError(f"{file.name}: {found['errorMsg']}")
        if found.get("parseStatus") == _FINISHED:
            break
        if time.monotonic() > end:
            raise JlcError(f"{file.name}: no result of the analysis after {timeout:.0f} s")
        time.sleep(pause)
    return {"file": file.name, "model_id": found["productModelAccessId"], "volume_mm3": found["volume"],
            "size_mm": [found["sizeX"], found["sizeY"], found["sizeZ"]], "area_mm2": found["surfaceArea"],
            "assembly": bool(found.get("assembleFlag")), "thin_wall": bool(found.get("thinWall"))}


def quote(client: JlcClient, model: dict[str, Any], material: str, finish: str | None = None, quantity: int = 1,
          tolerance: str = "ISO 2768 medium", appearance: str = "Standard", country: str = "FR") -> dict[str, Any]:
    """Price of one model, as the site computes it. Orders nothing.

    ``model`` comes from ``upload_model``; ``finish`` is like ``"Anodizing / Black / Matte"``, ``None`` leaves the part
    as machined. Prices are in USD, without VAT, customs duty nor shipping.
    Returns the total of the quantity with its parts (``fees_usd``), the price of other quantities, the lead times with
    their prices and the shipping methods. ``automatic`` is False when the site wants a person to make the price: the
    amounts are then not to be trusted.
    """
    if quantity < 1:
        raise ValueError("quantity must be 1 or more")
    kind = _pick(materials(client), "name", material, "material")
    # These tables are {name: identifier}. `_pick` wants a list, and gives the error that names the choices.
    levels = lambda table, wanted, what: _pick([{"name": n, "id": i} for n, i in table.items()], "name", wanted, what)
    crafts = [_finish_request(finishes(client, kind["id"]), finish)] if finish else []
    x, y, z = model["size_mm"]
    size = {"sizeX": x, "sizeY": y, "sizeZ": z}
    answer = client.post(PRICE_PATH, {
        "needMockPrice": True, "countryCode": country, "batchNum": None, "deliveryTypeQuoteAccessId": None,
        "calculateCncGoodsInfoRequestList": [{
            "businessId": uuid.uuid4().hex, "goodsQuantity": quantity, "reorderFlag": False,
            "materialAccessId": kind["id"], "productModelAccessId": model["model_id"], "craftAttributeRelationDTOList": crafts,
            "toleranceAccessId": levels(kind["tolerances"], tolerance, "tolerance")["id"],
            "roughnessAccessId": levels(kind["appearances"], appearance, "appearance")["id"],
            **size, "volume": model["volume_mm3"]}]})
    line = answer["calculateCncGoodsInfoResponseList"][0]
    fees = line.get("cncGoodsFeeDetailVO") or {}
    total, weight = fees.get("goodsPrice"), answer.get("chargeWeight")
    shipping = []
    if total is not None and weight is not None:
        offers = client.post(SHIPPING_PATH, {"countryCode": country, "orderTotalFee": total, "chargeWeight": weight,
                                             "businessSizeQOS": [size], "businessType": None})
        # The last methods bill an account of the customer at the carrier: their price is only a handling fee.
        shipping = [{"method": s["showOptions"], "price_usd": float(s["cost"]), "days": s["day"]}
                    for s in offers if s.get("support") and s.get("cost") and s.get("day")]
    notes = ["Automatic price in USD, without VAT, duty nor shipping; the site may change it after a manual review.",
             "Threads, fits and masked areas are not in this price: they need a 2D drawing (PDF) with the order."]
    if line.get("goodsLimitMessage"):
        notes.insert(0, line["goodsLimitMessage"])
    if {tolerance, appearance} & set(kind["needs_drawing"]):
        notes.append("This tolerance or appearance is only accepted with a 2D drawing.")
    return {"file": model.get("file"), "material": kind["name"], "finish": finish, "tolerance": tolerance, "appearance": appearance,
            "quantity": quantity, "automatic": bool(fees.get("autoPriceFlag")) and line.get("goodsLimitValidate", True),
            "total_usd": total, "unit_usd": round(total / quantity, 2) if total is not None else None,
            "fees_usd": {name[:-3]: value for name, value in fees.items() if name.endswith("Fee") and value},
            "net_weight_g": line.get("netWeightG"), "charge_weight_kg": weight,
            "quantities": [{"quantity": q["quantity"], "unit_usd": q["unitPrice"], "total_usd": q["totalPrice"]}
                           for q in line.get("quantityGoodsFeeTable") or []],
            "lead_times": [{"name": d["deliveryTypeName"], "total_usd": d["totalGoodsPrice"],
                            "days": _days(d, line.get("deliveryHours"))}
                           for d in answer.get("deliveryTypeVOList") or []],
            "shipping": shipping, "notes": notes}


def _days(delivery: dict[str, Any], standard_hours: float | None) -> int | None:
    """Days of production of a lead time, as the page shows them: whole days, rounded up.

    The site gives the hours of the standard and of the urgent one. The economic one is the standard one plus days.
    """
    hours = delivery.get("deliveryHour") or standard_hours
    return -(-int(hours) // 24) if hours else None
