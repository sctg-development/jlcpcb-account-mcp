(async () => {
  const post = async (u, b) => (await fetch(u, {method:'POST', credentials:'include', headers:{'content-type':'application/json'}, body: JSON.stringify(b)})).json();
  const L = '/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList/v2';
  const mk = (page, size) => ({currentPage:page,pageSize:size,presaleType:'stock',searchType:2,keyword:'1k 0603',componentLibraryType:null,stockFlag:null,stockSort:null,
    firstSortName:null,secondSortName:null,
    searchSource:'search',sortASC:'',sortMode:'',componentBrandList:[],componentSpecificationList:['0603'],componentAttributeList:[],paramList:[],startStockNumber:null,
    productTypeIdList:[],componentTypeIdList:[],firstSortNameList:[]});
  const attr = (it, n) => ((it.attributes||[]).find(a => a.attribute_name_en === n)||{}).attribute_value_name;
  const watts = (s) => { const m = /^([\d.]+)\s*(mW|W)$/.exec(s||''); return m ? parseFloat(m[1]) * (m[2]==='mW' ? 0.001 : 1) : null; };
  let all = [], total = null, pages = 0;
  for (let p = 1; p <= 40; p++) {
    const j = await post(L, mk(p, 100));
    const pi = (j.data||{}).componentPageInfo || {};
    if (total === null) total = pi.total;
    const list = pi.list || [];
    if (!list.length) break;
    all.push(...list); pages = p;
    if (all.length >= total) break;
    await new Promise(r => setTimeout(r, 800));
  }
  const tier = (it, q) => { const t = (it.componentPrices||[]).find(x => q >= x.startNumber && (x.endNumber < 0 || q <= x.endNumber)); return t ? t.productPrice : null; };
  const hits = all.filter(it => /^1k(\u03a9|\u2126)$/.test(attr(it,'Resistance')||'') && it.componentTypeEn === 'Chip Resistor - Surface Mount' && it.componentSpecificationEn === '0603' && (watts(attr(it,'Power(Watts)')) ?? 0) >= 0.075 - 1e-9 && it.stockCount > 0)
    .map(it => ({code:it.componentCode, model:it.componentModelEn, brand:it.componentBrandEn, power:attr(it,'Power(Watts)'), tol:attr(it,'Tolerance'), type:attr(it,'Type'),
      lib:it.componentLibraryType, preferred:it.preferredComponentFlag, stock:it.stockCount, canPresale:it.canPresaleNumber, moq:it.minPurchaseNum, lot:it.leastPatchNumber, reel:it.encapsulationNumber,
      p1:tier(it,1), p100:tier(it,100), p1000:tier(it,1000)}));
  return JSON.stringify({apiTotal:total, fetched:all.length, pages, matches:hits.length, hits});
})()
