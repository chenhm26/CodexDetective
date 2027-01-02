// A mock bridge receives only fixed notice types. No operating system notifications are sent.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const expect=(condition,reason)=>{if(!condition)throw Error(reason)}
  const banner=page.getByRole('region',{name:'新提醒'})
  const sessions='**/sessions/*'
  await page.addInitScript(()=>{
    window.chrome??={}
    const bridge=window.chrome.webview=new EventTarget()
    window.commands=[]
    window.answer=data=>bridge.dispatchEvent(new MessageEvent('message',{data}))
    bridge.postMessage=m=>{
      window.commands.push(m)
      if(m.action==='compact')window.answer({id:m.id,result:m.enabled})
      if(m.action==='window.outline'&&m.mask)window.answer({miniOutline:m.id})
    }
  })
  let time=600
  const rows=Array.from({length:8},(_,i)=>({key:String(i+1).padStart(16,'0'),name:'任务'+(i+1),
    at:time,startedAt:580,rate:20-i,finished:false,recent:[]}))
  const finish=i=>Object.assign(rows[i],{finished:true,outcome:'complete',endedAt:time})
  const notices=()=>page.evaluate(()=>window.commands.filter(m=>m.action==='notice'))
  const meter={plan:'pro',minutes:300,at:time,used:20,identified:true}
  await page.route(sessions,r=>r.fulfill({json:{time,rows,meter}}))
  await page.setViewportSize({width:1240,height:840})
  await page.reload()
  await button('收藏 任务1').waitFor()
  await button('提醒与偏好').click()
  await button('提醒设置').click()
  const toggle=page.getByLabel('仅收藏任务弹出提醒')
  expect(!await toggle.isChecked(),'不能默认隐藏任务提醒')
  await toggle.press('Space')
  await page.getByText(/还没有收藏任务/).waitFor()
  await page.getByLabel('Windows 通知').check()
  for(const [width,colorScheme] of [[320,'dark'],[390,'light'],[1240,'light']]){
    await page.emulateMedia({colorScheme,reducedMotion:'reduce'})
    await page.setViewportSize({width,height:800})
    await toggle.scrollIntoViewIfNeeded()
    expect(await page.locator('dialog').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'提醒设置溢出 '+width)
    await page.screenshot({path:'PHASE/pinned-'+width+'.png'})
  }
  await page.keyboard.press('Escape')
  for(const i of [1,4,6])await button('收藏 任务'+i).click()
  expect(await page.evaluate(()=>window.commands.filter(m=>m.action==='preferences').at(-1).value.pinnedOnly===true),
    '桌面偏好未保存')
  time++
  finish(0);finish(1)
  await banner.getByRole('button',{name:/任务1/}).waitFor()
  expect(!/任务2|2 个任务/.test(await banner.innerText()),'未收藏任务混入横幅')
  expect(JSON.stringify(await notices())===JSON.stringify([{id:2,action:'notice',kind:'done'}]),'未按收藏范围生成通知')
  await button('收起横幅').click()
  time++
  finish(2)
  await button('3 条提醒').click()
  expect(await page.locator('.alert-item.done').count()===3,'未收藏任务从提醒记录消失')
  expect((await notices()).length===1,'未收藏任务弹出系统通知')
  await page.keyboard.press('Escape')
  for(const [size,width,height,start,total] of [['standard',330,176,3,5],['small',184,216,5,7]]){
    await page.evaluate(miniSize=>window.answer({miniSettings:{miniSize,miniTransparency:0,miniPinned:true}}),size)
    await button('打开悬浮窗').click()
    await page.setViewportSize({width,height})
    const mini=page.locator(size==='small'?'.lens-notice':'.mini-notice-copy')
    await page.locator(size==='small'?'.lens':'.mini-bottom').waitFor()
    time++
    finish(start+1)
    await button('查看 '+(total-1)+' 条提醒').waitFor()
    expect(!await mini.count(),'未收藏任务在悬浮窗弹出')
    time++
    finish(start)
    await mini.getByText('任务完成',{exact:true}).waitFor()
    await button('查看 '+total+' 条提醒').waitFor()
    await button('收起悬浮窗提示').click()
    await page.setViewportSize({width:1240,height:800})
    await button('返回主窗口').click()
    await button(total+' 条提醒').waitFor()
    expect(!await banner.count(),'返回主窗后重放旧横幅')
  }
  time++
  finish(7)
  Object.assign(meter,{used:98,at:time})
  await banner.getByText('额度偏低',{exact:true}).waitFor()
  expect((await notices()).map(m=>m.kind).join(',')==='done,done,done,low','本机或套餐提醒被过滤，或额外弹出任务')
  await button('9 条提醒').waitFor()
  await page.unroute(sessions)
  return '仅收藏任务在主窗、仪表盘、放大镜弹出，未读记录完整，额度照常提醒'
}
