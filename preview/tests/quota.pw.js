// From the offline preview, via headless playwright-cli run-code.
async page => {
  const click = name=>page.getByRole('button',{name,exact:true}).click({timeout:3000})
  await page.setViewportSize({width:1440,height:900})
  await click('实时监控')
  await click('查看订阅额度')
  const monthly=page.locator('.months tbody tr')
  await monthly.first().waitFor()
  const timeline=page.getByRole('region',{name:'重置预测'})
  await timeline.getByText('低置信度',{exact:true}).waitFor()
  await timeline.getByText('查看依据',{exact:true}).click()
  await timeline.getByText('近期重置记录',{exact:true}).waitFor()
  if(await timeline.locator('a').count() || /@|https?:|原帖|来源账号/i.test(await timeline.innerText()))
    throw Error('提醒不应包含来源身份或外链')
  if(await timeline.locator('li').count()!==3) throw Error('缺少重置示例')
  await timeline.getByText('收起依据',{exact:true}).click()
  if(await monthly.count()!==3) throw Error('月记录数')
  if(await page.locator('.official-month progress').count()) throw Error('未回报月上限时不能显示进度条')
  await page.getByLabel('每月起算日').selectOption('31')
  await page.locator('.month-title').getByText('2026-11-30 至 2026-12-30').waitFor()
  await click('API 等值')
  await page.getByRole('slider',{name:'逐日查看用量'}).press('Home')
  if(!await page.locator('.reading-day').innerText().then(s=>s.startsWith('2026-11-30'))) throw Error('逐日读数')
  for(const width of [1440,1200,1024,768,390]) {
    await page.setViewportSize({width,height:844})
    if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth ||
      document.querySelector('.scroll').scrollWidth>document.querySelector('.scroll').clientWidth+1)) {
      throw Error(width+' 月度用量溢出')
    }
  }
  await click('周额度周期')
  await page.locator('.weeks tbody tr').first().waitFor()
  if(await page.locator('.weeks tbody tr').count()!==3) throw Error('离线周期记录不全')
  const remaining=await page.locator('.weeks td[data-label="重置前剩余"]').allTextContents()
  if(remaining.join('|')!=='—|27.5%|0%')throw Error('离线重置前剩余显示错误')
  if(!await page.locator('.weeks .api-fee').first().innerText().then(s=>s.startsWith('$'))) throw Error('周期费用缺失')
  await click('模型换算')
  const first = page.locator('table.projections tbody tr').first()
  await first.waitFor({timeout:3000})
  if(await page.locator('canvas').count()) throw Error('统计页出现仪表')
  if(await page.locator('table.projections tbody tr').count()!==8) throw Error('模型数量')
  if(!await first.innerText().then(s=>s.includes('gpt-6.3-astra'))) throw Error('Astra 优先显示')
  const headings=await page.locator('table.projections th').allTextContents()
  if(headings[3]!=='剩余 API 等值'||headings[4]!=='样本 API 等值') throw Error('预测与历史费用位置混淆')
  if(!/本机.*远程/.test(await page.locator('.usage-profile').innerText())) throw Error('缺少样本来源')
  const samplePrice=await first.locator('[data-label="样本 API 等值"]').innerText()
  const value=()=>first.locator('.expected').innerText()
  const initial=await value()
  await click('额外积分')
  if(await value()===initial) throw Error('积分和套餐未分开')
  if(await first.locator('[data-label="样本 API 等值"]').innerText()!==samplePrice) throw Error('切换余额改变了样本金额')
  await click('套餐剩余')
  if(await value()!==initial) throw Error('恢复套餐后估值不一致')
  const prices=page.getByRole('combobox',{name:'样本费率'})
  await prices.selectOption('history')
  await page.locator('.rate-batches li').first().waitFor()
  await prices.selectOption('2026-12-21')
  if(await first.locator('[data-label="样本 API 等值"]').innerText()!==samplePrice) throw Error('离线费率丢失')
  await page.getByText('换算方法与费率',{exact:true}).click()
  await page.getByLabel('查看费率版本').selectOption('2026-12-21')
  if(await page.locator('.rate-list b').count()!==8)throw Error('离线旧价格缺失')
  for (const width of [1440,1200,1024,768,390]) {
    await page.setViewportSize({width,height:844})
    const problem=await page.evaluate(()=>{
      if(document.documentElement.scrollWidth>innerWidth) return '页面'
      for(const e of document.querySelectorAll('header,.toolbar,.breakdown,.scroll,.quota-view,td,th')) {
        if(e.offsetWidth>2 && e.scrollWidth>e.clientWidth+1) return e.className||e.tagName
      }
    })
    if(problem) throw Error(width+' 宽度溢出 '+problem)
  }
  await page.getByRole('combobox',{name:'统计时段'}).selectOption('1')
  await first.waitFor()
  await click('统计分析')
  await click('按会话')
  await page.locator('table.summary').waitFor()
  await click('订阅额度')
  await monthly.first().waitFor()
  if(await page.getByLabel('每月起算日').inputValue()!=='31') throw Error('切换页面丢失起算日')
  await click('模型换算')
  await first.waitFor()
  await click('实时监控')
  return '月度分组、周周期、八种模型、积分切换、统计时段和五档宽度通过'
}
