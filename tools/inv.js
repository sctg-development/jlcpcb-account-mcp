(async () => {
  const r = await fetch('/api/overseas-smt-component-order-platform/v1/overseasSmtComponentOrder/myLibrary/selectPresaleComponentStockPage', {
    method: 'POST', credentials: 'include', headers: {'content-type': 'application/json'},
    body: JSON.stringify({pageNum:1,pageSize:100,keyWord:'',inStock:false,partsTypeList:[],pcbaTypeList:[],sortField:'updateTime',sortOrder:'desc'})});
  return r.status + '\n' + await r.text();
})()
