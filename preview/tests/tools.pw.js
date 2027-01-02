// Uses only mock messages, synthetic records and the isolated CLI fixture.
async page => {
  await page.addInitScript(()=>{
    window.log=[]
    let revision=0, snapshot
    window.chrome??={}
    const events=new EventTarget()
    window.phase=phase=>events.dispatchEvent(new MessageEvent('message',{data:{phase}}))
    window.chrome.webview=Object.assign(events,{postMessage:m=>{
      window.log.push(m)
      const row={time:'2026-12-23 12:10:02',output:192,rate:'38.2',selected:'test',
        requested:'test',reported:'test',status:'同名',source:'WS response.model',turn:'t1',response:'r1',
        effort:'high',notice:'—',difference:false}
      const rows=Array.from({length:41},(_,i)=>({...row,response:'r'+(i+1)}))
      rows[39]={...rows[39],reported:'other',status:'名称不同',difference:true}
      const results={'capture.start':'waiting','capture.cancel':'idle',pin:m.enabled,
        import:1, export:m.differences?1:rows.length, probe:'模拟的独立检测结果'}
      let error
      if(m.action==='records'){
        if(m.snapshot===null&&m.page===1) snapshot=(++revision).toString(16).padStart(32,'0')
        else if(!snapshot||snapshot!==m.snapshot) error='明细版本不符'
        if(window.failPage){error='翻页失败';window.failPage=false}
        const filtered=m.differences?rows.filter(r=>r.difference):rows
        results.records={key:m.key,provider:'demo',snapshot,page:m.page,pages:Math.ceil(filtered.length/25),
          differences:m.differences,total:41,missing:0,noModel:0,different:1,filtered:filtered.length,
          rows:filtered.slice((m.page-1)*25,m.page*25)}
      }
      if(m.action==='export'&&m.snapshot!==snapshot) error='导出版本不符'
      if(m.action==='records.close'&&m.snapshot===snapshot) snapshot=null
      const respond=()=>events.dispatchEvent(new MessageEvent('message',{data:{id:m.id,result:results[m.action],error}}))
      if(m.action==='probe') window.finishProbe=respond
      else if(m.action==='records'&&window.holdPage) window.finishPage=respond
      else setTimeout(respond,20)
    }})
  })
  let capturing=false
  const rows=[{name:'测试会话',key:'1111111111111111',route:'default',model:'demo',at:100,rate:3.2,total:192,
    requested:'demo',reported:'未采集',status:'未采集',recent:[]},
    {name:'自定义渠道',key:'2222222222222222',route:'custom',routeEvidence:'override',probeAllowed:false,model:'vendor/claude-3.5:free',at:100,rate:1,total:60,
    requested:'vendor/claude-3.5:free',reported:'未采集',status:'未采集',recent:[]}]
  await page.route('**/sessions/*',r=>r.fulfill({json:{time:101,rows,skipped:0,capturing}}))
  const click=name=>page.getByRole('button',{name,exact:true}).click({timeout:3200})
  const panel=page.getByRole('dialog')
  const has=text=>panel.getByText(text,{exact:false}).first().waitFor({timeout:3000})
  const actions=()=>page.evaluate(()=>window.log.map(m=>m.action).join(','))
  const check=async()=>{
    // Measure the bottom sheet after its entrance, including when motion is enabled.
    await panel.evaluate(d=>Promise.all(d.getAnimations().map(animation=>animation.finished)))
    for(const width of [320,390,768,1024,1366]){
      await page.setViewportSize({width,height:width===768?520:800})
      const fit=await panel.evaluate(d=>document.documentElement.scrollWidth<=innerWidth+1 &&
        d.scrollWidth<=d.clientWidth+1 && d.getBoundingClientRect().bottom<=innerHeight+1 &&
        [...d.querySelectorAll('button')].every(b=>b.getBoundingClientRect().right<=d.getBoundingClientRect().right+1))
      if(!fit)throw Error('面板溢出 '+width)
    }
  }
  try {
    await page.reload()
    await click('核对模型名（可选）')
    await has('托盘')
    await has('无法补录')
    await check()
    await page.keyboard.press('Escape')
    if(await actions()) throw Error('看说明就发送了指令')
    await click('如何采集')
    await page.evaluate(()=>window.phase('checking'))
    await has('请先不要退出')
    await has('取消等待')
    if(await panel.getByRole('button',{name:'确认开启采集'}).count()) throw Error('检查期间仍可重复发起')
    await page.evaluate(()=>window.phase('unavailable'))
    await has('应用执行别名')
    await has('开始菜单')
    await has('确认重试')
    if(await panel.getByRole('listitem').count()) throw Error('入口不可用时仍提示退出 Codex')
    await check()
    await page.evaluate(()=>window.phase('idle'))
    await click('确认开启采集')
    await has('取消等待')
    await click('取消等待')
    await has('确认开启采集')
    if(await actions()!=='capture.start,capture.cancel') throw Error('确认或取消')
    await page.evaluate(()=>window.phase('connecting'))
    await has('等待采集程序连接')
    await page.evaluate(()=>window.phase('timeout'))
    await has('重试')
    await click('确认重试')
    await has('取消等待')
    await click('收起')
    await click('等待退出')
    await has('取消等待')
    capturing=true
    await page.evaluate(()=>window.phase('idle'))
    await has('如何停用')
    await has('控制其他设备')
    await check()
    if(await panel.getByRole('button',{name:'确认开启采集'}).count()) throw Error('采集活跃时重复启动')
    await page.keyboard.press('Escape')
    await click('会话工具')
    await check()
    await click('窗口置顶')
    await page.waitForSelector('.pin-tool[aria-pressed=true]',{timeout:2300})
    await panel.locator('select').selectOption(rows[1].key)
    await panel.getByText(/疑似中转/).waitFor()
    await panel.getByRole('button',{name:'独立检测'}).getByText(/请导入原服务的回包/).waitFor()
    await click('独立检测')
    await has('自定义渠道')
    await has('其他地址')
    if(await panel.getByRole('button',{name:'确认发送检测'}).count())throw Error('不能向默认线路发送中转模型')
    await click('导入回包')
    await has('Chat Completions')
    await click('返回工具')
    await panel.locator('select').selectOption(rows[0].key)
    await click('独立检测')
    await has('消耗额度')
    if((await actions()).includes('probe')) throw Error('未同意即检测')
    await click('返回工具')
    await click('独立检测')
    await click('确认发送检测')
    await click('关闭')
    capturing=false
    await page.evaluate(()=>window.phase('waiting'))
    await click('等待退出')
    if(await panel.getByRole('button',{name:'取消等待'}).isDisabled()) throw Error('检测期间无法取消等待')
    await click('取消等待')
    await click('暂不开启')
    await page.evaluate(()=>window.finishProbe())
    await click('会话工具')
    await click('独立检测')
    await has('模拟的独立检测结果')
    await click('重新检测')
    await has('确认发送检测')
    if((await actions()).split('probe').length!==2) throw Error('重新查看触发重复计费')
    await click('返回工具')
    await click('导入回包')
    await has('仅本次')
    await click('选择回包文件')
    await has('识别到 1 个')
    await click('查看原始明细')
    await has('r1')
    await has('当前日志 41 条')
    await check()
    await page.setViewportSize({width:390,height:800})
    for(const text of ['轮次选择','上批速度','38.2 tok/s','请求','回包']){
      await panel.getByText(text,{exact:true}).filter({visible:true}).first().waitFor({timeout:1500})
    }
    await page.setViewportSize({width:960,height:800})
    const records=panel.locator('button.raw-row')
    if(await records.count()!==25) throw Error('原始明细首页应显示 25 条')
    await records.last().click()
    await page.evaluate(()=>window.failPage=true)
    await click('明细下一页')
    await has('翻页失败')
    await has('r25')
    if(await records.count()!==25) throw Error('翻页失败后不应丢弃当前页')
    await click('明细下一页')
    await has('r26')
    if(await records.count()!==16) throw Error('原始明细末页应显示 16 条')
    if(await panel.locator('.raw-list').evaluate(el=>el.scrollTop)) throw Error('新页面未回到顶部')
    await click('明细上一页')
    await has('r1')
    await click('导出 CSV')
    await has('已导出 41 条记录')
    await panel.getByRole('checkbox',{name:'只看名称差异'}).check()
    await has('r40')
    if(await panel.getByText('r1',{exact:true}).count()) throw Error('未筛选名称差异')
    await click('导出 CSV')
    await has('已导出 1 条')
    await click('刷新明细')
    await panel.getByText('当前日志 41 条',{exact:false}).waitFor()
    await has('r40')
    if(await actions()!=='capture.start,capture.cancel,capture.start,pin,probe,capture.cancel,import,records,records,records,records,export,records,export,records')
      throw Error('工具操作序列错误 '+await actions())
    if(await page.evaluate(()=>window.log.some(m=>m.path || ['capture.start','probe'].includes(m.action)&&!m.confirm)))
      throw Error('缺少确认或带入路径')
    await page.keyboard.press('Escape')
    await page.waitForFunction(()=>window.log.at(-1).action==='records.close'&&window.log.at(-1).snapshot?.endsWith('2'))
    await click('会话工具')
    await page.evaluate(()=>window.holdPage=true)
    await click('原始明细与导出')
    await page.waitForFunction(()=>!!window.finishPage)
    await click('关闭')
    await page.evaluate(()=>{window.holdPage=false;window.finishPage()})
    await page.waitForFunction(()=>window.log.at(-1).action==='records.close'&&window.log.at(-1).snapshot?.endsWith('3'))
    await click('会话工具')
    await click('原始明细与导出')
    await has('r1')
    await page.evaluate(()=>{window.failPage=true;window.holdPage=true})
    const filter=panel.getByRole('checkbox',{name:'只看名称差异'})
    await filter.check()
    await page.evaluate(()=>{window.holdPage=false;window.finishPage()})
    await has('翻页失败')
    if(await filter.isChecked()||await records.count()!==25) throw Error('筛选失败后应保留原列表和筛选条件')
    await click('返回工具')
    await page.waitForFunction(()=>window.log.at(-1).action==='records.close'&&window.log.at(-1).snapshot?.endsWith('4'))
    await page.keyboard.press('Escape')
    await page.getByRole('heading',{name:'测试会话'}).waitFor({timeout:2500})
    return '采集确认、入口检查、保留配对提示、取消、超时、启用、窗口置顶、独立检测、导入、原始明细、筛选与 CSV 通过'
  } finally {
    await page.unroute('**/sessions/*')
    await page.reload()
  }
}
