# JLCPCB internal API (observed 2026-12-18)

Base: `https://jlcpcb.com`. All calls below are `POST` with
`content-type: application/json`, authenticated by the **session cookies only**
(call them from a page on jlcpcb.com with `credentials:'include'`).
Responses are `{code, message|msg, data}`; `code` 200 = success, 101 = server error.

> Unofficial and unstable. Re-check with `discovery-method.md` if a call breaks.

## 1. My inventory

`/api/overseas-smt-component-order-platform/v1/overseasSmtComponentOrder/myLibrary/selectPresaleComponentStockPage`

```json
{"pageNum":1,"pageSize":100,"keyWord":"","inStock":false,
 "partsTypeList":[],"pcbaTypeList":[],"sortField":"updateTime","sortOrder":"desc"}
```
* `pageSize` is capped at **100** (`"pageSize cannot exceed 100"`).
* `data.total`, `data.list[]` with: `componentCode` (LCSC `Cxxxx`), `componentModel`,
  `componentSpecification` (package), `componentBrand`, `partsType` (BASIC/EXTENDED),
  `privateStock` (**the user's own physical stock**), `overseasShopStock`,
  `overseasPostStock`, `idleStock`, `warnQuantity`, `stockSituation`.
* No price: join with the catalogue (section 2) for valuation.
* Related: `.../myLibrary/selectMyLibSortAndCount` (count per category).

## 2. Catalogue search / part lookup

`/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList/v2`

Request fields that matter:

| Field | Meaning |
|---|---|
| `presaleType` | `"stock"` = JLCPCB in-stock parts (**immediate stock**), `"post"` and `"buy"` = other supply channels (same part may appear in several) |
| `searchType` | `2` free-text/part-number search; `3` category browse (with `firstSortName/secondSortName/firstSortId/secondSortId`); `1` facet/count only (`pageSize:0`) |
| `keyword` | Part number (`C105637`) or text. **Use ASCII**: `"1k 0603"` works, `"1kΩ"` returns 0 |
| `componentSpecificationList` | Package keys, exact: `["0603"]`. `"0603x2"` is a *resistor array*, not a chip resistor |
| `componentBrandList` | Brand keys, e.g. `["YAGEO"]` |
| `startStockNumber` | Minimum stock filter (e.g. `100000`) |
| `sortMode` / `sortASC` | e.g. `"STOCK_SORT"` with `"ASC"`/`"DESC"` |
| `currentPage`, `pageSize` | pagination; 100 per page works |
| `paramList`, `componentAttributeList` | **Ignored (paramList) or rejected (componentAttributeList, code 101)** by this endpoint — filter parameters client-side, see below |

Response `data.componentPageInfo.{total,list[]}`; useful row fields:

| Field | Meaning |
|---|---|
| `componentCode`, `componentModelEn`, `componentBrandEn`, `componentSpecificationEn`, `componentTypeEn`, `describe` | identity |
| `componentLibraryType` | `base` (Basic), `expand` (Extended); `preferredComponentFlag` |
| `stockCount` | catalogue stock; `canPresaleNumber` quantity that can be ordered now |
| `componentPrices[]` | price tiers `{startNumber,endNumber(-1 = open),productPrice}` (USD) |
| `minPurchaseNum` | MOQ; `leastPatchNumber` assembly lot; `encapsulationNumber` reel size |
| `attributes[]` | `{attribute_name_en, attribute_value_name}` e.g. `Resistance=1kΩ`, `Power(Watts)=100mW`, `Tolerance=±1%` |

## 3. Facets (available filter values)

`/api/overseas-pcb-order/v1/componentSearch/filterComponentAttribute`

```json
{"baseQueryDto":{"componentSpecificationList":["0603"],"componentTypeIdList":[2980],
  "productTypeIdList":[1],"componentBrandList":[],"orderLibraryTypeList":[],
  "packageTypeList":[],"filterType":null,"keyword":null,"queryShelveStatus":null},
 "catalogLevel":2,"nowCondition":"componentSpecificationList","paramList":[],"queryString":null}
```
Returns the filter tree with counts. In category mode the parameters are in
`data.paramList` / `data.paramRangeList` (e.g. `Power(Watts)`, `Resistance`);
in keyword mode they are in `parentParamList`. Applying a parameter filter uses
`"paramList":[{"paramName":"Capacitance","paramValueList":["0.2pF"]}]` (captured
for capacitors); it did not return results for resistors in our test, so it is
**not** relied upon. Category ids seen: Resistors `productTypeId 1`,
Chip Resistor - Surface Mount `componentTypeId 2980`.

## Recipe: "1k, 0603, >= 75 mW, in immediate stock"

Implemented in `tools/query_resistor_example.js`:

1. List: `presaleType:"stock"`, `searchType:2`, `keyword:"1k 0603"`,
   `componentSpecificationList:["0603"]`, `pageSize:100`, loop pages until
   `total` rows are read (371 rows, 4 calls, 800 ms apart).
2. Client-side filter on each row:
   `componentTypeEn == "Chip Resistor - Surface Mount"`,
   `attributes.Resistance == 1kΩ` (compare with `\u03a9`/`\u2126`),
   `attributes["Power(Watts)"]` parsed to watts `>= 0.075`, `stockCount > 0`.
   (The keyword also returns ferrite beads and thermistors: the type filter is required.)
3. Present code, model, brand, power, tolerance, `componentLibraryType`
   (Basic parts have no extra feeder fee on JLCPCB assembly), `stockCount`,
   `minPurchaseNum`, `leastPatchNumber`, `encapsulationNumber` and the price at
   the quantities of interest. Result on 2026-12-18: 249 candidates, 1 Basic
   (C21190, 100 mW, ±1%).
   Saved in `data/example_1k_0603_75mW.json`.

Note: a part already in the user's inventory (section 1) should be preferred
over any catalogue choice; cross-check `componentCode` before buying.

## Ordering rule: 0.01 USD minimum per line

JLCPCB bills **at least 0.01 USD per order line**, whatever the part. A line of
4 resistors at 0.002 USD costs 0.01 USD, exactly like 5 of them. So for cheap
parts the spares are free and should always be bought (they go into
"My Inventory" and cover the next project). `bom.fill_minimum_line` applies it:
the quantity is raised to the largest one costing at most 0.01 USD (price tiers
honoured, capped by catalogue stock and by `MAX_TOPUP_QTY`), and `check_bom`
reports it as `spare_qty`. The MOQ still applies first. Lines above 0.01 USD
are never changed.

## Valuation

`tools/cat.js` looks up every inventory code (`presaleType:"stock"`,
`keyword:<code>`, `searchType:2`, exact `componentCode` match) and
`inventory_valued.csv` multiplies `privateStock` by the price tier containing
that quantity (replacement cost, not purchase cost). Parts absent from the
catalogue (Global Sourcing, withdrawn) are not valued.

## Related: the official Open API (not used here)

JLCPCB also has a documented, key-signed API at `https://open.jlcpcb.com`
(`/overseas/openapi/component/getComponentLibraryList` and
`/overseas/openapi/component/getComponentDetailByCode`, up to 1000 codes per
call, HMAC "JOP" authorisation with app id/key/secret). It serves the **public
catalogue only** (stock, price ranges, library type) and has no inventory
endpoint. See [mageoch/JLCPCB-MCP-Server](https://github.com/mageoch/JLCPCB-MCP-Server)
(MIT) for a client built on it. This project only needs the internal endpoints
above because the user's own inventory is not available through the Open API.
Possible future work: use the Open API for bulk price lookups when credentials are configured.
