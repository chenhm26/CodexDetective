// Run against the offline sample in a guarded headless Playwright session.
async page => {
  const button=name=>page.getByRole('button',{name,exact:true})
  const sort=page.getByLabel('项目排序')
  const rows=page.locator('table.projects tbody tr')
  const check=async()=>{
    const overflow=await page.evaluate(()=>{
      const selectors='.history .toolbar,.breakdown,.breakdown .button,.history .scroll,.history footer,.projects td'
      if(document.documentElement.scrollWidth>innerWidth+1) return '页面'
      const values=[...document.querySelectorAll('.projects tbody tr:first-child td[data-label]')].slice(0,4)
      const tops=values.map(td=>{
        const range=document.createRange()
        range.selectNodeContents(td.firstChild)
        return range.getBoundingClientRect().top
      })
      if(innerWidth<610 && Math.max(...tops)-Math.min(...tops)>2) return '指标未对齐'
      const bad=[...document.querySelectorAll(selectors)].find(el=>el.scrollWidth>el.clientWidth+1)
      return bad?.outerHTML.slice(0,100)
    })
    if(overflow) throw Error('横向溢出 '+overflow)
  }
  await button('统计分析').click()
  await button('按项目').click()
  await page.getByText('共 4 个项目',{exact:true}).waitFor()
  if(await rows.count()!==4) throw Error('项目数不符')
  await sort.selectOption('tokens')
  if(!await rows.first().getByText('测试平台',{exact:true}).count()) throw Error('输出排序不符')
  for(const colorScheme of ['light','dark']) {
    await page.emulateMedia({colorScheme,reducedMotion:'reduce'})
    for(const width of [320,390,768,1121,1366]) {
      await page.setViewportSize({width,height:844})
      await check()
    }
  }
  const project=rows.getByRole('button',{name:/桌面工具/})
  await project.press('Enter')
  await page.getByText('共 2 个会话',{exact:true}).waitFor()
  if(await page.locator('.metrics dd').first().innerText()!=='44') throw Error('未切换到项目汇总')
  await check()
  await button('返回项目列表').click()
  await project.waitFor()
  if(!await project.evaluate(el=>el===document.activeElement)||await sort.inputValue()!=='tokens')
    throw Error('未恢复项目行焦点或排序')
  await page.getByLabel('统计时段').selectOption('1')
  await page.getByText('共 3 个项目',{exact:true}).waitFor()
  await page.setViewportSize({width:320,height:750})
  await project.click()
  await check()
  await button('开发 v0.14').click()
  await page.locator('table.history-calls').waitFor()
  if(await page.getByLabel('选择会话').inputValue()!=='sample-0'||await page.getByLabel('统计时段').inputValue()!=='1')
    throw Error('请求明细未保留会话或时段')
  return '按项目、排序、会话汇总、键盘返回、时段切换与请求明细通过'
}
