// A simulated desktop flag opts in to integrated controls. No real window receives commands.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const host=page.url()
  const name='检查订单离线重连后的保存流程 · Windows 端'
  const rows=[{name,project:'报表系统',key:'a'.repeat(16),rate:57.5,minute_tokens:3450,at:99,startedAt:80,finished:false,recent:[]}]
  await page.route('**/sessions/*',route=>route.fulfill({json:{time:100,rows}}))
  const resize=page.locator('.window-resize')
  if(await button('关闭窗口').count()||await resize.count())throw Error('普通页面不应接管窗口')
  await page.route(host,async route=>{
    const response=await route.fetch()
    const body=(await response.text()).replace('data-desktop="1"','data-desktop="1" data-frame="1"')
    await route.fulfill({response,body})
  })
  await page.addInitScript(()=>{
    const host=new EventTarget()
    const reply=data=>host.dispatchEvent(new MessageEvent('message',{data}))
    let maximized=false
    window.commands=[]
    host.postMessage=m=>{
      if(m.action==='compact')reply({id:m.id,result:m.enabled})
      if(m.action.startsWith('window.')){
        window.commands.push(m)
        if(m.action==='window.toggle')reply({windowMaximized:maximized=!maximized})
      }
    }
    window.chrome??={}
    window.chrome.webview=host
  })
  async function fits(width,height,bar){
    await page.setViewportSize({width,height})
    await button('关闭窗口').waitFor()
    const issue=await page.locator(bar).evaluate(el=>{
      const actions=el.querySelectorAll('button')
      if(getComputedStyle(el).webkitAppRegion!=='drag')return '没有拖动区'
      if(el.scrollWidth>el.clientWidth+1||el.getBoundingClientRect().right>innerWidth+1)return '顶栏溢出'
      for(const b of actions){
        const r=b.getBoundingClientRect()
        if(!r.width)continue
        if(getComputedStyle(b).webkitAppRegion!=='no-drag'||!b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)))
          return b.getAttribute('aria-label')||'控件无法点击'
      }
    })
    if(issue)throw Error(issue+' '+width)
  }
  async function checkResize(){
    const {width,height}=page.viewportSize()
    const directions=['nw','n','ne','w','e','sw','s','se']
    const before=await page.evaluate(()=>window.commands.length)
    const x=width/2,y=height/2
    for(const [left,top] of [[1,1],[x,1],[width-1,1],[1,y],[width-1,y],
      [1,height-1],[x,height-1],[width-1,height-1]]){
      await page.mouse.click(left,top)
    }
    const actions=await page.evaluate(start=>window.commands.splice(start),before)
    if(actions.map(m=>m.edge).join()!==directions.join()||
      actions.some(m=>m.action!=='window.resize'||Object.keys(m).length!==3))
      throw Error('八个透明缩放区的方向或消息不匹配')
    const issue=await resize.evaluate(el=>{
      const surface=document.querySelector('main')
      const rect=surface.getBoundingClientRect()
      if(rect.left!==0||rect.top!==0||rect.right!==innerWidth||rect.bottom!==innerHeight)return '窗口内容未铺满'
      if(el.contains(document.elementFromPoint(6,6)))return '缩放区盖住内容'
      if([...el.children].some(n=>{
        const style=getComputedStyle(n)
        return style.backgroundColor!=='rgba(0, 0, 0, 0)'||style.webkitAppRegion!=='no-drag'
      }))return '边缘有底色或误触拖动'
    })
    if(issue)throw Error(issue)
  }
  try{
    await page.reload()
    await button('打开悬浮小窗').waitFor()
    for(const width of [390,520,620,772,810,900,1024,1151,1366,1920])await fits(width,710,'header')
    await checkResize()
    await button('最大化窗口').click()
    await button('还原窗口').waitFor()
    if(await resize.count())throw Error('最大化时不应保留缩放区')
    await button('还原窗口').click()
    await button('跟随选中').click()
    await button('打开悬浮小窗').click()
    for(const width of [352,310,292])await fits(width,151,'.mini-bar')
    await checkResize()
    await page.getByText('报表系统',{exact:true}).waitFor()
    const end=page.locator('.mini .task-name span').last()
    if(await end.innerText()!=='Windows 端'||await end.evaluate(e=>e.clientWidth<e.scrollWidth))
      throw Error('窗口按钮挤掉了任务名末尾')
    await button('最小化窗口').click()
    await button('换任务').click()
    await fits(292,151,'.mini-bar')
    await page.keyboard.press('Escape')
    await page.locator('.mini-bell').click()
    await fits(292,151,'.mini-bar')
    await page.keyboard.press('Escape')
    await button('返回实时监控').click()
    await fits(900,640,'header')
    await button('关闭窗口').click()
    const cmds=await page.evaluate(()=>window.commands)
    if(cmds.map(m=>m.action).join()!=='window.toggle,window.toggle,window.minimize,window.close'||
      cmds.some(m=>Object.keys(m).length!==2))throw Error('窗口指令不匹配')
    return '原生回退、主窗十档宽度、长标题、最小小窗、子面板、拖动区和窗口指令'
  }finally{
    await page.unroute(host)
    await page.unroute('**/sessions/*')
  }
}
