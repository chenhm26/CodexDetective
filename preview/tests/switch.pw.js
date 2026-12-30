// Switching the watched task must stay inside the mini view and respect the main list.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  await page.route(page.url(),async route=>{
    const response=await route.fetch()
    const html=await response.text()
    const body=html.includes('data-frame="1"')?html:html.replace('data-desktop="1"','data-desktop="1" data-frame="1"')
    await route.fulfill({response,body})
  })
  const rows=Array.from({length:18},(_,i)=>({name:'检查订单同步',project:'工作区 '+(i+1),
    key:String(i+1).padStart(16,'0'),rate:29-i,minute_tokens:60*(29-i),startedAt:1,at:98,finished:false,recent:[]}))
  rows[2].name='其他任务'
  rows[4].device='测试机'
  rows[4].origin='remote-control'
  let failed=false
  await page.addInitScript(()=>{
    const host=new EventTarget()
    host.postMessage=m=>{
      if(m.action==='compact')host.dispatchEvent(new MessageEvent('message',{data:{id:m.id,result:m.enabled}}))
    }
    window.chrome??={}
    window.chrome.webview=host
  })
  await page.route('**/sessions/*',r=>failed?r.fulfill({status:503,json:{}}):r.fulfill({json:{time:100,rows}}))
  const search=page.getByRole('searchbox',{name:'搜索可切换的任务'})
  const read=val=>page.locator('.mini .spoken-speed',{hasText:val}).waitFor()
  try{
    await page.reload()
    await page.locator('.sessions .favorite').nth(1).click()
    await page.getByRole('searchbox').fill('订单')
    await button('打开悬浮窗').click()
    await page.setViewportSize({width:292,height:151})
    await button('换任务').click()
    const list=page.locator('.mini-task')
    if(await list.count()!==17||!(await list.first().innerText()).includes('工作区 2'))throw Error('未遵循主窗筛选和收藏顺序')
    await search.fill('测试机')
    if(await list.count()!==1)throw Error('未匹配远程设备')
    await search.fill('不存在')
    await page.getByText('没有匹配的任务').waitFor()
    await page.keyboard.press('Escape')
    if(!await button('换任务').evaluate(el=>document.activeElement===el))throw Error('键盘返回失焦')
    await button('换任务').click()
    await search.fill('工作区 18')
    await search.press('Tab')
    if(!await list.first().evaluate(el=>el===document.activeElement))throw Error('搜索后按 Tab 未聚焦匹配的任务')
    await page.keyboard.press('Enter')
    await read('12.0')
    await page.getByText('工作区 18',{exact:true}).waitFor()
    await page.getByRole('button',{name:/切换为合计/}).click()
    await page.getByRole('button',{name:/切换到单条/}).click()
    await read('12.0')
    if(await page.locator('.mini').evaluate(el=>el.scrollWidth>innerWidth||el.scrollHeight>innerHeight))throw Error('最小尺寸溢出')
    const reading=await page.locator('.mini-reading').boundingBox()
    const bottom=await page.locator('.mini-bottom').boundingBox()
    if(reading.y+reading.height>bottom.y-2)throw Error('项目名把任务状态挤到了提醒栏')
    await button('换任务').click()
    const third=await list.nth(2).boundingBox()
    if(third.y+third.height>151)throw Error('最小尺寸第三条任务被截断')
    failed=true
    await page.getByText('已断开，等待重连').waitFor()
    if(await list.count()) throw Error('断线时仍在展示旧读数')
    failed=false
    await list.first().waitFor()
    await page.keyboard.press('Escape')
    await button('返回主窗口').click()
    await page.setViewportSize({width:1100,height:730})
    await page.waitForFunction(()=>document.querySelector('.current .now-detail')?.textContent.includes('12.0'))
    const selected=page.locator('.sessions tr[data-selected=true]')
    if(!(await selected.innerText()).includes('工作区 18')||await page.getByRole('searchbox').inputValue()!=='订单')
      throw Error('主窗跟随或筛选发生变化')
    const bounds=await selected.boundingBox(),area=await page.locator('.scroll').boundingBox()
    if(bounds.y<area.y||bounds.y+bounds.height>area.y+area.height+1)throw Error('还原后选中行在视野外')
    return '悬浮窗内选任务、同名项目、主窗筛选、远程搜索、键盘返回、重连和恢复定位'
  }finally{
    await page.unroute('**/sessions/*')
  }
}
