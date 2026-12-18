(async () => {
  const codes = ['C105637']; // example: replace with the LCSC codes to price (e.g. from your inventory)
  const out = [];
  for (const code of codes) {
    const r = await fetch('/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList/v2', {
      method: 'POST', credentials: 'include', headers: {'content-type': 'application/json'},
      body: JSON.stringify({currentPage:1,pageSize:25,presaleType:'stock',searchType:2,keyword:code,componentLibraryType:null,stockFlag:null,stockSort:null,firstSortName:null,secondSortName:null,componentBrandList:[],searchSource:'search',componentSpecificationList:[],componentAttributeList:[],paramList:[],startStockNumber:null,sortMode:'',sortASC:''})});
    const j = await r.json();
    const c = ((j.data||{}).componentPageInfo||{}).list;
    const hit = (c||[]).find(x => x.componentCode === code);
    out.push(hit ? {code, found:true, stock:hit.stockCount, canPresale:hit.canPresaleNumber, moq:hit.minPurchaseNum, lot:hit.leastPatchNumber, reel:hit.encapsulationNumber, lib:hit.componentLibraryType, prices:hit.componentPrices} : {code, found:false, n:(c||[]).length});
    await new Promise(r => setTimeout(r, 800));
  }
  return JSON.stringify(out);
})()

