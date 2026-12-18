(async () => {
  const post = async (u, b) => (await fetch(u, {method:'POST', credentials:'include', headers:{'content-type':'application/json'}, body: JSON.stringify(b)})).json();
  const L = '/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList/v2';
  const mk = (o) => Object.assign({currentPage:1,pageSize:25,presaleType:'stock',searchType:2,keyword:null,componentLibraryType:null,stockFlag:null,stockSort:null,
    firstSortName:null,secondSortName:null,searchSource:'search',sortASC:'',sortMode:'',componentBrandList:[],componentSpecificationList:['0603'],componentAttributeList:[],paramList:[],startStockNumber:null,
    productTypeIdList:[],componentTypeIdList:[],firstSortNameList:[]}, o);
  const cat = {firstSortName:'Resistors',secondSortName:'Chip Resistor - Surface Mount',firstSortId:1,secondSortId:2980,firstSortNameNew:'Resistors',secondSortNameNew:'Chip_Resistor_-_Surface_Mount'};
  const sum = (j) => { const p=(j.data||{}).componentPageInfo||{}; const l=p.list||[]; return {code:j.code,total:p.total,n:l.length,ex:l.slice(0,2).map(x=>x.componentCode+' '+x.describe)}; };
  const r = {};
  r.a_cat3_kw = sum(await post(L, mk(Object.assign({searchType:3,keyword:'1kΩ'},cat))));
  r.b_kw2_1k0603 = sum(await post(L, mk({keyword:'1k 0603'})));
  r.c_kw2_1kohm = sum(await post(L, mk({keyword:'1kΩ'})));
  r.d_kw2_cat = sum(await post(L, mk(Object.assign({keyword:'1kΩ'},cat))));
  r.e_kw2_resistor = sum(await post(L, mk({keyword:'resistor 1kΩ 0603'})));
  return JSON.stringify(r);
})()
