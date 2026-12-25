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
`POST /api/overseas-smt-component-order-platform/v1/overseasSmtComponentOrder/smtComponentShopCart/addSmtComponentGoods`

Until 2026-12-21 the address was `/api/overseas-pcb-order/v1/smtComponentShopCart/addSmtComponentGoods`, with the same body. On
2026-12-25 it answered 403, and the pages of the website call the new one.

```json
{"goodsType":5,"turnBuy":false,
 "smtComponentAddCartGoodsVOS":[{"componentCode":"C1710","lcscComponentId":2062,
                                 "presaleNumber":1,"presaleType":"stock"}]}
```
* `lcscComponentId` = `componentId` of the catalogue row (section 2); `presaleType` = the channel
  the part was found in (`stock`/`buy`/`post`); `presaleNumber` = quantity.
* The array takes several lines; the code sends them 20 at a time.
* Answer: `{"code":200,"data":"<token>"}`.
* One part withdrawn from sale makes the whole request fail (code 500, "is no longer manufactured") and nothing is added. The
  catalogue row says it beforehand: `noBuyReason`, with `componentAlternativesCode`, although `stockCount` may still be large.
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

## 6. Projects (read in the website's code, then tried on 2026-12-25)

Page `https://jlcpcb.com/user-center/projects`. Base path: `/api/overseas-core-platform`.

How sure is it? **Observed** = replayed on a real account. **Code** = read in the JavaScript of the website, never sent by
this project. `tools/live_projects_test.py` is there to prove the "code" lines; update this section after a run.

| Call | Body | Status |
|---|---|---|
| `POST /projectManage/listProjects` | JSON `{pageNum, pageSize: 20, projectStatus, projectName, sortField, descFlag}` | observed |
| `POST /projectFile/projectFilePageList` | JSON `{pageNum, pageSize: 10, projectBizKey, fileName, bizFileType, sortField, descFlag}` | observed |
| `POST /projectManage/projectDetailByBizId` | JSON `{projectBizKey}` | observed only with a wrong id: code 500. Not used |
| `POST /projectManage/createProject` | JSON `{projectName, coverAccessId, projectPeriod, startTime, endTime, description}` | observed |
| `POST /projectManage/modifyProject` | JSON: the same, plus `projectBizKey, ownerId, ownerName, pinFlag` | observed |
| `POST /projectManage/updateProjectStatus` | JSON `{projectStatus, projectBizKey}`, or `{deletedFlag: true, projectBizKey}` which **deletes** | archive, reactivate and delete: observed |
| `POST /fileOperation/getUploadFileUrl` | JSON `{fileType, fileMd5, fileName, fileSuffix, fileSize}` -> `{uploadUrl, fileIndexId}` | observed |
| `PUT <uploadUrl>` | the bytes; headers `Content-MD5`, `Content-Type: application/octet-stream` | observed |
| `POST /fileOperation/updateFileUploadSucceed` | form `fileIndexId` | observed |
| `POST /fileOperation/checkOrReUploadBomCplFile` | form `fileIndexId, fileType, fileName, multiSheetCheckFlag` | observed |
| `POST /projectFile/uploadProjectFile` | form `fileIndexId, projectFileType, projectBizKey`, and `projectFileBizKey` for a BOM or a CPL -> id of the file (text) | observed |
| `GET /projectFile/noticeDFMAnalyze?projectFileBizKey=` | starts the analysis of a Gerber; `getDfmAnalyzeResult` only answers `true` when it is over. The opinion itself is in section 7 | observed |
| `POST /componentParts/listComponentParts` | JSON `{projectBizKey}` -> a plain list, without pages | observed |
| `POST /componentParts/batchAddComponentParts` | JSON `{projectBizKey, componentItems: [{componentCode, stockNumber}]}` | observed |
| `POST /otherParts/listOtherParts` | JSON `{projectBizKey, pageNum, pageSize: 10, keyword}` | observed |
| `POST /otherParts/addOtherParts` | JSON `{otherPartsBizKey, projectBizKey, customerId, partName, partNumber, img, manufacturer, requiredNumber, stockNumber, note, createTime, updateTime}` | observed, with an empty `customerId` |

**Parts.** The tab "Components" is independent of the attached files. Its table "Bill of Materials" is the first list
(LCSC codes), its table "Component Placements" is the second one (parts described by hand, **no position**). The website fills the first
from an attached BOM only when the user selects lines in the result of the analysis. Quantities can be changed and lines removed on
the website (`updateComponentParts`, `deleteComponentParts`, `updateOtherParts`, `deleteOtherParts`: code, not implemented).

**Projects.** `projectStatus` is `IN_PROGRESS` or `ARCHIVED` (`COMPLETED` exists in the code, no page uses it, so such a project
would not be listed). Fields of a row used by the website: `projectBizKey` (id), `projectName` (100 characters at
most), `description` (200), `ownerId`, `ownerName`, `startTime`, `endTime`, `coverAccessId`, `projectPeriod`, `pinFlag`, `permission`
(`ADMIN`, `EDITOR`, `VIEWER`). `modifyProject` replaces the whole form, so every field is sent back. The website ignores the
answer of `createProject`: the id is read in the list. It offers the deletion only in the archived tab, hence "archive, then
delete" here. Its own warning: "permanently remove all project data (files, team access) and cannot be undone".

**Files.** Four tabs (`bizFileType`): `GERBER`, `OTHER_FILE`, `TDP_FILE` (3D printing), `CNC_FILE`. A BOM and a CPL are fields (`bomFile`,
`cplFile`) of their Gerber file. The website sends both or neither.

| `fileType` | Extensions | Size | Tool parameter |
|---|---|---|---|
| `GERBER` | zip, rar | 50 MB | `gerber` |
| `BOM`, `CPL` | xls, xlsx, csv | 50 MB | `bom`, `cpl` |
| `OTHER_FILE` | xls, xlsx, pdf, zip, rar | 50 MB | `documents` (10 at a time) |
| `OTHER_FILE`, then `coverAccessId` of the project | jpg, jpeg, png | 2 MB | `set_project_image` |
| `TDP_FILE`, `CNC_FILE` | 3D models, drawings | 100 MB | not implemented |

File names: 50 characters at most. `fileMd5` and `Content-MD5` are the MD5 in **base64**. The check of a BOM or a CPL answers with
code 4003 (several worksheets, only the first is read), 4004 (not parsed) or 4005 (extension and format differ). The
website then lets the user go on with the first worksheet; this project stops, because parts could be lost in silence.

**Sending the bytes.** The `PUT` leaves from the tab, like the website's, without cookies. The bytes reach the page in 3 MiB
chunks over the DevTools socket, on one connection, and the page checks the total size. `DOM.setFileInputFiles` was rejected: it
needs a file field added to the user's page, and the browser would read the file again later, perhaps changed since the
approval. Measured on 2026-12-25 with a separate headless browser and a **local** server: 50 MiB in 16 s, bytes identical, no
cookie sent, memory freed. The real storage was only tried with small files.

**Real run of 2026-12-25**: project created, described, archived, made active again, picture set, then Gerber (0.8 MB), BOM
and CPL in CSV attached and seen in the list. The storage host is accepted by `client.py` and the writes work
without the `secretkey` header that the website adds.

**Second run, same day**: that project deleted (archived first), then created again with its picture, files and part lists, through the
MCP tools only. What was read afterwards was equal to the first project.

**Still unproven**: a document in the "other files" tab, renaming on the real account, and the answers of a refused BOM or CPL.

**Seen but deliberately NOT implemented**: members and invitations (`invite`, `addMembers`, `grantMembers`...), tasks, link with an
order (`linkOrder`), deletion or renaming of a single file (`deleteProjectFileRecord`, `updateProjectFileRecord`).

## 7. Analysis of a Gerber file (DFM), observed on 2026-12-25

The Gerber viewer of a project has a button that opens JLCDFM, another site of JLCPCB (`https://jlcdfm.com`). The
login passes from one site to the other at the first visit. A page of jlcpcb.com cannot call that site, so the calls
of the second table leave from a tab opened on it.

| Call on jlcpcb.com | Effect |
|---|---|
| `GET /api/overseas-pcb-order/v1/gerberView/copyToDfmByFileAccessId?fileAccessId=` | copies the file, returns the **record** id (text). `fileAccessId` is in the rows of `projectFilePageList`. Each call makes a new copy |
| `GET /api/overseas-core-platform/gerberView/getParseStatus?dfmRecordKeyId=` | 1 = working, 2 = ready, 3 = unreadable |

| Call on jlcdfm.com, base `/api/overseas-dfm-service` | Effect |
|---|---|
| `POST /pcbDfm/parseDfm?dfmRecordKeyId=` | no body; starts the analysis (button "DFM check") |
| `GET /pcbDfm/getParseStatus?dfmRecordKeyId=` | same values. Finished in about 25 s for a 95 x 95 mm board |
| `GET /pcbDfm/getDfmFile?dfmRecordKeyId=` | files of the record: `{fileType, fileAccessId, fileName}` |
| `GET /file/downloadByFileAccessId?fileAccessId=` | content of one of them |

| `fileType` | Content |
|---|---|
| `dfmGenber` (sic) | the archive as received |
| `dfmPcbParseJson` | **the result**: a zip holding `dfm.json`, although it is named `.json` |
| `dfmPcbTop`, `dfmPcbBottom` | pictures (PNG) of both sides |
| `dfmWebjson` | drawing of each layer, for the viewer (not used) |

**`dfm.json`.** `files`: each file with `type` (`SIGNAL`, `SOLDERMASK`, `SOLDERPASTE`, `SILKSCREEN`, `ROUT` = outline, `DRILL`), `side`,
and `boundbox` in **inches**, absent when the file is empty. `check.board_base_info`: size, holes and smallest values, in inches. The
thickness there is an assumption: a Gerber file does not hold it. `actions`: groups of rules (`categories`) and, per layer, the places
found (`meas`) in **mils**. `cat_num` is the index of the rule.

**Colours.** The result holds no level. With `range: [a, b, c]`, a value below `a` is red, below `b` orange, and the rest goes in
the third column. A rule without range is orange, or red when its type contains `ERROR`. Computed this way, the numbers were
equal to those of the page for every rule with remarks on one real board. No rule with decreasing limits had a remark, so that
case is deduced and not proven.

**Trap.** `dfmPcbParseJson` exists as soon as the file is copied, with the layers and the board but **no remark**, because no rule was
run: read then, it looks like a perfect board. After `parseDfm` the status becomes 2 a moment before the new file replaces the old one.
The only proof is `actions[].last_time`, which is 0 until the group of rules was run. The group `jlc_analysis_smt` stays at 0: it needs
the assembly files.

**Counts.** At most 50 places are listed per rule and per layer, the worst first. The page counts these only: it showed 50 where
`truncate[].orig_num` said 763. The report gives both.

**Not done**: the analysis of the assembly (`/smtDfm/...`, needs the BOM and the CPL on that site), and changing the rules.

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

## Ordering rule: each line is billed in whole cents, rounded up

The unit prices have 4 decimals, but the amount of a line has 2 and is rounded **up**, so a line costs at least 0.01 USD.
Checked on 2026-12-25 against about a hundred lines of real orders: the amount charged is `ceil(quantity x price)` to the
cent for all of them, except in the "overseas shop", which adds a fee. For example 22 x 0.0201 = 0.4422 is billed 0.45.
Ordinary rounding would explain little more than half of the amounts. The total of an order is the sum of its rounded lines.

Consequences, applied by `bom.fill_minimum_line`:

* Never go beyond the cent: 0.0101 USD costs 0.02.
* The parts that fit in the cent already paid are free. This holds for each line, not only for those under 0.01 USD: 35 parts at
  0.0015 are billed 0.06, which pays 40. The quantity is raised to the largest one with the same amount, price tiers included,
  within the stock and `MAX_TOPUP_QTY` spares. `check_bom` calls them `spare_qty`.
* The MOQ applies first.

## Quantities for the assembly

`GET /api/overseas-core-platform/projectFile/listSmtGoodsDetail?projectFileBizKey=&patchNum=<boards>` (observed) gives the BOM of a Gerber
file as JLCPCB matched it. For each line of `componentInfoList`: `componentCode`, `topDesignators`, `bottomDesignators`, `selectStatus` (1 = ticked),
and `totalNum`, the quantity JLCPCB needs, **losses of its machines included**: 110 for 95 capacitors 0603, 20 for 5 resistors 0603, but
5 for 5 integrated circuits. `cart_from_project` buys `totalNum`, minus the stock, minus the cart. The history of the orders
(`presaleOrder/selectPresaleOrderList`) was only read to establish the rule above: no tool reads it.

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
