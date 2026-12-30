// Only synthetic desktop messages. No real rules, clipboard, accounts or notifications.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const check=(ok,reason)=>{if(!ok)throw Error(reason)}
  const banner=page.getByRole('region',{name:'新提醒'})
  const panel=page.locator('.common-issues')
  const issue=button('常见问题')
  const sample=(failures,extra={})=>page.evaluate(value=>window.sample(value),
    {state:'local',locked:false,threshold:10,failures,...extra})
  const writes=()=>page.evaluate(()=>window.calls.filter(m=>/^window\.rules\.(apply|undo)$/.test(m.action)))
  const policy=page.getByRole('checkbox',{name:'监控并提醒'})
  async function checkContrast(control){
    const contrast=await control.evaluate(el=>{
      const style=getComputedStyle(el)
      function luminance(color){
        const rgb=color.match(/\d+/g).slice(0,3).map(v=>v/255)
          .map(v=>v<=0.04045?v/12.92:Math.pow((v+0.055)/1.055,2.4))
        return 0.2126*rgb[0]+0.7152*rgb[1]+0.0722*rgb[2]
      }
      const a=luminance(style.color),b=luminance(style.backgroundColor)
      return (Math.max(a,b)+0.05)/(Math.min(a,b)+0.05)
    })
    check(contrast>=4.5,'修复按钮文字对比度不足 '+contrast)
  }
  await page.locator('.records').waitFor()
  check(!await issue.count(),'普通网页暴露了账户工具')
  await page.addInitScript(()=>{
    const host=new EventTarget()
    window.chrome??={}
    window.chrome.webview=host
    window.calls=[]
    window.result='available'
    window.reply=data=>host.dispatchEvent(new MessageEvent('message',{data}))
    let accountStatus,heartbeat
    window.sample=value=>{
      accountStatus=value
      window.reply({accountStatus})
      clearInterval(heartbeat)
      heartbeat=setInterval(()=>window.reply({accountStatus}),2000)
    }
    host.postMessage=m=>{
      window.calls.push(m)
      if(m.action==='compact')window.reply({id:m.id,result:m.enabled})
      if(!m.action.startsWith('window.rules.'))return
      if(m.action==='window.rules.apply')window.result='installed'
      if(m.action==='window.rules.undo')window.result='available'
      const state=window.result
      window.reply({id:m.id,result:{file:'AGENTS.override.md',state,revision:'a'.repeat(64),
        error:state==='blocked'?'规则已变化，请重新检查后再确认。':null,
        rule:'## Windows 浏览器自动化与账户保护\n\n- 使用 Chromium Headless Shell，复用浏览器进程。\n- 失败时停止自己的测试，不修改密码。'}})
    }
    Object.defineProperty(navigator,'clipboard',{value:{writeText:async s=>{window.copied=s}}})
  })
  let offline=false
  await page.route('**/sessions/*',r=>r.fulfill({status:offline?503:200,json:{rows:[],time:1234}}))
  await page.reload()
  await issue.waitFor()
  await sample(7,{browser:'Chrome'})
  await banner.getByRole('button',{name:/Windows 账户风险.*Chrome.*7.*10.*查看处理步骤/}).waitFor()
  check(!await page.evaluate(()=>window.calls.some(m=>m.action==='notice'||m.action.startsWith('window.rules.'))),'未经点击就读取规则、修复或通知')
  await page.screenshot({path:'PHASE/account-alert.png'})
  await banner.getByRole('button',{name:/查看处理步骤/}).click()
  await panel.getByText(/距锁定阈值还差 3 次/).waitFor()
  const prevent=panel.locator('summary').filter({hasText:'预防再次发生'})
  const copy=button('复制暂停指令')
  await copy.waitFor()
  check(!await page.evaluate(()=>window.calls.some(m=>m.action.startsWith('window.rules.'))),'未展开预防选项就检查规则')
  check((await writes()).length===0,'查看提醒就改了规则')
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({colorScheme})
    for(const width of [1366,780,390,320]){
      await page.setViewportSize({width,height:width>900?880:720})
      await page.locator('.workspace').evaluate(node=>node.scrollTop=0)
      check(!await page.evaluate(()=>['nav','header','.workspace','.common-issues'].some(s=>{
        const node=document.querySelector(s)
        return node.scrollWidth>node.clientWidth+1
      })),'菜单或账户页溢出 '+width)
      if(width===1366||width===390)await page.screenshot({path:'PHASE/account-'+colorScheme+width+'.png'})
      check(await copy.evaluate(el=>{
        const b=el.getBoundingClientRect(),w=el.closest('.workspace').getBoundingClientRect()
        return b.top>=w.top&&b.bottom<=Math.min(w.bottom,innerHeight)
      }),'第一屏看不到暂停指令 '+width)
      await checkContrast(copy)
      await prevent.click()
      await button('为新会话添加保护').waitFor()
      await checkContrast(button('为新会话添加保护'))
      await button('为新会话添加保护').click()
      const dialog=page.getByRole('dialog',{name:'添加浏览器保护规则？'})
      await dialog.getByText('AGENTS.override.md').waitFor()
      await dialog.getByText(/不会暂停当前测试/).waitFor()
      check(!await dialog.getByText(/Headless Shell/).isVisible(),'规则全文未折叠')
      if(width===1366)await dialog.screenshot({path:'PHASE/account-collapsed-'+colorScheme+'.png'})
      await dialog.locator('summary').click()
      await dialog.getByText(/Headless Shell/).waitFor()
      await checkContrast(button('添加规则'))
      check(!await dialog.evaluate(n=>n.scrollWidth>n.clientWidth+1),'确认框溢出 '+width)
      if(width===1366)await dialog.screenshot({path:'PHASE/account-confirm-'+colorScheme+'.png'})
      await page.keyboard.press('Escape')
      check(await button('为新会话添加保护').evaluate(n=>n===document.activeElement),'取消后焦点未归还')
      await prevent.click()
    }
  }
  check((await writes()).length===0,'按 Esc 修改了规则')
  await page.setViewportSize({width:1366,height:850})
  await copy.click()
  await panel.getByText(/已复制.*发送/).waitFor()
  const details=panel.locator('summary').filter({hasText:'查看检测详情'})
  await details.click()
  await panel.getByText(/无法确认是否由 Codex/).waitFor()
  await details.click()
  await prevent.click()
  check(await page.evaluate(()=>window.copied?.includes('暂停')&&!window.copied.includes('Chrome')),'没有复制固定的暂停指令')
  await button('为新会话添加保护').click()
  await button('添加规则').click()
  await panel.getByText(/已添加.*当前账户仍有风险/).waitFor()
  await panel.getByText(/距锁定阈值还差 3 次/).waitFor()
  await page.screenshot({path:'PHASE/account-saved.png'})
  await button('移除保护规则').click()
  await button('确认移除').click()
  await panel.getByText(/已移除/).waitFor()
  const commands=await writes()
  check(commands.length===2&&commands.every(m=>m.confirm===true&&m.revision==='a'.repeat(64)
    &&!m.path&&!m.rule),'写操作未绑定预览或包含路径和文本')
  await page.evaluate(()=>window.result='existing')
  await button('检查规则').click()
  await panel.getByText(/保留原文/).waitFor()
  check(!await button('为新会话添加保护').count()&&!await button('移除保护规则').count(),'已有规则仍允许修改')
  await page.evaluate(()=>window.result='blocked')
  await button('检查规则').click()
  await panel.getByText(/规则已变化/).waitFor()
  await prevent.click()
  await page.evaluate(()=>navigator.clipboard.writeText=async()=>{throw Error('blocked')})
  await copy.click()
  await panel.getByText(/请手动复制/).waitFor()
  await panel.getByText(/请立即暂停当前任务/).waitFor()
  await sample(7,{state:'unknown'})
  await panel.getByText(/无法确认本机账户状态/).waitFor()
  await sample(0)
  await button('提醒与偏好').waitFor()
  await policy.uncheck()
  await sample(9)
  await panel.getByText(/监控已关闭/).waitFor()
  check(!await button('1 条提醒').count(),'关闭后又报告新失败')
  await policy.check()
  await sample(0)
  await button('实时监控').click()
  await button('偏好设置').click()
  await page.getByRole('checkbox',{name:'Windows 通知'}).check()
  await page.keyboard.press('Escape')
  await sample(1)
  await button('收起横幅').click()
  await sample(2)
  check(!await banner.count(),'普通计数变化重复弹窗')
  await sample(8)
  await banner.getByRole('button',{name:/接近锁定/}).waitFor()
  await sample(0,{locked:true})
  await banner.getByRole('button',{name:/已锁定/}).waitFor()
  const notices=await page.evaluate(()=>window.calls.filter(m=>m.action==='notice'))
  check(notices.length===3&&notices.every(m=>m.kind==='account'&&Object.keys(m).length===3),'通知次数或内容不符合要求')
  await page.evaluate(()=>window.reply({showIssues:true}))
  await panel.getByText('Windows 账户已锁定',{exact:true}).waitFor()
  await sample(0)
  await button('提醒与偏好').waitFor()
  await button('实时监控').click()
  await button('打开悬浮窗').click()
  await page.setViewportSize({width:352,height:180})
  await page.locator('.mini').waitFor()
  await sample(7)
  await page.locator('.mini-notice-copy').waitFor()
  await page.locator('.mini-bell').click()
  await page.locator('.alert-item.account').click()
  await page.setViewportSize({width:1366,height:850})
  await panel.getByText(/还差 3 次/).waitFor()
  await sample(0)
  await button('提醒与偏好').waitFor()
  await button('实时监控').click()
  await page.evaluate(()=>window.reply({miniSettings:{miniSize:'small',miniTransparency:0,miniPinned:true}}))
  await button('打开悬浮窗').click()
  await page.setViewportSize({width:184,height:216})
  offline=true
  await page.locator('.lens').getByText('等待重连').waitFor()
  await sample(8)
  const lensTip=page.locator('.lens-notice').getByText('账户风险',{exact:true})
  await lensTip.waitFor()
  check(await lensTip.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'放大镜提醒文字被截断')
  await page.screenshot({path:'PHASE/account-lens.png'})
  await page.locator('.lens-notice button').first().click()
  await page.locator('.alert-item.account').click()
  await page.setViewportSize({width:1366,height:850})
  await panel.locator('.account-advice').filter({hasText:'还差 2 次'}).waitFor()
  return '主窗、仪表盘、断线放大镜、系统通知、锁定与恢复、确认与撤销、键盘、宽窄屏、深浅色通过'
}
