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

## 4. Parts cart (observed 2026-12-21, captured with `tools/cdp_capture.py`)

**Add** (writes to the account; the only write endpoint this project calls, never checkout):
`POST /api/overseas-pcb-order/v1/smtComponentShopCart/addSmtComponentGoods`

```json
{"goodsType":5,"turnBuy":false,
 "smtComponentAddCartGoodsVOS":[{"componentCode":"C1710","lcscComponentId":2062,
                                 "presaleNumber":1,"presaleType":"stock"}]}
```
* `lcscComponentId` = `componentId` of the catalogue row (section 2); `presaleType` = the channel
  the part was found in (`stock`/`buy`/`post`); `presaleNumber` = quantity.
* The array takes several lines; the code sends them 20 at a time.
* Answer: `{"code":200,"data":"<token>"}`.
* **Adding is cumulative**: 1 in the cart + adding 208 gave 209 (the user then edited it by hand).
  Re-running a BOM therefore doubles the quantities: read `view_cart` first.

**List**: `GET /api/overseas-pcb-order/v1/smtComponentShopCart/querySmtCartGoods?pageSize=N&_t=<ms>`
* `pageSize` is capped at **100** and no paging parameter is known: prefer the paged endpoint below.
* `data`: `totalPrice`, `totalSize`, `goodsResultVOList[]` with `componentCode`, `presaleNumber`,
  `goodsPrice` (unit), `goodsMoney` (line), `stockCount`, `presaleType`, `shoppingCartKeyId`...
**Paged list** (what the Parts Cart page uses, implemented by `cart.view_cart`):
`POST /api/overseas-smt-component-order-platform/v1/overseasSmtComponentOrder/smtComponentShopCart/querySmtComponentCartGoods`
with `{"cartType":"","pageSize":20,"currentPage":1,"pageNum":1,"keywords":"","keyword":""}`.
`data.list[]` = cart entries (`shoppingCartKeyId`, `goodsCode`, `cartQuantity`, `cartPrice`, `chosen`,
`goodsResultVOList[]` = the lines, same fields as above); `data.pages` / `total` for paging.

**Saved lists** ("My Saved Lists" tab), same base path as above: `GET .../selectCustomerCollectList`
-> `[{listName, collectedKeyId, creatorName}]`; `POST .../selectCollectList`
`{"pageNum":1,"pageSize":50,"grouped":false,"keyword":"","listNames":["TestList"]}` -> paged items.
Observed only with EMPTY lists (the website never filled the author's lists), so the item fields are
unknown. Implemented read-only (`saved_lists` tool, raw rows).

**BOM import flow of the website** (seen once, not implemented; our direct add is simpler):
`bomMatchRecordController/uploadBomFile` -> `getParseStatus` (polled) -> `getMatchResult`
`{bomUuid, patchNumber, showManualOnlyFlag}` -> `calComponentPrice` -> `addSmtComponentGoods` under the
`overseas-smt-component-order-platform` prefix (same body plus `componentModel`, `recommendNumber`,
`quotationBomRecordDetailAccessId`) and `updateBomMatchDetail`.

**Seen but deliberately NOT implemented**: `checkoutCart` (starts an order: this project never orders),
`deleteSmtComponentCartGoods` and the quantity edit (a first capture was lost before their bodies were
saved; to implement, re-capture them with `tools/cdp_capture.py`).

## 5. Local cache

SQLite file (`JLCPCB_CACHE_DIR`, default `~/.local/share/jlcpcb-account-mcp/cache.sqlite3`, or
`%LOCALAPPDATA%` on Windows) with tables `inventory`, `parts`, `searches`, `meta`; each row has an
UTC `updated_at`. Code: `cache.py` (storage), `cached.py` (policy).

* Every successful live answer is written (searches also feed `parts`).
* On a live failure (browser closed, session expired, API error) the read tools answer from the cache
  with `source: "cache"`, `updated_at` and `live_error`. `use_cache`: `fallback` (default), `only`, `never`.
* `refresh_cache(scope, codes)`: no `codes` = global refresh; with `codes` = line by line (an inventory
  code no longer owned is deleted from the cache). `cache_status` shows counts and dates.
* A search is only answered from the cache when its parameters are exactly those of a past search.

## 6. JLCCNC, machined parts (observed 2026-12-29)

Origin `https://jlccnc.com`, prefix `/api/overseas3dpOrderPlatform/`. Same cookies and same `{code, message, data}` envelope.
The site sends extra headers (`X-XSRF-TOKEN`, `secretkey`); a plain same-origin `fetch` works without them.

| Call | Use |
|---|---|
| GET `cncMaterial/listCncMaterial` | Material categories and grades, each with its `materialAccessId` |
| GET `craftOption/listCraftOptionByMaterialAccessId?materialAccessId=&businessType=8` | Finishes of a grade: a tree (type, colour, gloss), plus tolerance and roughness choices |
| POST multipart `file/uploadDrawFile`, field `files` | Sends a STEP file, returns its id |
| POST `file/analysisFile`, body `[id]` | Starts the measurement of the part |
| POST `file/pollAnalysisFileResult`, body `[id]` | Ask again until `parseStatus` is 2; gives size, volume and warnings |
| POST `cncCart/calculateBatchGoodsInfoForFront` | Price per quantity, split in fees, and lead times. Despite `cncCart` in its name it writes nothing |
| POST `cncCart/calculateShippingCost` | Carriers and costs for a country, a weight and an amount |

* Above 20 pieces, or with threads ("Yes"), there is no automatic price: a person of JLCCNC sets it.
* Lead times are in hours in the answer, and some are relative to the standard one.
* `cncCart/addCart` exists. It is deliberately absent from the allow-list.

## 7. JLCDFM, board check (observed 2026-12-29)

Origin `https://jlcdfm.com`, prefix `/api/overseas-dfm-service/`.

| Call | Use |
|---|---|
| POST multipart `pcbDfm/uploadGerber`, field `gerberFile` | Sends the archive, returns a record id |
| GET `pcbDfm/getParseStatus?dfmRecordKeyId=` | 1 running, 2 ready |
| Page `/viewer?pcbUploadFileId=<record id>` | Shows the board |

* **The server does not compute the check.** The page does, after a click on "DFM check". So `dfm.py` opens the
  page, clicks and reads the result from the state of the React component. This is the most fragile part of the project: if
  it breaks, look first at the name of the button and at the shape of that state.
* The browser slows a hidden tab until the check never ends. The tab is therefore brought to the front.
* The result is in **mil**; `dfm.py` converts to millimetres. The counts were compared with those of the page: equal.

## 8. Price of a board, bare or assembled (observed 2026-12-31)

Origin `https://cart.jlcpcb.com`, prefix `/api/overseas-core-platform/`. The page adds a signed header to its calls. We do not imitate it: `quote.py`
fills the form and reads the answers.

| Answer read | When | Holds |
|---|---|---|
| `shoppingCart/calculationGoodsCostsNew` | after each change of the form | price of the bare board, weight |
| `bomCpl/analyze/result` | after "Process BOM & CPL" | parts that were recognised, stock |
| `easyeda.com/api/components/searchByNumbers`, then `searchByUuids` | when the preview opens | drawings of the parts, with their pads |
| `newShoppingCart/calculation` | page "Quote & Order" | price of the assembly, fee by fee, and total weight |

* `shoppingCart/calculateGoodsFreight` is the only one that is called from here. It answers without the header. `totalWeight` is in **grams**. The country is the
  one chosen on the site, not a parameter. The page itself only asks for the weight of the bare boards, so its estimate is too low for an assembly.
* A carrier can be listed above its own limit of value ("≤$150"): it is removed.
* The answers may hold the customer. Copy named fields only.
* Between the list of the parts and the preview, up to three windows ask a question: parts without stock ("Do not place"), parts that the "Economic" line
  cannot solder ("Switch to Standard PCBA", 25 $ per side in December 2026), and a notice when an RP2350 has not the crystal and the coil advised by its
  maker. A last one, over the preview, names the parts without a drawing.
* `searchByUuids` can be asked in several parts for a long list.
* The form refuses other numbers of boards than those of its list.

### Drawings of the parts and angles

* Unit: ten mils (0.254 mm), Y down, around `head.x`, `head.y`, the point that the machine holds.
* A pad is a text: `PAD~shape~x~y~width~height~layer~net~number~radius of the hole~...`.
* Angles turn counter-clockwise seen from the side where the part is. Below, the part is seen from below: checked on the preview with a SOT-23-5 at 0 and
  90 degrees.
* **The numbers of the catalogue are not always those of the maker.** Seen on the first board: an LED whose lead 1 is the anode while its neighbour has the
  cathode there, and a connector of 100 contacts numbered by rows. This is why `look` exists and why the tool never corrects a part with two leads.
* `customData.jlcPara.polarity` is "0" for a part without direction, but some ceramic capacitors have "1". The name of the package decides for them.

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

## Past orders and their files

Found on 2026-12-31 on `/user-center/orders/`. All calls are read only.

| Call | Body or parameters | Use |
|---|---|---|
| POST `/api/overseas-core-platform/orderCenter/selectPersonBatch` | `fromType: 3, orderBusinessSystemType: "0", currentPage, pageRows: 15` | payments (`batchNum`), each with its `orderInfoVOList[].orderCode` |
| **watched**, `/api/overseas-core-platform/orderCenter/selectPersonOrder` | asked by the page itself | orders of one payment, in `unionOrderInfoVOList[].myOrdersRecord` |
| GET `/file/download` | taken from `myOrdersRecord.orderFileUrl` | Gerber archive of a board |
| GET `/file/smtFileDownload` | taken from `bomFileUrl` and `coordinateFileUrl` | files of an assembly |

- `Y1-1234567A` on the website is the order `Y1` followed by the customer code.
- `selectPersonOrder` refuses a direct call (`code 29003`): the page signs it with a key that it exchanged with the site.
  This project does not imitate the signature. `JlcClient.watch` opens the page, lets it search, and reads what it receives.
- The answers also hold names, addresses, telephone numbers and amounts. `orders.py` never returns them.
- A failed download is a page or a JSON message with the HTTP status 200, not an error.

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
