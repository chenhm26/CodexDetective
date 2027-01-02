// Grow the mock host only in response to the actual request for panel space.
async page=>{
  const check=(ok,msg)=>{if(!ok)throw Error(msg)}
  const errors=[]
  page.on('pageerror',err=>errors.push(err.message))
  page.setDefaultTimeout(4000)
  const button=name=>page.getByRole('button',{name,exact:true})
  const types=[['small',184,216],['standard',352,181],['cloud',342,228],['tech',280,116],['dial',224,212]]
  const main=page.locator('main.mini'),card=page.locator('.mini-activity-list')
  let width,height,side,failed=false
  await page.exposeFunction('fitActivity',async demand=>{
    if(!width)return
    const w=width+(demand?360:0),h=Math.max(demand,height)
    await page.setViewportSize({width:w,height:h})
    return demand?{side,width:width/w,height:height/h,top:(h-height)/2/h,panelHeight:demand/h}:null
  })
  await page.addInitScript(()=>{
    const host=new EventTarget()
    window.reply=data=>host.dispatchEvent(new MessageEvent('message',{data}))
    host.postMessage=async m=>{
      if(m.action==='compact')window.reply({id:m.id,result:m.enabled})
      if(m.action==='window.outline'&&m.mask)window.reply({miniOutline:m.id})
      if(m.action==='mini.activity')window.reply({miniActivity:await window.fitActivity(m.height)})
    }
    window.chrome??={}
    window.chrome.webview=host
  })
  const now=Math.floor(Date.now()/1000)
  const rows=[
    {project:'CodexDetective',name:'修复悬浮窗按钮',rate:18.6,minute_tokens:1116},
    {project:'CodexDetective',name:'核对周额度',rate:7.7,minute_tokens:462},
    {project:'CorgiDesk',name:'测试远程连接',activity:'approval',rate:null,minute_tokens:null},
    {project:'CorgiDesk',name:'只有目录',origin:'remote-control',device:'远程 A',finished:null},
    {project:'历史',name:'已完成',finished:true}
  ].map((s,i)=>({key:String(i+1).repeat(16),startedAt:now-20,at:now,recent:[],finished:false,...s}))
  let visible=rows
  await page.route('**/sessions/*',r=>failed?r.fulfill({status:503}):r.fulfill({json:{time:now,
    meter:{at:now,plan:'pro',minutes:10080,used:11},rows:visible}}))
  await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'})
  await page.reload()
  await button(rows[0].name).waitFor()
  await button('打开悬浮窗').click()
  await main.waitFor()
  const moveOut=async()=>{
    await page.mouse.move(-8,-8)
    await page.evaluate(()=>window.reply({miniHover:false}))
    await card.waitFor({state:'hidden'})
    await page.waitForFunction(w=>innerWidth===w,width)
  }
  for(const [i,[style,w,h]] of types.entries()){
    width=w;height=h;side=i%2?'left':'right'
    await page.setViewportSize({width,height})
    await page.evaluate(miniSize=>window.reply({miniSettings:{miniSize,miniPinned:true,miniTransparency:0}}),style)
    await main.locator('.mini-active b',{hasText:'3'}).waitFor()
    if(style==='small')check(!(await main.innerText()).includes('全部会话'),'放大镜保留了范围标题')
    await page.evaluate(()=>{window.reply({miniDragging:true});window.reply({miniHover:true})})
    await page.waitForTimeout(350)
    check(!await card.isVisible()&&page.viewportSize().width===w,style+' 拖动期间自动展开')
    await page.evaluate(()=>{window.reply({miniHover:false});window.reply({miniDragging:false})})
    await main.hover()
    await card.waitFor()
    check(await card.locator('.activity-row').count()===3,style+' 活动数不符')
    check(await card.locator('h3').count()===2,style+' 未按项目分组')
    await card.getByText('等待确认').waitFor()
    await main.locator('.mini-active').click({trial:true})
    for(const title of ['切换风格','返回主窗口','关闭悬浮窗'])
      await button(title).click({trial:true})
    const box=await main.boundingBox(),list=await card.boundingBox()
    await page.evaluate(()=>{window.reply({miniDragging:true});window.reply({miniHover:false})})
    await page.waitForTimeout(350)
    check(await card.isVisible()&&page.viewportSize().width===w+360,style+' 移动时丢失已展开的菜单')
    await page.evaluate(()=>{window.reply({miniHover:true});window.reply({miniDragging:false})})
    check(Math.abs(box.width-w)<1&&Math.abs(box.height-h)<1,style+' 悬停挤压了读数')
    check(side==='left'?list.x+list.width<=box.x:box.x+box.width<=list.x,style+' 遮挡小窗')
    await card.locator('.activity-row').first().hover()
    await page.waitForTimeout(350)
    check(await card.isVisible(),style+' 移入列表时收起')
    await button('跟随 '+rows[0].name).click()
    await main.getByText('18.6',{exact:true}).first().waitFor()
    await main.locator('.mini-active b',{hasText:'3'}).waitFor()
    await button('取消跟随 '+rows[0].name).click()
    await main.getByText('26.3',{exact:true}).first().waitFor()
    await moveOut()
  }
  await page.evaluate(()=>window.reply({miniHover:true}))
  await card.waitFor()
  await main.locator('.mini-active').focus()
  await page.keyboard.press('ArrowDown')
  await card.locator('button:focus').waitFor()
  await page.keyboard.press('Escape')
  await card.waitFor({state:'hidden'})
  check(await main.locator('.mini-active:focus').count(),'未归还焦点')
  await moveOut()
  width=280;height=116;side='left'
  await page.setViewportSize({width,height})
  await page.evaluate(()=>window.reply({miniSettings:{miniSize:'tech',miniPinned:true,miniTransparency:0}}))
  visible=['修复 Windows 悬浮窗与列表对齐','核对新版安装包与升级回退','全面测试最新 Rust 版本，检查日志格式变化',
    '验证远程屏幕共享与中文输入','优化弱网刷新速度与文件传输','复测远程模型用量和长会话恢复'].map((name,i)=>({
    ...rows[0],name,key:String(i+1).repeat(16),project:i<3?'CodexDetective':i<5?'vnc':'远程 469B'
  }))
  await main.locator('.mini-active b',{hasText:'6'}).waitFor()
  await main.hover()
  await card.waitFor()
  check(await card.evaluate(el=>el.scrollHeight<=el.clientHeight+1&&el.scrollWidth<=el.clientWidth+1&&
    [...el.querySelectorAll('.activity-title')].every(t=>t.scrollHeight<=t.clientHeight+1)),
  '六条活动会话应完整显示，无截断和多余滚动条')
  await moveOut()
  visible=Array.from({length:15},(_,i)=>({...rows[0],key:String(i+11).padStart(16,'0'),
    name:'核对很长的项目名和会话名是否保留可辨认的结尾 · 任务 '+i,project:'长项目名称'.repeat(8)}))
  await main.locator('.mini-active b',{hasText:'15'}).waitFor()
  await main.locator('.mini-active').click()
  await card.waitFor()
  check(await card.evaluate(el=>el.scrollWidth<=el.clientWidth+1&&el.scrollHeight>el.clientHeight),'长列表无法纵向滚动或横向溢出')
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('End')
  await card.locator('button').last().evaluate(el=>{
    if(document.activeElement!==el)throw Error('没有选中最后一个活动会话')
  })
  // The host can collapse the extension independently for a resize or tray restore.
  await page.evaluate(async()=>window.reply({miniActivity:await window.fitActivity(0)}))
  await card.waitFor({state:'hidden'})
  check(await main.locator('.mini-active').getAttribute('aria-expanded')==='false','窗口复原后活动列表仍标记为展开')
  await main.locator('.mini-active').click()
  await card.waitFor()
  await moveOut()
  visible=[]
  await main.locator('.mini-active b',{hasText:'0'}).waitFor()
  await main.hover()
  await card.getByText('暂无活动会话').waitFor()
  failed=true
  await main.locator('.mini-active b',{hasText:'—'}).waitFor()
  await card.getByText('已断开，等待重连').waitFor()
  check(!errors.length,errors.join('/'))
  return '五款活动数、分组、按钮热区、跟随、键盘、长列表、托盘复原、空数据和断线'
}
