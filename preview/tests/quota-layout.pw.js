// Run with the simulated desktop entry in headless playwright-cli. No host commands.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  await page.addInitScript(()=>{
    window.chrome??={}
    const bridge=window.chrome.webview=new EventTarget()
    bridge.postMessage=()=>{}
  })
  const now=Date.parse('2026-12-29T08:07:30Z')/1000
  await page.clock.setFixedTime(now*1000)
  const dayStart=Date.parse('2026-12-29T08:00:00Z')/1000
  const forecast={type:'day',dayStart,dayEnd:dayStart+86400,
    estimate:{start:dayStart+15*3600,end:dayStart+17*3600,model:'gpt-6.3-astra'}}
  const meter={plan:'pro',at:now-30,minutes:10080,used:57}
  const events=[{kind:'notice',at:dayStart-4800,dayStart,dayEnd:forecast.dayEnd}]
  const sessions={time:now,rows:[],capturing:true,meter,resets:{state:'ok',checked:now,forecast,events}}
  const totals={count:73816,accounted:73816,priced:73816,inputs:10724593162,cached:10314530267,
    tokens:26559471,writes:0,usd:6821.12,credits:170528}
  const current={...totals,start:'2026-12-20',end:'2027-01-20',first:'2026-12-20',last:'2026-12-29',active:true}
  const past={...totals,start:'2026-11-20',end:'2026-12-20',partial:true,priced:72895,accounted:72895}
  const sample=[{...totals,model:'gpt-6.3-astra',output:totals.tokens}]
  const week={...meter,reset:now+574170,start:now-30630,end:now-30,delta:51,total:totals.count,sample}
  const report={plan:meter.plan,at:meter.at,windows:[week],balance:27642.74}
  const monthly={current,days:[{...totals,day:current.last}],items:[current,past],filtered:2,anchor:20}
  const previous=week.start-2*86400
  const weekly={items:[
    {...totals,start:week.start,end:week.reset,reset:week.reset,usageDays:3},
    {...totals,start:previous,end:week.start,reset:previous+604800,usageDays:2,early:true,
      remainingAtReset:26.6,remainingReportedAt:week.start-120},
    {...totals,start:previous-604800,end:previous,reset:previous,usageDays:7,
      remainingAtReset:0,remainingReportedAt:previous-60},
    {...totals,start:previous-1209600,end:previous-604800,reset:previous-604800,usageDays:4}
  ],filtered:4}
  const groups=['2026-12-21','2026-12-27',null].map((edition,i)=>({...sample[0],edition,floor:0,long:0,
    count:i?1:totals.count-2,inputs:i?10000:totals.inputs-20000,cached:i?0:totals.cached,output:i?10:totals.tokens-20}))
  const projection={total:totals,quota:{period:groups,report,tariff:'2026-12-27'}}
  let requestedTariff
  await page.route('**/sessions/*',route=>route.fulfill({json:sessions}))
  await page.route('**/history?*',route=>{
    const params=new URL(route.request().url()).searchParams
    const view=params.get('view')
    if(view==='quota')requestedTariff=params.get('tariff')
    const data={months:monthly,weeks:weekly,quota:projection}[view]
    return route.fulfill({json:{ready:true,now,synced:now,report,...data}})
  })
  await page.setViewportSize({width:1364,height:889})
  await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'})
  await page.reload()
  const link=button('查看订阅额度')
  await link.getByText('有预告').waitFor()
  await link.press('Enter')
  await page.locator('.current-month').waitFor()
  const problems=[]
  const timeline=page.getByRole('region',{name:'重置预测'})
  await timeline.getByText('低置信度',{exact:true}).waitFor()
  if(!(await link.getAttribute('title')).includes('低置信度'))problems.push('侧栏将推测时段当成预告时刻')
  await timeline.locator('summary').press('Enter')
  if(!/美西 12-29.*本机/.test(await timeline.locator('li').first().textContent()))problems.push('原预告日期缺失')
  await timeline.locator('summary').press('Enter')
  if(!/Pro 套餐.*43%.*预告/.test(await link.getAttribute('aria-description')))problems.push('侧栏未说明余量和预告')
  if(await link.locator('.quota-name').evaluate(el=>el.offsetHeight>30))problems.push('常用窗口中的预告未与套餐对齐')
  if(!(await page.locator('.current-month td').first().innerText()).includes('2027-01-19'))problems.push('跨年周期缺少年份')
  async function check(view,width,height=810){
    await page.setViewportSize({width,height})
    const errors=await page.evaluate(()=>{
      const issues=[]
      for(const el of document.querySelectorAll('header,nav,nav button,.quota-name,.quota-left,.toolbar,.scroll,.quota-meters>div,.month-sums dd,.reset-track,td,th')){
        if(!el.offsetWidth||el.closest('thead')?.offsetWidth<=1)continue
        if(el.scrollWidth>el.clientWidth+1)issues.push('裁切 '+(el.className||el.textContent.slice(0,20)))
      }
      const logo=document.querySelector('h1')
      if(innerWidth>740&&logo.getBoundingClientRect().right!==document.querySelector('nav').getBoundingClientRect().right)
        issues.push('侧栏与顶栏错位')
      const range=document.createRange()
      for(const el of document.querySelectorAll('.quota-name,.quota-left,.meter-value,.quota-meters small.warning,.month-sums dd,td[data-label],.api-fee')){
        if(!el.offsetWidth)continue
        const text=document.createTreeWalker(el,NodeFilter.SHOW_TEXT)
        while(text.nextNode()){
          range.selectNodeContents(text.currentNode)
          if(range.getClientRects().length>1)issues.push('文字换行 '+text.currentNode.textContent)
        }
      }
      const meters=document.querySelectorAll('.quota-meters>div')
      if(meters.length===5&&innerWidth>740&&meters[4].offsetTop!==meters[0].offsetTop)issues.push('积分独占一行')
      return issues
    })
    if(errors.length)problems.push(view+' '+width+' '+errors.join('、'))
  }
  for(const width of [1364,1200,1251,1440,1121,1024,960,768,741,390,320])await check('月度',width)
  const slider=page.getByRole('slider',{name:'逐日查看用量'})
  await slider.press('End')
  if(await slider.getAttribute('aria-valuetext')!=='2027-01-19 · 暂无记录')problems.push('空白日期缺少读数')
  await button('周额度周期').click()
  await page.locator('.current-week').waitFor()
  const remainingCells=page.locator('.weeks td[data-label="重置前剩余"]')
  async function checkReset(){
    if((await remainingCells.allTextContents()).join('|')!=='—|26.6%|0%|—')throw Error('重置前剩余数值错误')
    if(!(await remainingCells.nth(1).getAttribute('title'))?.includes('回报'))throw Error('缺少末次回报时间')
  }
  await checkReset()
  for(const width of [1200,1280,1364,1440,1024,390])await check('周总量',width)
  await button('按使用日平均').click()
  await checkReset()
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({colorScheme})
    for(const width of [1200,1364,1440,1121,768,320])await check('日均 '+colorScheme,width)
  }
  await button('模型换算').click()
  await page.locator('.projections').waitFor()
  if(requestedTariff!==projection.quota.tariff)throw Error('未请求同版费率')
  const prices=page.getByRole('combobox',{name:'样本费率'})
  const bill=page.locator('.usage-profile b').last()
  const original=await bill.innerText()
  const remaining=page.locator('.projections .expected').first()
  const batches=await remaining.innerText()
  if(!original.startsWith('$')||batches==='—')throw Error('缺少当前估算')
  await prices.selectOption('history')
  if(await bill.innerText()!=='—'||await remaining.innerText()!==batches)throw Error('缺价时样本与预测混淆')
  if(await page.locator('.rate-batches li').count()!==3)throw Error('历史费率未分段')
  await page.getByText('缺少历史费率',{exact:true}).waitFor()
  for(const width of [1200,1364,1440,960,390,320])await check('换算',width)
  await prices.selectOption('2026-12-21')
  if(await bill.innerText()!==original)throw Error('指定费率未生效')
  await page.locator('.quota-method summary').press('Enter')
  await page.getByLabel('查看费率版本').selectOption('2026-12-21')
  await page.getByText(/2026-12-21 15:57:45/).waitFor()
  await page.getByRole('combobox',{name:'统计时段'}).selectOption('1')
  await page.locator('.projections').waitFor()
  if(await prices.inputValue()!=='2026-12-21')throw Error('切换时段丢失费率')
  projection.quota.tariff='mismatch'
  await page.getByRole('combobox',{name:'统计时段'}).selectOption('24')
  await page.getByText(/费率版本不一致/).waitFor()
  if(await page.locator('.projections').count()||!await prices.isDisabled())throw Error('版本不一致仍换算')
  projection.quota.tariff='2026-12-27'
  await page.emulateMedia({colorScheme:'light'})
  await page.setViewportSize({width:1200,height:665})
  for(const [plan,name] of [['pro_200','Pro 200 套餐'],['business','Business 套餐'],[null,'套餐未知']]){
    meter.plan=plan
    await page.reload()
    await link.getByText('有预告').waitFor()
    if((await link.locator('.quota-name').textContent())!==name+'有预告')problems.push('名称 '+name)
    await check(name,1200,665)
  }
  meter.plan=report.plan='pro'
  meter.minutes=300
  meter.used=92.46
  report.windows=[{...week,minutes:300,used:meter.used,reset:now+14500},week]
  report.monthly={unit:'usd',remaining:55.28,limit:100,used:44.72,reset:now+1020000}
  delete sessions.resets.forecast
  await page.reload()
  await link.click()
  await page.locator('.current-month').waitFor()
  if(await link.locator('.reset-alert').count()||!await link.getAttribute('data-low'))problems.push('低额度与预告状态混淆')
  for(const width of [1440,1200,961,960,820,768,741,390,320])await check('双窗口',width)
  await page.setViewportSize({width:1364,height:889})
  sessions.resets.forecast={type:'signal',estimate:forecast.estimate}
  sessions.resets.events=[{kind:'signal',at:forecast.estimate.start-23*3600}]
  await page.reload()
  await link.click()
  await timeline.getByText(/AI 已复核执行信号/).waitFor()
  if(await link.locator('.reset-alert').count())problems.push('把执行信号当作再次重置的预告')
  await timeline.locator('summary').press('Enter')
  await timeline.getByText(/不能保证次日/).waitFor()
  for(const width of [1364,1024,390,320])await check('信号复核',width)
  await page.setViewportSize({width:1364,height:889})
  sessions.resets.events=events
  sessions.resets.forecast={type:'day',dayStart,dayEnd:forecast.dayEnd,
    referenceWindow:{start:dayStart+14*3600,end:dayStart+16*3600,days:2}}
  await page.reload()
  await link.click()
  await timeline.getByText('历史参考',{exact:true}).waitFor()
  if(!(await link.getAttribute('title')).includes('历史参考'))problems.push('侧栏遗漏历史参考标记')
  await timeline.locator('summary').press('Enter')
  await timeline.getByText(/AI 未给出可靠时段/).waitFor()
  for(const width of [1364,1024,390,320])await check('历史参考',width)
  await page.setViewportSize({width:1364,height:889})
  sessions.meter=null
  delete forecast.estimate
  sessions.resets.forecast=forecast
  await page.reload()
  await link.getByText('重置预告').waitFor({timeout:3000})
  if(await link.locator('progress').count())problems.push('仅有预告时不应推算余量')
  if(problems.length)throw Error(problems.join('\n'))
  return '套餐预告、长名称和订阅页数字显示通过'
}
