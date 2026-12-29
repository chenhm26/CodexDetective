async page=>{
  await page.addInitScript(()=>{
    const host=new EventTarget()
    host.postMessage=message=>host.dispatchEvent(new MessageEvent('message',{data:{id:message.id,result:message.enabled}}))
    window.chrome??={}
    window.chrome.webview=host
  })
  await page.route('**/sessions/*',r=>r.fulfill({json:{
    time:500,meter:{plan:'pro',used:91,minutes:300,at:498},
    rows:[{name:'测试',key:'a',minute_tokens:3300,rate:55,startedAt:380,reported:'未采集',requested:'demo',recent:[]}],
    capturing:false,skipped:0,alerts:[]}}))
  await page.reload()
  await page.locator('.alert-link').waitFor()
  await page.getByRole('button',{name:'打开悬浮小窗'}).click()
  await page.setViewportSize({width:330,height:176})
  await page.locator('.mini .mascot').waitFor()
  const dial=page.getByRole('meter',{name:'近 60 秒输出速度'})
  if(await dial.getAttribute('aria-valuenow')!=='55'||await dial.getAttribute('aria-valuemax')!=='400')
    throw Error('小窗速度环未使用当前读数和主窗量程')
  await page.getByText('5 小时余 9%').waitFor()
  if(await page.locator('.mini').evaluate(n=>n.scrollWidth>innerWidth||n.scrollHeight>innerHeight))
    throw Error('悬浮窗口内容溢出')
  await page.setViewportSize({width:292,height:151})
  await page.getByRole('button',{name:/切换到单条/}).click()
  const status=page.locator('.mini-scope')
  await status.getByText('已等 2 分钟 · 暂无输出').waitFor()
  if(await status.evaluate(el=>[el,...el.querySelectorAll('span')].some(n=>n.scrollWidth>n.clientWidth+1)))
    throw Error('长时间等待文案和计速时段重叠或裁切')
  await page.getByRole('button',{name:'返回实时监控'}).click()
  await page.locator('.sessions .speed').first().waitFor()
  return '低额度提示、小窗置顶指令和恢复'
}
