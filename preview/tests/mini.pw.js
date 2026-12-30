async page=>{
  await page.addInitScript(()=>{
    const host=new EventTarget()
    host.postMessage=message=>host.dispatchEvent(new MessageEvent('message',{data:{id:message.id,result:message.enabled}}))
    window.chrome??={}
    window.chrome.webview=host
  })
  const snapshot={
    time:500,meter:{plan:'pro',used:91,minutes:300,at:498},
    rows:[{name:'测试',key:'a',minute_tokens:3300,rate:55,startedAt:380,reported:'未采集',requested:'demo',recent:[]}],
    capturing:false,skipped:0,alerts:Array.from({length:12},(_,i)=>({model:'demo',length:1000+i}))}
  await page.route('**/sessions/*',r=>r.fulfill({json:snapshot}))
  await page.reload()
  await page.locator('.alert-link').waitFor()
  await page.getByRole('button',{name:'打开悬浮窗'}).click()
  await page.setViewportSize({width:330,height:176})
  await page.locator('.mini .mascot').waitFor()
  const dial=page.getByRole('meter',{name:'近 60 秒输出速度'})
  if(await dial.getAttribute('aria-valuenow')!=='55'||await dial.getAttribute('aria-valuemax')!=='400')
    throw Error('悬浮窗速度环未使用当前读数和主窗量程')
  await page.getByText('5 小时余 9%').waitFor()
  if(await page.locator('.mini').evaluate(n=>n.scrollWidth>innerWidth||n.scrollHeight>innerHeight))
    throw Error('悬浮窗口内容溢出')
  await page.setViewportSize({width:292,height:151})
  await page.getByRole('button',{name:/切换到单条/}).click()
  const status=page.locator('.mini-scope')
  await status.getByText('已等 2 分钟 · 暂无输出').waitFor()
  if(await status.evaluate(el=>[el,...el.querySelectorAll('span')].some(n=>n.scrollWidth>n.clientWidth+1)))
    throw Error('长时间等待文案和计速时段重叠或裁切')
  await page.getByRole('button',{name:/切换为合计/}).click()
  await page.setViewportSize({width:224,height:104})
  const update=state=>page.evaluate(state=>window.chrome.webview.dispatchEvent(new MessageEvent('message',{
    data:{update:{state,version:'0.3.0'}}
  })),state)
  await update('preparing')
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))))
  if(await page.locator('.mini-update').count())throw Error('新版准备好前不应显示悬浮窗更新入口')
  await update('ready')
  await page.locator('.mini-update').waitFor()
  await page.locator('.mini-count',{hasText:'13'}).waitFor()
  async function checkFacts(state,quota){
    const facts=page.locator('.mini-facts')
    await facts.getByText(state,{exact:true}).waitFor()
    await facts.locator('.mini-quota',{hasText:quota}).waitFor()
    if(await facts.evaluate(el=>[el,...el.children].some(n=>n.scrollWidth>n.clientWidth)))
      throw Error('最小窗口中状态或额度被截断 '+state+' '+quota)
  }
  await checkFacts('1 个可测','9%')
  if(!(await page.locator('.mini-quota').getAttribute('title')).includes('5 小时余 9%'))
    throw Error('缩短额度文字后无法查看统计周期')
  const original=snapshot.rows
  snapshot.meter={...snapshot.meter,expired:true,used:1.3}
  snapshot.rows=[]
  await checkFacts('暂无会话','98.7%')
  if(!(await page.locator('.mini-quota').innerText()).includes('上次'))
    throw Error('旧额度缺少上次回报标记')
  snapshot.meter=null
  await page.locator('.mini-quota').waitFor({state:'hidden'})
  await page.getByText('暂无会话',{exact:true}).waitFor()
  snapshot.rows=original
  await page.getByText('1 个可测',{exact:true}).waitFor()
  await page.setViewportSize({width:292,height:151})
  await page.locator('.mini').hover()
  await page.getByRole('button',{name:'返回主窗口'}).click()
  await page.locator('.sessions .speed').first().waitFor()
  return '悬浮窗量程、低额度、极窄底栏、旧回报、空列表和还原'
}
