// Run from the offline demo in a headless Playwright CLI session.
async page => {
  const click = name=>page.getByRole('button',{name,exact:true}).click()
  const check=async label=>{
    const problem=await page.evaluate(()=>{
      const root=document.documentElement
      if(root.scrollWidth>innerWidth+1) return '页面超出视口'
      const scroller=document.querySelector('.scroll')
      if(!scroller || scroller.scrollWidth>scroller.clientWidth+1) return '列表需要横向滚动'
      for(const th of document.querySelectorAll('thead th')) {
        if(th.closest('thead').offsetWidth>1 && th.scrollWidth>th.clientWidth+1)
          return '列头裁切 '+th.innerText
      }
      for(const e of document.querySelectorAll('nav button, .toolbar, .breakdown, footer')) {
        if(e.scrollWidth>e.clientWidth+1) return '控件超出宽度 '+e.className
      }
      return ''
    })
    if(problem) throw new Error(label+' '+problem)
  }
  await click('实时监控')
  const chart=page.getByRole('slider',{name:'逐批查看输出速度'})
  await chart.hover()
  if(!await page.locator('.trend .reading').count()) throw new Error('缺少悬停读数')
  await chart.press('Home')
  if(await chart.getAttribute('aria-valuenow')!=='1') throw new Error('首批键盘定位失败')
  await chart.press('End')
  if(await chart.getAttribute('aria-valuenow')!==await chart.getAttribute('aria-valuemax'))
    throw new Error('末批键盘定位失败')
  for(const width of [390,768,1024,1200,1366]) {
    await page.setViewportSize({width,height:width===390?844:768})
    await click('实时监控')
    await check(width+' 实时')
    await click('请求明细')
    await page.getByRole('combobox',{name:'选择会话'}).selectOption({label:'全部会话'})
    await page.locator('table.multiple').waitFor()
    await check(width+' 明细')
    await click('下一页')
    await page.waitForFunction(()=>document.querySelector('.page-index input')?.value==='2')
    await page.locator('.page-index [aria-label="共 7 页"]').waitFor()
    const jump=page.getByLabel('跳转页码')
    await jump.fill('7')
    await jump.press('Enter')
    await page.waitForFunction(()=>document.querySelector('.page-index input')?.value==='7' &&
      document.querySelectorAll('.history-calls tbody tr').length===12)
    await click('回到最新')
    await page.waitForFunction(()=>document.querySelector('.page-index input')?.value==='1')
    await click('统计分析')
    await page.locator('table.summary').waitFor()
    await page.getByRole('group',{name:'列表分页'}).waitFor()
    await check(width+' 统计')
    await click('模型分布')
    await check(width+' 模型分布')
    await page.getByRole('combobox',{name:'统计时段'}).selectOption('custom')
    await check(width+' 日期')
    await page.getByRole('combobox',{name:'统计时段'}).selectOption('24')
    await click('异常记录')
    await page.locator('table.multiple').waitFor()
    await check(width+' 异常')
    await page.getByRole('button',{name:/有差异 1/}).click()
    await page.locator('tbody tr:only-child').waitFor({timeout:3000})
    if(await page.locator('tbody tr').count()!==1) throw new Error('差异筛选计数不符')
  }
  await click('实时监控')
  return '五个窗口宽度、趋势交互、日期选择、分页和异常分类通过'
}
