// Synthetic desktop bridge. No credentials or real network leaderboard.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  await page.addInitScript(()=>{
    window.chrome??={}
    const host=window.chrome.webview=new EventTarget()
    window.peakOps=[]
    window.mode='empty'
    let joined=false
    host.postMessage=m=>{
      const reply=data=>host.dispatchEvent(new MessageEvent('message',{data:{id:m.id,...data}}))
      if(m.action==='compact')return reply({result:m.enabled})
      if(m.action!=='peaks.control')return
      if(Object.keys(m).sort().join()!=='action,id,op')throw Error('不应传递成绩或标识')
      if(m.op!=='status')window.peakOps.push(m.op)
      if(m.op==='joinAll'){joined=true;window.mode='ready'}
      if(m.op==='leave')joined=false
      function board(speed,single=false){
        const top=Array.from({length:20},(_,i)=>({number:50+i,score:speed?(single?1157:2157)-i*20:18-i%10,rank:i+1}))
        if(!speed)top.splice(10)
        return {top:window.mode==='empty'?[]:top,mine:joined&&(!single||window.mode!=='legacy')?(speed?top[4]:{number:54,score:7,rank:23}):null}
      }
      reply({leaderboard:{joined,state:window.mode==='offline'?'offline':'ready',checked:1800000000,
        sharingSingle:joined&&window.mode!=='legacy',board:{speed:board(true),single:board(true,true),sessions:board(false)}}})
    }
  })
  const luna={name:'gpt-6-luna',source:'reported'},astra={name:'gpt-6.3-astra',source:'requested'}
  const peaks={speed:2077,atSpeed:6,speedAt:1800000000,sessions:7,sessionsAt:1800000400,
    single:1077,singleKey:'0',singleAt:1800000120,singleModel:luna,
    byModel:[{speed:1077,at:1800000120,model:luna},{speed:627,at:1800000121,model:astra}]}
  const models=[luna,astra,undefined,{name:'gpt-6-luna / gpt-6.3-astra',source:'mixed'},
    {name:'',source:'unknown'},{name:'gpt-6.3-astra',source:'selected'}]
  const names=['分析请求日志','整理历史统计','更新发布说明','检查版本兼容性','批量生成测试数据','优化加载速度']
  const rows=names.map((name,i)=>{
    const minute_tokens=[4260,2076,1956,1782,1422,966][i]
    const rate=minute_tokens/60
    const at=1800000397-i
    const recent=Array.from({length:12},(_,n)=>({at:at-(11-n)*7,batch:rate+(n*13%31)-12,tokens:160+n}))
    return {key:String(i),name,rate,minute_tokens,recent,at,batch:recent.at(-1).batch,total:minute_tokens*3,
      requested:'gpt-6.3-astra',reported:'gpt-6.3-astra',model:'gpt-6.3-astra',status:'同名',
      peak:{speed:i===0?1077:637-i*10,at:1800000120+i,model:models[i]},finished:false,startedAt:1800000000}
  })
  const meter={plan:'pro',used:25,minutes:10080,at:1800000400}
  await page.route(page.url(),async route=>{
    const response=await route.fetch()
    const body=(await response.text()).replace('data-desktop="1"','data-desktop="1" data-frame="1"')
    await route.fulfill({response,body})
  })
  await page.route('**/sessions/*',r=>r.fulfill({json:{peaks,rows,meter,time:1800000400,alerts:[],capturing:false,skipped:0}}))
  await page.reload()
  const open=button('查看会话排行榜')
  await open.waitFor()
  if(await page.evaluate(()=>window.peakOps.length))throw Error('未打开就请求排行')
  if(!(await open.textContent()).includes('207.7')) throw Error('没有显示本机最高速度')
  if(!(await open.textContent()).includes('单会话最高 107.7')) throw Error('没有显示单会话最高速度')
  if(!(await open.textContent()).includes('gpt-6-luna'))throw Error('榜单按钮缺少纪录模型')
  await page.locator('.now-detail').getByText('最高 107.7 tok/s',{exact:true}).waitFor()
  await page.locator('.now-detail').getByText(/gpt-6-luna/).first().waitFor()
  const expected=['gpt-6-luna（回包）','gpt-6.3-astra（请求）','未记录模型','多模型 · gpt-6-luna / gpt-6.3-astra','模型未知','gpt-6.3-astra（选用）']
  for(const task of rows){
    const row=page.locator('.sessions tr').filter({hasText:task.name})
    await row.getByText('最高 '+(task.peak.speed/10).toFixed(1),{exact:true}).waitFor()
    if(!(await row.locator('.session-peak').getAttribute('title')).includes(expected[task.key]))throw Error('纪录模型与来源错误 '+task.key)
    if(!(await row.locator('.speed').innerText()).includes(task.rate.toFixed(1)))throw Error('历史速度覆盖了当前读数')
  }
  for(const dense of [false,true]){
    if(dense)await button('紧凑监控').click()
    for(const width of [1366,1024,768,390,320]){
      await page.setViewportSize({width,height:850})
      if(await page.locator('.sessions .session-peak, .scope-line .peak-button').evaluateAll(nodes=>
        nodes.some(el=>el.scrollWidth>el.clientWidth+1||el.scrollHeight>el.clientHeight+2)))throw Error('主窗最高值被裁切 '+width+' '+dense)
      if(width===320||width===1366)await page.screenshot({path:'single-list-'+width+(dense?'-dense':'')+'.png'})
      if(width===390&&!dense){
        await page.locator('.sessions .session-name').first().click()
        const detail=page.getByRole('dialog',{name:'会话状态'})
        await detail.getByText('gpt-6-luna（回包）',{exact:true}).waitFor()
        await detail.getByText('gpt-6.3-astra',{exact:true}).first().waitFor()
        await page.keyboard.press('Escape')
      }
    }
    await page.setViewportSize({width:1366,height:850})
  }
  await button('紧凑监控').click()
  await open.press('Enter')
  const dialog=page.getByRole('dialog',{name:'会话排行榜'})
  await dialog.getByText('还没有人上榜').waitFor()
  await button('匿名参榜').click()
  await dialog.getByText('第 5 名',{exact:true}).waitFor()
  await dialog.getByText('207.7 tok/s',{exact:true}).first().waitFor()
  await dialog.getByRole('button',{name:'单会话',exact:true}).click()
  await dialog.getByText('107.7 tok/s',{exact:true}).first().waitFor()
  await dialog.locator('.peak-model').filter({hasText:'gpt-6-luna（回包）'}).waitFor()
  const bests=dialog.getByRole('table',{name:'本机各模型的单会话纪录'})
  await bests.getByRole('row').filter({hasText:'gpt-6-luna'}).filter({hasText:'107.7'}).waitFor()
  await bests.getByRole('row').filter({hasText:'gpt-6.3-astra'}).filter({hasText:'62.7'}).waitFor()
  await dialog.getByText(/分析请求日志/).first().waitFor()
  await dialog.getByText('第 5 名',{exact:true}).waitFor()
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({colorScheme,reducedMotion:'reduce'})
    for(const width of [1366,390,320]){
      await page.setViewportSize({width,height:width>400?850:710})
      if(await dialog.evaluate(el=>[el,...el.querySelectorAll('tr,th,td,button')].some(n=>n.scrollWidth>n.clientWidth+1)))
        throw Error('榜单溢出 '+width)
      if(width!==320)await dialog.screenshot({path:'peaks-'+colorScheme+width+'.png'})
    }
  }
  await page.evaluate(()=>{window.mode='legacy'})
  await button('刷新排行榜').click()
  await button('加入单会话榜').click()
  await dialog.getByText('第 5 名',{exact:true}).waitFor()
  await button('可测会话数').click()
  if(await bests.count())throw Error('模型纪录只适用于单会话')
  await dialog.getByText('第 23 名',{exact:true}).waitFor()
  await button('退出排行榜').click()
  await button('取消').click()
  await button('退出排行榜').click()
  await button('确认撤下').click()
  await button('匿名参榜').waitFor()
  await page.evaluate(()=>{window.mode='offline'})
  await button('刷新排行榜').click()
  await dialog.getByText(/暂时无法刷新/).waitFor()
  if(await button('匿名参榜').isEnabled())throw Error('服务不可用时不能启用参榜')
  await page.keyboard.press('Escape')
  if(!await open.evaluate(el=>el===document.activeElement))throw Error('关闭后未恢复焦点')
  await page.setViewportSize({width:1366,height:850})
  await page.screenshot({path:'peaks-main.png'})
  await button('打开悬浮窗').click()
  await page.locator('.mini-reading').waitFor()
  for(const [width,height] of [[292,151],[352,181],[440,225],[240,108],[224,104]]){
    await page.setViewportSize({width,height})
    if(width<288){
      await page.locator('.mini-bottom .mini-scope').waitFor()
      if(await open.isVisible())throw Error('迷你模式不应常驻排行')
    }else await open.click({trial:true})
    if(await page.locator('.mini').evaluate(el=>[el,...el.querySelectorAll('.mini-scope,.mini-scope span,.mini-scope button')].some(n=>
        n.scrollWidth>n.clientWidth+1||n.scrollHeight>n.clientHeight+2)))throw Error('悬浮窗裁切 '+width)
    await page.screenshot({path:'peaks-mini'+width+'.png'})
  }
  await button('换任务').click()
  await open.click()
  await page.setViewportSize({width:1366,height:850})
  await dialog.waitFor()
  const ops=await page.evaluate(()=>window.peakOps.join(','))
  if(ops!=='refresh,joinAll,refresh,joinAll,leave,refresh,refresh')throw Error(ops)
  await page.keyboard.press('Escape')
  await button('打开悬浮窗').click()
  await page.setViewportSize({width:352,height:181})
  await button('换任务').click()
  const task=page.locator('.mini-task').filter({hasText:names[1]})
  await task.getByText('最高 62.7',{exact:true}).waitFor()
  if(!(await task.getAttribute('title')).includes('gpt-6.3-astra（请求）'))throw Error('悬浮窗未标明纪录模型')
  await task.click()
  await open.getByText('62.7',{exact:true}).waitFor()
  for(const [width,height] of [[292,151],[352,181],[440,225]]){
    await page.setViewportSize({width,height})
    if(await open.evaluate(el=>el.scrollWidth>el.clientWidth+1||el.getBoundingClientRect().right>innerWidth))throw Error('悬浮窗单会话纪录裁切')
    await page.screenshot({path:'single-mini'+width+'.png'})
  }
  await open.click()
  await page.setViewportSize({width:1366,height:850})
  await dialog.getByText('107.7 tok/s',{exact:true}).first().waitFor()
  await dialog.getByText(/62\.7 tok\/s/).first().waitFor()
  await dialog.locator('.peak-following').filter({hasText:'gpt-6.3-astra（请求）'}).waitFor()
  await page.setViewportSize({width:320,height:710})
  const model=dialog.locator('.peak-model')
  delete peaks.singleModel
  await model.filter({hasText:'未记录模型'}).waitFor()
  peaks.singleKey='archived'
  peaks.singleModel=models[3]
  await model.filter({hasText:'多模型 · gpt-6-luna / gpt-6.3-astra'}).waitFor()
  const longName='local-model-'+('x'.repeat(175))
  peaks.singleModel={name:longName,source:'selected'}
  peaks.byModel.unshift({speed:1077,at:1800000120,model:peaks.singleModel})
  await model.filter({hasText:longName}).waitFor()
  if(await dialog.evaluate(el=>[el,...el.querySelectorAll('.peak-model,.model-bests td')].some(n=>n.scrollWidth>n.clientWidth+1)))
    throw Error('长模型名横向溢出')
  return '已验证单会话纪录、各模型纪录、切换模型、旧纪录、长名称、授权、退出、离线和悬浮窗'
}
