(async () => {
  const post = async (u, b) => (await fetch(u, {method:'POST', credentials:'include', headers:{'content-type':'application/json'}, body: JSON.stringify(b)})).json();
  const L = '/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList/v2';
  const mk = (o) => Object.assign({currentPage:1,pageSize:25,presaleType:'stock',searchType:3,keyword:null,componentLibraryType:null,stockFlag:null,stockSort:null,
    firstSortName:'Resistors',secondSortName:'Chip Resistor - Surface Mount',firstSortId:1,secondSortId:2980,firstSortNameNew:'Resistors',secondSortNameNew:'Chip_Resistor_-_Surface_Mount',
    searchSource:'search',sortASC:'',sortMode:'',componentBrandList:[],componentSpecificationList:['0603'],componentAttributeList:[],paramList:[],startStockNumber:null,
    productTypeIdList:[],componentTypeIdList:[],firstSortNameList:[]}, o);
  const sum = (j) => { const p=(j.data||{}).componentPageInfo||{}; return {code:j.code, msg:j.message, total:p.total, n:(p.list||[]).length, first:(p.list||[]).slice(0,3).map(x=>x.componentCode+' '+x.componentModelEn+' stock='+x.stockCount)}; };
  const r = {};
  r.catSpec = sum(await post(L, mk({})));
  r.paramList = sum(await post(L, mk({paramList:[{paramName:'Resistance',paramValueList:['1kΩ']}]})));
  r.attrList = sum(await post(L, mk({componentAttributeList:[{attributeName:'Resistance',attributeValueList:['1kΩ']}]})));
  r.attrList2 = sum(await post(L, mk({componentAttributeList:[{paramName:'Resistance',paramValueList:['1kΩ']}]})));
  return JSON.stringify(r);
})()
