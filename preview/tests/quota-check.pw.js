// Run in a guarded, isolated desktop preview. No native requests leave the test page.
async page=>{
  await page.addInitScript(()=>{
    window.chrome??={}
    const native=window.chrome.webview=new EventTarget()
    window.refreshes=[]
    native.postMessage=message=>{
      if(message.action!=='quota.refresh')return
      window.refreshes.push(message)
      queueMicrotask(()=>native.dispatchEvent(new MessageEvent('message',{data:{id:message.id,result:{state:'checking'}}})))
    }
  })
  const now=Math.floor(Date.now()/1000)
  const start=now-4
  const check={state:'waiting',checked:null,automatic:false}
  const meter={plan:'pro',at:now-10,minutes:10080,used:94}
  const week={...meter,reset:now+350000}
  const feed={state:'ok',checked:now,events:[{kind:'notice',at:now-3600}],
    forecast:{type:'day',dayStart:now-600,dayEnd:now+85800}}
  const totals={count:24,inputs:102400,accounted:24,cached:70000,priced:24,tokens:1200,writes:0,usd:1,credits:10}
  const current={...totals,start:'2026-12-01',end:'2027-01-01',first:'2026-12-28',last:'2026-12-30',active:true}
  const weekly={...totals,start:week.reset-604800,end:week.reset,reset:week.reset}
  let report={windows:null}
  await page.route('**/sessions/*',route=>route.fulfill({json:{rows:[],time:now,meter,meters:[meter],quotaCheck:check,resets:feed}}))
  await page.route('**/history?*',route=>{
    const view=new URL(route.request().url()).searchParams.get('view')
    const data=view==='months'?{current,days:[],items:[current]}:view==='weeks'?{items:[weekly]}:
      {total:totals,quota:{report,period:[]}}
    return route.fulfill({json:{ready:true,synced:now,now,report,filtered:1,...data}})
  })
  const button=name=>page.getByRole('button',{name,exact:true})
  const count=()=>page.evaluate(()=>window.refreshes.length)
  const checkState=async (text,disabled)=>{
    const status=page.locator('.quota-refresh [role=status]')
    await status.filter({hasText:text}).waitFor({timeout:5000})
    if(await button('刷新额度').isDisabled()!==disabled)throw Error('刷新按钮状态异常')
  }
  await page.setViewportSize({width:1364,height:872})
  await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'})
  await page.reload()
  await page.locator('.reset-alert').waitFor()
  await button('订阅额度').click()
  const waiting=()=>page.locator('.quota-view .notice').filter({hasText:'尚未收到套餐回报'}).waitFor({timeout:5000})
  await waiting()
  await page.locator('.current-month .token-total').waitFor()
  await button('周额度周期').click()
  await page.locator('.weekly-usage').waitFor()
  await waiting()
  await button('模型换算').click()
  await page.locator('.usage-profile').waitFor()
  await waiting()
  if(await count()!==0)throw Error('空目录不应自动启动命令行')
  await button('刷新额度').click()
  await page.waitForFunction(()=>window.refreshes.length===1)
  await button('返回实时会话').click()
  await page.locator('.instrument').waitFor()
  report={plan:'pro',windows:[week],balance:100,at:meter.at}
  Object.assign(check,{state:'ok',checked:now-120,automatic:true})
  await page.reload()
  await page.locator('.reset-alert').waitFor()
  if(await count()!==0)throw Error('主页不应通过界面反复查询')
  await button('查看订阅额度').press('Enter')
  await page.waitForFunction(()=>window.refreshes.length===1)
  check.state='checking'
  await checkState(/正在核对额度/,true)
  if(await count()!==1)throw Error('打开订阅页多次触发')
  Object.assign(meter,{at:now,used:0})
  Object.assign(week,{used:0,reset:start+604800})
  Object.assign(report,{at:now})
  Object.assign(feed,{forecast:null,restoredAt:start})
  Object.assign(check,{state:'ok',checked:now})
  await checkState(/上次核对/,false)
  await page.getByText('本周额度已重置',{exact:true}).waitFor()
  await page.locator('.quota-meters').getByText('100%',{exact:true}).waitFor()
  if(await page.locator('.reset-alert').count())throw Error('未撤下本次预告')
  if(!await page.locator('.quota-link').getByText('100%',{exact:true}).isVisible())throw Error('侧栏仍是旧值')
  await button('周额度周期').click()
  await page.locator('.current-week').waitFor()
  await button('模型换算').click()
  await page.getByRole('region',{name:'订阅额度与模型换算'}).waitFor()
  await button('月度用量').click()
  await page.locator('.current-month').waitFor()
  if(await count()!==1)throw Error('内部切页触发重复核对')
  await button('刷新额度').press('Enter')
  await page.waitForFunction(()=>window.refreshes.length===2)
  check.state='failed'
  await checkState(/核对失败.*上次核对/,false)
  if(!await page.locator('.quota-meters').getByText('100%',{exact:true}).isVisible())throw Error('失败时丢失上次额度')
  for(const [width,mode] of [[1364,'dark'],[960,'light'],[390,'dark'],[320,'light']]){
    await page.setViewportSize({width,height:820})
    await page.emulateMedia({colorScheme:mode,reducedMotion:'reduce'})
    const overflow=await page.evaluate(()=>[...document.querySelectorAll('.quota-refresh,.quota-refresh .button,.scroll,.reset-track')].some(el=>el.scrollWidth>el.clientWidth+1))
    if(overflow)throw Error('核对栏溢出 '+width)
  }
  check.state='ok'
  await checkState(/上次核对 \d\d-/,false)
  await page.locator('.quota-refresh').getByText(/核对失败/).waitFor({state:'hidden'})
  if(await page.evaluate(()=>window.refreshes.some(m=>Object.keys(m).sort().join()!=='action,id')))throw Error('核对传递了多余参数')
  return '打开查询、键盘刷新、重复保护、失败保留、重置确认、四种尺寸通过'
}
