// Run with the synthetic live CLI fixture only.
async page => {
  const errors=[]
  page.on('console',line=>{if(line.type()==='error') errors.push(line.text())})
  const click=name=>page.getByRole('button',{name,exact:true}).click()
  await page.emulateMedia({reducedMotion:'reduce'})
  await page.reload()
  await page.getByRole('button',{name:'播放角色动画'}).waitFor()
  if(!await page.locator('h1 img').evaluate(i=>i.naturalWidth>0)) throw Error('图标未加载')
  if(await page.locator('nav').evaluate(n=>parseFloat(getComputedStyle(n,'::after').transitionDuration)>0))
    throw Error('减少动态效果仍有位移')
  await click('统计分析')
  await click('模型表现')
  const review=page.getByRole('region',{name:'今日速度复查'})
  await review.waitFor()
  await page.locator('.performance tbody td').first().waitFor()
  const period=page.getByRole('combobox',{name:'统计时段'})
  const sample={model:'review-example',effort:'high',length:'1–255',previous:18,recent:20,baseline:40}
  const history='**/history?*'
  const empty=route=>{
    const q=new URL(route.request().url()).searchParams
    if(q.get('view')!=='performance') return route.continue()
    const hours=q.get('hours'),end=Date.now()/1000
    const total={count:0,priced:0,tokens:0,timed:0,matched:0,diff:0,missing:0,unknown:0}
    return route.fulfill({json:{total,ready:true,filtered:0,sessions:[],page:1,pages:1,
      start:end-Number(hours)*3600,end,synced:end,analysis:{models:[]},
      alerts:hours==='1'?[sample]:[],compared:hours==='1'?[sample]:hours==='168'?[{...sample,recent:40}]:[]}})
  }
  await page.route(history,empty)
  try {
    for(const [hours,text] of [['1','历史中位数为 40'],['168','未见持续降速'],['360','样本不足']]){
      await period.selectOption(hours)
      await page.getByText('该时段暂无可分析的回报',{exact:true}).waitFor()
      await review.getByText(text).waitFor()
      if(await page.locator('.performance,.exports').count()) throw Error('空时段沿用旧表格或导出入口')
    }
  } finally {
    await page.unroute(history,empty)
  }
  await period.selectOption('24')
  await page.locator('.performance tbody td').first().waitFor()
  if(await review.getByText('review-example').count()) throw Error('切换时段后沿用测试提醒')
  await click('每日报告')
  await page.locator('.daily tbody tr').first().waitFor()
  for(const [type,ext] of [['Excel','xlsx'],['CSV','csv']]){
    const download=page.waitForEvent('download')
    await click('导出脱敏 '+type)
    const file=await download
    if(!file.suggestedFilename().endsWith('.'+ext)||await file.failure()) throw Error('导出失败 '+type)
  }
  for(const width of [320,390,768,1366]){
    await page.setViewportSize({width,height:810})
    if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1||
      document.querySelector('.breakdown').scrollWidth>document.querySelector('.breakdown').clientWidth+1))
      throw Error('统计栏溢出 '+width)
  }
  if(errors.length) throw Error(errors.join())
  return '减少动态效果、图标、空时段今日复查、恢复模型表、日报和实际文件导出'
}
