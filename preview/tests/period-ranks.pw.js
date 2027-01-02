// The real desktop page with an isolated, deterministic native response.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const check=(yes,hint)=>{if(!yes)throw Error(hint)}
  await page.addInitScript(()=>{
    window.chrome??={}
    const host=window.chrome.webview=new EventTarget()
    const mock=window.fixture={period:'all',mode:'ready',joined:false,ops:[]}
    const bounds={
      day:['2025-01-01','2025-01-02'],week:['2024-12-30','2025-01-06'],month:['2025-01-01','2025-02-01'],
      quarter:['2025-01-01','2025-04-01'],year:['2025-01-01','2026-01-01'],
      'prev-day':['2024-12-31','2025-01-01'],'prev-week':['2024-12-23','2024-12-30'],
      'prev-month':['2024-12-01','2025-01-01'],'prev-quarter':['2024-10-01','2025-01-01'],
      'prev-year':['2024-01-01','2025-01-01']
    }
    host.postMessage=({id,action,op,...extra})=>{
      if(action!=='peaks.control')return
      if(Object.keys(extra).length)throw Error('页面不应提供成绩、时间或凭证')
      if(op!=='status')mock.ops.push(op)
      if(op==='all'||Object.hasOwn(bounds,op))mock.period=op
      if(op==='joinAll')mock.joined=true
      if(op==='joinPeriods')mock.sharingPeriods=true
      if(op==='joinModels')mock.sharingModels=true
      if(op==='leave')mock.joined=mock.sharingModels=mock.sharingPeriods=false
      const {period,mode,joined,sharingPeriods,sharingModels}=mock
      const dated=period!=='all'
      const [start,end]=dated?bounds[period].map(s=>Date.parse(s)/1000):[0,0]
      const empty=mode==='empty'||period.startsWith('prev-')
      const model={name:'gateway/qwen-3',source:'reported'}
      const local=empty?{}:{speed:423,speedAt:start+120,atSpeed:3,sessions:4,sessionsAt:start+150,
        single:258,singleAt:start+110,singleModel:model,byModel:[
          {model,speed:258,at:start+110,family:'qwen'},
          {model:{name:'relay/claude-sonnet',source:'requested'},speed:217,at:start+100,family:'claude'}]}
      function scores(n,family=false){
        const top=empty?[]:Array.from({length:10},(_,i)=>({
          number:50+i,score:i<2?n+2:n+2-i,rank:i===1?1:i+1})).filter(s=>s.score>0)
        const mine=joined&&(!dated||sharingPeriods)&&(!family||sharingModels)?top[2]??null:null
        return {top,mine}
      }
      const board=['unsupported','busy','offline'].includes(mode)?null:{
        speed:scores(dated?423:9876),single:scores(258),sessions:scores(4),families:{qwen:scores(258,true)}}
      const leaderboard={period,start,end,local,joined,sharingSingle:joined,sharingModels,sharingPeriods,board,
        checked:1735690000,state:mode==='offline'||mode==='busy'?mode:'ready',unsupported:mode==='unsupported',
        periodError:mode==='storage',periodLimit:mode==='limit',scoreLimit:mode==='too-large'}
      host.dispatchEvent(new MessageEvent('message',{data:{id,leaderboard}}))
    }
  })
  await page.route(page.url(),async route=>{
    const response=await route.fetch()
    await route.fulfill({response,body:(await response.text()).replace('data-desktop="1"','data-desktop="1" data-frame="1"')})
  })
  await page.route('**/sessions/*',r=>r.fulfill({json:{
    peaks:{speed:9876,speedAt:1700000000,atSpeed:5,single:5000,sessions:6},
    rows:[],time:1735690000,alerts:[],capturing:false,skipped:0}}))
  await page.reload()
  const open=button('查看会话排行榜')
  await open.press('Enter')
  const dialog=page.getByRole('dialog',{name:'会话排行榜'})
  const picker=dialog.getByRole('combobox',{name:'排行周期'})
  await picker.waitFor()
  const contains=text=>dialog.getByText(text).first().waitFor()
  const mode=async value=>{
    await page.evaluate(mode=>{window.fixture.mode=mode},value)
    if(await button('刷新排行榜').isEnabled())await button('刷新排行榜').click()
  }
  const ops=()=>page.evaluate(()=>window.fixture.ops)
  const focus=el=>el.evaluate(n=>document.activeElement===n)
  check(await picker.inputValue()==='all','首次打开应显示原历史榜')
  check(await picker.locator('option').count()===11,'缺少周期')
  await contains('987.6 tok/s')
  await picker.focus()
  await page.keyboard.press('ArrowDown')
  await contains('42.3 tok/s')
  check(await focus(picker),'选择后键盘焦点丢失')
  check(await picker.evaluate(el=>getComputedStyle(el.parentElement).outlineStyle!=='none'),'周期控件缺少焦点边框')
  check(await picker.getAttribute('aria-describedby')==='rank-dates','周期控件未关联日期范围')
  check(await picker.inputValue()==='day','无法用键盘切到日榜')
  const choose=async value=>{
    await picker.selectOption(value)
    await page.waitForFunction(op=>window.fixture.period===op,value)
  }
  for(const unit of ['day','month','quarter','year','prev-day','prev-week','prev-month','prev-quarter','prev-year','week']){
    await choose(unit)
    check(!((await dialog.innerText()).includes('987.6')),'历史峰值混入周期')
    if(unit.startsWith('prev-'))await contains('暂无纪录')
    if(unit==='quarter'){
      const clock=await page.evaluate(()=>['2025-01-01','2025-04-01'].map(s=>{
        const d=new Date(s+'T00:00:00Z'),two=n=>String(n).padStart(2,'0')
        return d.getFullYear()+'/'+two(d.getMonth()+1)+'/'+two(d.getDate())+' '+two(d.getHours())+':'+two(d.getMinutes())
      }))
      const displayed=await dialog.locator('.rank-dates span:last-child time').allInnerTexts()
      check(displayed.join()===clock.join(),'季度起止必须各自换算本地时间')
    }
  }
  const dates=dialog.locator('.rank-dates')
  check((await dates.innerText()).includes('2024/12/30 00:00')&&(await dates.innerText()).includes('2025/01/06 00:00'),'UTC 跨年周范围错误')
  const localTime=await page.evaluate(()=>{
    const d=new Date('2024-12-30T00:00:00Z')
    return [d.getHours(),d.getMinutes()].map(n=>String(n).padStart(2,'0')).join(':')
  })
  check((await dates.innerText()).includes('本地')&&(await dates.innerText()).includes(localTime),'本地时区错误')
  check(!(await ops()).some(s=>s.startsWith('join')),'切换周期意外参榜')
  await button('匿名参榜').click()
  await button('加入周期榜').press('Enter')
  await contains(/最近 7 个 UTC 日/)
  await button('取消').press('Enter')
  await page.waitForFunction(()=>document.activeElement.textContent==='加入周期榜')
  check(!(await ops()).includes('joinPeriods'),'取消后仍然授权')
  await button('加入周期榜').click()
  await dialog.screenshot({path:'period-confirm.png'})
  await button('确认加入').click()
  await contains('第 3 名')
  await button('可测会话数').click()
  await contains('4 个')
  await button('单会话').click()
  const family=dialog.getByRole('combobox',{name:'模型系列'})
  await family.selectOption('qwen')
  await contains(/gateway\/qwen-3/)
  check(!await dialog.locator('[data-mine]').count(),'没有授权系列就显示了系列排名')
  await button('加入系列榜').click()
  await contains(/周期榜/)
  await button('确认加入').click()
  await contains('第 3 名')
  await family.selectOption('all')
  const ranks=await dialog.locator('.rank-public tbody td:first-child').allInnerTexts()
  check(ranks.slice(0,3).join()==='1,1,3','并列顺序错误')
  const audit=[]
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({colorScheme,reducedMotion:'reduce'})
    for(const width of [1366,768,390,320]){
      await page.setViewportSize({width,height:width>400?850:710})
      await dialog.evaluate(el=>el.scrollTop=0)
      const report=await dialog.evaluate(el=>{
        const nodes=[el,...el.querySelectorAll('.rank-period,.rank-dates,.rank-dates span,.peak-share,button,th,td')]
        const overflow=nodes.filter(n=>n.scrollWidth>n.clientWidth+1).map(n=>n.className||n.tagName)
        const names=['.rank-period','.rank-dates','.peak-readout strong','.rank-line','.peak-share']
        const rects=names.map(name=>el.querySelector(name).getBoundingClientRect())
        const visible=rects.every(r=>r.width>0&&r.top>=0&&r.bottom<=innerHeight)
        const clear=rects.every((r,i)=>!i||r.top>=rects[i-1].bottom)
        const style=name=>getComputedStyle(el.querySelector(name))
        const luminance=rgb=>rgb.match(/\d+/g).slice(0,3).reduce((sum,v,i)=>{
          const c=Number(v)/255
          return sum+[.2126,.7152,.0722][i]*(c<=.04045?c/12.92:((c+.055)/1.055)**2.4)
        },0)
        const contrast=(fg,bg)=>{
          const [a,b]=[luminance(fg),luminance(bg)].sort((x,y)=>x-y)
          return Number(((b+.05)/(a+.05)).toFixed(2))
        }
        const dates=style('.rank-dates'),title=style('.rank-period'),paper=getComputedStyle(el).backgroundColor
        return {overflow,visible,clear,width:innerWidth,title:title.fontSize,weight:title.fontWeight,
          font:title.fontFamily,dates:dates.fontSize,ink:dates.color,paper:dates.backgroundColor,
          ratio:contrast(dates.color,dates.backgroundColor),headingRatio:contrast(title.color,paper)}
      })
      check(report.visible&&report.clear&&!report.overflow.length,JSON.stringify(report))
      check(report.ratio>=4.5&&report.headingRatio>=4.5,'日期或标题对比度不足 '+JSON.stringify(report))
      audit.push({colorScheme,...report})
      await dialog.screenshot({path:'period-'+colorScheme+width+'.png'})
      if(width===390){
        await button('本机型号').click()
        await dialog.getByRole('table',{name:'本机各模型的单会话纪录'}).waitFor()
        await button('公开榜').click()
      }
    }
  }
  await page.setViewportSize({width:1366,height:850})
  await button('合计速度').click()
  await mode('storage')
  await contains(/无法读写本机周期纪录/)
  await mode('limit')
  await contains(/超出参榜上限/)
  await mode('too-large')
  await contains(/历史纪录超出参榜上限/)
  check(await button('退出排行榜').isEnabled(),'成绩超限也应当允许撤榜')
  await mode('unsupported')
  await contains(/服务暂未提供周期榜/)
  check(!await dialog.locator('.rank-scroll').count(),'旧服务显示了错误榜单')
  await dialog.screenshot({path:'period-unsupported.png'})
  await mode('offline')
  await contains(/暂时无法刷新/)
  await mode('empty')
  await contains('还没有人上榜')
  await dialog.screenshot({path:'period-empty.png'})
  await mode('busy')
  await contains(/正在读取公开成绩/)
  await mode('ready')
  await contains('第 3 名')
  await button('退出排行榜').click()
  await contains(/所有榜单/)
  await button('确认撤下').click()
  await button('匿名参榜').waitFor()
  const permissions=(await ops()).filter(s=>s.startsWith('join')||s==='leave')
  check(permissions.join()==='joinAll,joinPeriods,joinModels,leave','授权顺序错误')
  await choose('all')
  await contains('987.6 tok/s')
  await page.keyboard.press('Escape')
  check(await focus(open),'关闭后未恢复焦点')
  return {audit,permissions,localTime}
}
