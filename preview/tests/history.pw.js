// playwright-cli run-code --filename=tests/history.pw.js on the local live preview.
// Fixtures are confined to this headless browser. No requests change the monitor or its files.
async page => {
  const click = name => page.getByRole('button',{name,exact:true}).click()
  const chooser = page.getByRole('combobox',{name:'选择会话'})
  const a='aaaaaaaaaaaaaaaa', b='bbbbbbbbbbbbbbbb'
  let ended=false
  const sample=(key,name,finished)=>({
    key,name,finished,rate:key===a?60:10,total:400,batch:50,at:Date.now()/1000,
    requested:'example',reported:'未采集',status:'未采集',source:'',model:'example',
    recent:[{batch:50,at:Date.now()/1000}]
  })
  const rows=()=>[sample(a,'会话 A',ended),sample(b,'会话 B',false)]
  const sessions='**/sessions/*', history='**/history?*'
  await page.route(sessions,r=>r.fulfill({json:{time:Date.now()/1000,rows:rows(),skipped:0,capturing:true}}))
  await page.route(history,r=>{
    const params=new URL(r.request().url()).searchParams
    const key=params.get('key')
    const t={count:4,tokens:400,matched:0,missing:4,diff:0,unknown:0,timed:4,avg:50,peak:50}
    const list=rows().map(s=>({...s,...t}))
    const item=list.find(s=>s.key===key)??list[0]
    const count=['all','missing'].includes(params.get('kind'))?4:0
    const items=Array.from({length:count},(_,i)=>({...item,at:item.at-i,selected:'example',tokens:100}))
    return r.fulfill({json:{items,sessions:list,models:[],total:t,filtered:count,ready:true,
      page:1,pages:1,start:0,end:item.at,synced:item.at,skipped:0}})
  })
  try {
    await page.reload()
    await page.getByRole('region',{name:'选中会话'}).getByText('会话 A').waitFor()
    await click('请求明细')
    await page.locator('table.history-calls').waitFor()
    ended=true
    await page.waitForResponse(r=>r.url().includes('/sessions/'))
    await page.getByText('已结束',{exact:true}).waitFor({timeout:6000})
    if(await chooser.inputValue()!==a) throw new Error('已结束会话没有固定')
    await chooser.selectOption(b)
    await click('未采集 4')
    await page.getByText('4 批均未采集到回包模型，暂时无法核对').waitFor()
    if(await chooser.inputValue()!==b || await page.locator('tbody tr').count()!==4)
      throw new Error('未采集记录缺失')
    await click('异常记录')
    await page.getByText('所选范围内暂无异常记录').waitFor()
    await page.getByRole('button',{name:'全部待查 0'}).waitFor()
    if(await chooser.inputValue()!==b || await page.locator('tbody tr').count() ||
      await page.getByRole('button',{name:/未采集/}).count()) throw new Error('异常页混入未采集记录')
    if(await page.getByText(/暂无模型名称差异|模型名称均相同/).count())
      throw new Error('没有可核对回包时不能推断名称相同')
    return '已结束会话固定、独立选择和全部未采集检查通过'
  } finally {
    await page.unroute(history)
    await page.unroute(sessions)
    await page.reload()
  }
}
