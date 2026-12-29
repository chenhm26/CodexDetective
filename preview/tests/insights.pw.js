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
  await page.getByRole('region',{name:'今日速度复查'}).waitFor()
  await page.locator('.performance tbody td').first().waitFor()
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
  return '减少动态效果、图标、降速分析、日报和实际文件导出'
}
