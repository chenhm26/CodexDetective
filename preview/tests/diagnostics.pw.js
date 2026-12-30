// All exercises use synthetic local data. No network probe or file writes.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const expect=(ok,reason)=>{if(!ok)throw Error(reason)}
  const errors=[]
  page.on('pageerror',e=>errors.push(e.message))
  page.on('console',m=>{if(m.type()==='error')errors.push(m.text())})
  page.setDefaultTimeout(6000)
  await page.setViewportSize({width:1380,height:911})
  await page.addInitScript(() => {
    const host=new EventTarget()
    window.chrome??={}
    window.chrome.webview=host
    window.commands=[]
    window.reply=data=>host.dispatchEvent(new MessageEvent('message',{data:structuredClone(data)}))
    const now=()=>Math.floor(Date.now()/1000)
    const info=(summary,lines=[],risk=false)=>({summary,lines,risk})
    const checks={at:now(),projects:[{name:'绘本工作室',selection:'6'.repeat(32)}],items:{
      history:info('26 条未归档',['当前索引 · 26 条未归档，4 条已归档']),
      network:info('未见连续断线',['近 10 分钟未见断线或重试记录。']),
      git:info('0 个进程',['近期项目 · 绘本工作室']),mcp:info('2 个 Node 进程',['数量包含其他 Node 任务，无法仅凭数量确认是哪项服务。']),
      trees:info('1 个工作树',['绘本工作室 · 插图']),
      rules:info('AGENTS.md',['绘本工作室 · 指令文件合计 6 KiB']),
      encoding:info('查看保护规则'),sandbox:info('未见连续失败')
    }}
    const disk={at:now(),rows:[{key:'database',label:'Codex 数据库和写入日志',size:520*1048576,free:142*1073741824,total:512*1073741824,growth:2048,seconds:180}]}
    const config={state:'valid',revision:'f'.repeat(64),enabled:false,settled:true,message:'TOML 语法正常。',versions:[]}
    const installed={}
    const healthStatus={checks,disk,config}
    window.tools=()=>{
      checks.items.mcp=info('26 个 Node 进程',['数量包含其他 Node 任务，无法仅凭数量确认是哪项服务。'],true)
      window.reply({healthStatus})
    }
    window.sample=(risk=false)=>{
      checks.items.mcp=info('2 个 Node 进程')
      checks.items.git=risk?info('空闲时 CPU 偏高',['近 60 秒 · 持续运行的 Git 平均占单核 CPU 的 72%','近期项目 · 绘本工作室'],true):info('0 个进程',['近期项目 · 绘本工作室'])
      checks.at=now()
      window.reply({accountStatus:{state:'local',locked:false,failures:0,threshold:10},healthStatus})
    }
    host.postMessage=m=>{
      window.commands.push(m)
      const reply=result=>window.reply({id:m.id,result})
      if(m.action==='checks.inspect'){
        checks.at=now()
        return reply(checks)
      }
      if(m.action==='checks.refresh'){
        checks.at=now()
        return reply(healthStatus)
      }
      if(m.action==='checks.probe')return reply({lines:['网页可访问 · 200']})
      if(m.action==='checks.find')return reply({lines:['26 份本地记录 · 已归档 4 份']})
      if(m.action==='checks.open'||m.action==='disk.open')return reply({opened:true})
      if(m.action==='disk.inspect')return reply(disk)
      if(m.action.startsWith('config.')){
        if(m.action==='config.enable')config.enabled=true
        if(m.action==='config.disable')config.enabled=false
        return reply(config)
      }
      if(m.action.startsWith('protection.')||m.action.startsWith('window.rules.')){
        const topic=m.topic||'account'
        if(m.action.endsWith('.apply'))installed[topic]=true
        if(m.action.endsWith('.undo'))installed[topic]=false
        const revision='a'.repeat(64)
        if(topic==='mcp')return reply({file:'config.toml',revision,items:[{selection:'b'.repeat(32),name:'notes',paused:!!installed[topic]},{selection:'c'.repeat(32),name:'design',paused:false}]})
        const state=installed[topic]?'installed':'available'
        if(topic==='account'||topic==='encoding')
          return reply({state,file:'AGENTS.md',revision,rule:topic==='account'?'- 复用 Chromium Headless Shell。':'- 保留原有文件编码和换行。'})
        return reply({state,file:'hooks.json',revision,command:'"C:\\Program Files\\CodexDetective\\CodexDetective.exe" --detective-'+topic})
      }
    }
  })
  await page.reload()
  await button('常见问题').click()
  const rows=page.locator('.issue-toggle')
  const count=action=>page.evaluate(a=>window.commands.filter(m=>m.action===a).length,action)
  const dialog=page.getByRole('dialog')
  await page.evaluate(()=>window.sample())
  await page.getByText('26 条未归档',{exact:true}).waitFor()
  await page.evaluate(()=>document.fonts.ready)
  expect(await rows.count()===12&&!await page.locator('.issue-content').count(),'未默认收起 12 项')
  expect(!await count('protection.inspect'),'未打开详情就检查保护项')
  await page.mouse.move(1,1)
  await page.screenshot({path:'PHASE/summary.png'})
  await page.evaluate(()=>window.reply({accountStatus:{state:'unknown'}}))
  await button('检查全部').click()
  expect(await count('checks.refresh')===1,'全量检查次数')
  const missed=page.locator('.checks-status').getByText('1 项未能检查',{exact:true})
  await missed.waitFor()
  expect(await rows.first().getAttribute('aria-label')==='账户风险','未能检查的项目未置顶')
  await page.mouse.move(0,0)
  await page.screenshot({path:'PHASE/unknown.png'})
  await missed.click()
  await page.getByText(/无法确认本机账户状态/).waitFor()
  await page.evaluate(()=>window.sample())
  await missed.waitFor({state:'hidden'})
  await button('账户风险').click()
  await button('检查设置').click()
  await dialog.getByText('自动检查本机').waitFor()
  await page.keyboard.press('Escape')
  expect(await button('检查设置').evaluate(n=>n===document.activeElement),'设置关闭后焦点')
  await page.keyboard.press('Tab')
  await page.keyboard.press('Enter')
  await button('设置自动停止').waitFor()
  await button('设置自动停止').click()
  await dialog.getByText(/PostCompact/).waitFor()
  await page.keyboard.press('Escape')
  expect(!await count('protection.apply'),'取消自动停止仍写入')
  await page.keyboard.press('Escape')
  expect(await button('任务反复整理上下文').getAttribute('aria-expanded')==='false','Esc 未收起')
  await button('连接与重试').click()
  await button('检查连接').click()
  await button('取消').click()
  expect(!await count('checks.probe'),'取消后发起联网检查')
  await button('检查连接').click()
  await button('确认检查').click()
  await page.getByText(/网页可访问/).waitFor()
  await button('会话记录').click()
  await button('查找本机会话').click()
  await page.getByText(/26 份本地/).waitFor()
  expect(await page.locator('.issue-content').count()===1,'应只展开一项')
  await page.evaluate(()=>window.tools())
  const inspections=await count('protection.inspect')
  await button('外部工具异常').click()
  await page.locator('#status-mcp').filter({hasText:'后台进程较多，来源待确认'}).waitFor()
  expect(await count('protection.inspect')===inspections&&!await button('停用 notes').count(),'未主动管理就访问服务')
  await button('稍后复查').click()
  expect(await count('checks.inspect')===1,'复查没有重新采样')
  await page.getByText(/已复查.*来源仍待确认/).waitFor()
  await page.screenshot({path:'PHASE/unknown-tools.png'})
  await page.locator('summary').filter({hasText:'管理外部工具'}).click()
  await button('停用 notes').waitFor()
  await page.setViewportSize({width:320,height:760})
  await page.locator('.workspace').evaluate(el=>el.scrollTop=0)
  expect(await page.locator('.workspace,.common-issues,.issue-toggle,.service-row').evaluateAll(nodes=>
    nodes.every(n=>n.scrollWidth<=n.clientWidth+1)),'服务列表横向溢出')
  await page.screenshot({path:'PHASE/tools-narrow.png'})
  await button('停用 design').click()
  await dialog.getByText(/尚不能确认此服务引起了提醒/).waitFor()
  await dialog.getByText('design',{exact:true}).waitFor()
  await page.screenshot({path:'PHASE/confirm-service.png'})
  await page.keyboard.press('Escape')
  expect(await button('停用 design').evaluate(n=>n===document.activeElement),'取消没有返回对应服务')
  expect(!await count('protection.apply'),'取消后停用了工具')
  await button('停用 notes').click()
  await button('确认停用').click()
  await button('恢复 notes').click()
  await button('确认撤销').click()
  await page.setViewportSize({width:1380,height:911})
  await page.evaluate(()=>window.sample())
  await button('中文乱码保护').click()
  await button('添加编码规则').click()
  await button('确认添加').click()
  await button('撤销编码规则').click()
  await button('确认撤销').click()
  await button('账户风险').click()
  await page.locator('summary').filter({hasText:'预防再次发生'}).click()
  await button('检查启动设置').click()
  expect(await button('检查启动设置').evaluate(n=>n.getBoundingClientRect().bottom<=innerHeight),'展开后操作仍在视口外')
  await button('设置启动检查').click()
  await dialog.getByText(/PreToolUse/).waitFor()
  await button('取消').click()
  const edits=await page.evaluate(()=>window.commands.filter(m=>/^protection\.(apply|undo)$/.test(m.action)))
  expect(edits.length===4&&edits.every(m=>m.confirm&&m.revision==='a'.repeat(64)&&!m.path&&!m.command),'写入未绑定预览')
  await button('实时监控').click()
  await page.evaluate(()=>window.sample(true))
  await page.getByRole('region',{name:'新提醒'}).getByRole('button',{name:/查看原因/}).click()
  await button('打开 绘本工作室').click()
  expect(await rows.first().getAttribute('aria-label')==='后台资源占用','风险项没有置顶')
  expect(await count('checks.open')===1,'目标项目未打开')
  await page.mouse.move(1,1)
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({colorScheme})
    for(const width of [1380,780,390,320]){
      await page.setViewportSize({width,height:width>900?911:780})
      await page.locator('.workspace').evaluate(n=>n.scrollTop=0)
      const overflow=()=>page.evaluate(()=>Array.from(document.querySelectorAll(
        '.workspace,.common-issues,.checks-bar,.issue-toggle,.issue-toggle small,.issue-content,dialog'
      )).find(n=>n.scrollWidth>n.clientWidth+1)?.className)
      const culprit=await overflow()
      expect(!culprit,'横向溢出 '+width+' '+culprit)
      if(width===1380||width===390)await page.screenshot({path:'PHASE/risk-'+colorScheme+width+'.png'})
      await button('任务反复整理上下文').click()
      await button('设置自动停止').click()
      expect(!await overflow(),'弹框横向溢出 '+width)
      if(width===390&&colorScheme==='dark')await page.screenshot({path:'PHASE/hook-dark.png'})
      await page.keyboard.press('Escape')
      await button('后台资源占用').click()
    }
  }
  await page.emulateMedia({colorScheme:'light'})
  await page.setViewportSize({width:1240,height:820})
  await page.evaluate(()=>window.reply({accountStatus:{state:'unknown'}}))
  await page.locator('.checks-status').getByText('1 项需要关注').waitFor()
  await page.locator('.checks-status').getByText('1 项未能检查').click()
  await page.getByText(/无法确认本机账户状态/).waitFor()
  await page.evaluate(()=>window.sample())
  await button('实时监控').click()
  await page.evaluate(()=>window.reply({accountStatus:{state:'local',locked:false,threshold:10,failures:7,browser:'Chrome'}}))
  await page.getByRole('region',{name:'新提醒'}).getByRole('button',{name:/还差 3 次.*查看处理步骤/}).click()
  const pause=button('复制暂停指令')
  await pause.waitFor()
  await page.mouse.move(0,0)
  await page.screenshot({path:'PHASE/account-risk.png',scale:'css'})
  await page.locator('[data-topic=account]').screenshot({path:'PHASE/account-row.png',scale:'css'})
  const prevent=page.locator('summary').filter({hasText:'预防再次发生'})
  await prevent.click()
  await button('为新会话添加保护').click()
  await button('添加规则').click()
  await page.getByText(/已添加.*当前账户仍有风险/).waitFor()
  await button('实时监控').click()
  await page.evaluate(()=>window.sample())
  await page.setViewportSize({width:390,height:760})
  await page.evaluate(()=>window.reply({accountStatus:{state:'local',locked:false,threshold:10,failures:7,browser:'Chrome'}}))
  await page.getByRole('region',{name:'新提醒'}).getByRole('button',{name:/查看处理步骤/}).click()
  await pause.waitFor()
  expect(await pause.evaluate(el=>el.getBoundingClientRect().bottom<=el.closest('.workspace').getBoundingClientRect().bottom),
    '再次提醒后暂停指令被遮住')
  await page.mouse.move(1,1)
  await page.screenshot({path:'PHASE/account-narrow.png',scale:'css'})
  await prevent.click()
  await button('移除保护规则').waitFor()
  const url=page.url()
  let platform
  await page.route(url,async route=>{
    const response=await route.fetch()
    const body=(await response.text()).replace('data-frame="1"','data-platform="'+platform+'"')
    await route.fulfill({response,body})
  })
  await page.addInitScript(()=>{
    const channel={postMessage(value){
      const msg=JSON.parse(value)
      if(msg.action==='checks.refresh'){
        const result={checks:{at:1799960000,manual:true,items:{history:{summary:'10 条未归档'}}}}
        window.dispatchEvent(new MessageEvent('codex-detective',{data:{id:msg.id,result}}))
      }
    }}
    window.codexDetective=channel
    window.webkit={messageHandlers:{codexDetective:channel}}
  })
  await page.setViewportSize({width:1160,height:780})
  for(platform of ['macos','linux']){
    await page.reload()
    await button('常见问题').click()
    expect(await rows.count()===9&&!await button('账户风险').count(),platform+' 可用项目')
    await button('检查全部').click()
    await page.getByText('10 条未归档',{exact:true}).waitFor()
  }
  expect(!errors.length,errors.join(' / '))
  return '分组折叠、风险置顶、键盘、提醒、设置、项目定位、联网确认、取消、撤销、四种宽度深浅色通过'
}
