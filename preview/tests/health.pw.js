// Synthetic messages only. No native filesystem commands in web tests.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const expect=(ok,why)=>{if(!ok)throw Error(why)}
  const panel=page.locator('.common-issues')
  const dialog=page.getByRole('dialog')
  await page.locator('.records').waitFor()
  expect(!await button('常见问题').count(),'普通网页显示桌面诊断')
  await page.addInitScript(()=>{
    window.chrome??={}
    const host=window.chrome.webview=new EventTarget()
    window.commands=[]
    window.answer=data=>host.dispatchEvent(new MessageEvent('message',{data}))
    const disk={at:1800000000,rows:[
      {key:'database',label:'Codex 数据库和写入日志',size:520*1048576,free:800*1048576,total:1e12,
       growth:350*1048576,risk:true,modified:1799999999,seconds:180},
      {key:'trace',label:'远程桌面跟踪（含 WSLg）',size:120,free:800*1048576,total:1e12,growth:null},
      {key:'staging',label:'插件安装暂存',unavailable:true}
    ]}
    window.disk=disk
    const profile={state:'invalid',revision:'f'.repeat(64),enabled:true,settled:true,message:'第 7 行第 12 列的 TOML 语法有误。',
      versions:[{id:'e'.repeat(32),at:1799999911,observed:true},{id:'d'.repeat(32),at:1799960000}]}
    window.profile=profile
    Object.defineProperty(navigator,'clipboard',{value:{writeText:async t=>{window.copied=t}}})
    host.postMessage=m=>{
      window.commands.push(m)
      if(m.action==='disk.inspect')return window.answer({id:m.id,result:disk})
      if(m.action==='disk.open')return window.answer({id:m.id,result:window.folderGone?
        {error:'目录已变化或无法打开，请点「重新检查」后再试。'}:{opened:true}})
      if(m.action==='config.open')return window.answer({id:m.id,result:window.unreadable?
        {error:'无法打开配置所在文件夹，请检查本机目录权限。'}:{opened:true}})
      if(!m.action.startsWith('config.'))return
      if(m.action==='config.restore'){
        profile.state='valid'
        profile.message='TOML 语法正常。'
        profile.undo=true
        profile.undoAt=1800000100
      }else if(m.action==='config.undo'){
        profile.state='invalid'
        profile.message='文件已还原。'
        profile.undo=false
      }else if(m.action==='config.disable'||m.action==='config.enable'){
        profile.enabled=m.action==='config.enable'
        if(profile.state==='unavailable'&&!profile.enabled)
          return window.answer({id:m.id,result:{state:'stopped',enabled:false}})
      }
      window.answer({id:m.id,result:structuredClone(profile)})
    }
  })
  await page.reload()
  await button('常见问题').waitFor()
  await page.evaluate(()=>window.answer({healthStatus:{disk:window.disk}}))
  await page.getByRole('region',{name:'新提醒'}).getByRole('button',{name:/查看占用/}).click()
  await panel.getByText('占用持续增长',{exact:false}).waitFor()
  await panel.getByText(/目录不可读/).waitFor()
  await button('打开目录 Codex 数据库和写入日志').click()
  const opens=await page.evaluate(()=>window.commands.filter(m=>m.action==='disk.open'))
  expect(opens.length===1&&opens[0].location==='database'&&!opens[0].path,'不能接受自定义路径')
  await panel.getByText('监控磁盘增长',{exact:true}).click()
  await panel.getByText(/自动检查已关闭/).waitFor()
  await button('重新检查').click()
  await page.evaluate(()=>window.answer({healthStatus:{disk:null}}))
  await button('打开目录 Codex 数据库和写入日志').click()
  expect(await page.evaluate(()=>window.commands.filter(m=>m.action==='disk.open').length===2),'手动检查后无法打开目录')
  await page.evaluate(()=>{window.folderGone=true})
  await button('打开目录 Codex 数据库和写入日志').click()
  await panel.getByText(/目录已变化/).waitFor()
  await button('重新检查').click()
  expect(!await panel.getByText(/目录已变化/).count(),'刷新未清除目录错误')
  await panel.getByText('监控磁盘增长',{exact:true}).click()
  // A cached status may appear before the first config.inspect finishes.
  await page.evaluate(()=>{
    window.answer({healthStatus:{config:structuredClone(window.profile)}})
    const watch=new MutationObserver(()=>{
      const action=document.querySelector('#details-config .rule-result button')
      if(!action)return
      window.initialBackupDisabled=action.disabled
      watch.disconnect()
    })
    watch.observe(document.body,{childList:true,subtree:true})
  })
  await button('配置文件').click()
  await button('停止备份').waitFor()
  expect(await page.evaluate(()=>window.initialBackupDisabled),'检查完成前不应允许切换本机备份')
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({colorScheme})
    for(const width of [1366,780,390,320]){
      await page.setViewportSize({width,height:width>900?900:755})
      for(const [key,item] of [['disk','磁盘空间'],['config','配置文件']]){
        if(await button(item).getAttribute('aria-expanded')!=='true')await button(item).click()
        await panel.getByText(key==='disk'?/插件安装暂存/:/第 7 行/).first().waitFor()
        await page.locator('.workspace').evaluate(node=>node.scrollTop=0)
        expect(!await page.evaluate(()=>['nav','header','.workspace','.common-issues','.diagnosis-list'].some(s=>{
          const el=document.querySelector(s)
          return el.scrollWidth>el.clientWidth+1
        })),key+' 溢出 '+width)
        if(width===1366||width===390)await page.screenshot({path:'PHASE/'+key+'-'+colorScheme+width+'.png'})
      }
      const restore=panel.getByRole('button',{name:/^恢复 /}).first()
      await restore.click()
      await dialog.getByText(/配置值已隐藏/).waitFor()
      expect(await button('确认恢复').isDisabled(),'未退出就能确认')
      expect(!await dialog.evaluate(n=>n.scrollWidth>n.clientWidth+1),'确认框横向溢出')
      if(width===390&&colorScheme==='light')await page.screenshot({path:'PHASE/config-dialog.png'})
      await page.keyboard.press('Escape')
      expect(await restore.evaluate(n=>n===document.activeElement),'焦点未回到恢复按钮')
    }
  }
  const writes=()=>page.evaluate(()=>window.commands.filter(m=>/^config\.(enable|disable|restore|undo)$/.test(m.action)))
  expect(!(await writes()).length,'取消后发生写入')
  await panel.getByRole('button',{name:/^恢复 /}).first().click()
  await dialog.getByRole('checkbox').check()
  await button('确认恢复').click()
  await panel.getByText(/已恢复配置/).waitFor()
  await button('撤销恢复').click()
  await dialog.getByRole('checkbox').check()
  await button('确认撤销').click()
  await panel.getByText(/已撤销恢复/).waitFor()
  await button('停止备份').click()
  await dialog.getByRole('button',{name:'停止备份'}).click()
  await button('开启备份').click()
  await dialog.getByRole('button',{name:'开启备份'}).click()
  const ops=await writes()
  expect(ops.length===4&&ops[0].selection==='e'.repeat(32)&&ops.every(o=>o.confirm&&o.revision==='f'.repeat(64)&&!o.path),'操作未绑定到预览')
  await page.evaluate(()=>{
    Object.assign(window.profile,{enabled:false,versions:[],message:'第 7 行第 12 列的 TOML 语法有误。',raw:'SECRET'})
    window.answer({healthStatus:{config:structuredClone(window.profile)}})
  })
  await panel.getByText(/目前没有可恢复版本/).waitFor()
  expect(!await panel.getByText('已开启本机备份。',{exact:true}).count(),'配置已变化仍显示旧操作结果')
  expect(!await button('开启备份').isVisible(),'无备份时先诱导开启备份')
  await page.mouse.move(1,1)
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({colorScheme})
    for(const width of [1366,390,320]){
      await page.setViewportSize({width,height:760})
      await page.locator('.workspace').evaluate(node=>node.scrollTop=0)
      expect(await button('复制错误说明').evaluate(el=>{
        const root=el.closest('.workspace')
        return root.scrollWidth<=root.clientWidth+1&&el.getBoundingClientRect().bottom<=root.getBoundingClientRect().bottom
      }),'无备份操作不可见 '+width)
      if(width!==320)await page.screenshot({path:'PHASE/no-backup-'+colorScheme+width+'.png'})
    }
  }
  await button('复制错误说明').click()
  expect(await page.evaluate(()=>window.copied.includes('config.toml')&&window.copied.includes('第 7 行')&&
    !window.copied.includes('SECRET')&&!window.copied.includes(window.profile.revision)),'错误说明泄露配置或缺少位置')
  await button('打开配置所在文件夹').click()
  expect(await page.evaluate(()=>window.commands.some(m=>m.action==='config.open'&&Object.keys(m).length===2)),'请求应仅指定动作和编号')
  await page.evaluate(()=>{window.unreadable=true;navigator.clipboard.writeText=async()=>{throw Error('blocked')}})
  await button('复制错误说明').click()
  await panel.getByText(/请手动复制/).waitFor()
  await button('打开配置所在文件夹').click()
  await panel.getByText(/无法打开配置所在文件夹/).waitFor()
  await button('重新检查').click()
  await panel.locator('summary').filter({hasText:'预防再次发生'}).click()
  await button('开启备份').click()
  await page.keyboard.press('Escape')
  expect((await writes()).length===4,'无备份时发生写入')
  await page.evaluate(()=>{
    Object.assign(window.profile,{state:'unavailable',enabled:true,revision:'b'.repeat(64),message:'文件超出检查范围。'})
    delete window.profile.versions
    window.answer({healthStatus:{config:structuredClone(window.profile)}})
  })
  await panel.getByText(/文件超出检查范围/).first().waitFor()
  expect(!await panel.getByRole('button',{name:/恢复|撤销/}).count(),'允许写入异常配置')
  await button('停止备份').click()
  await dialog.getByRole('button',{name:'取消'}).click()
  expect((await writes()).length===4,'取消后改变了备份状态')
  await page.screenshot({path:'PHASE/config-unavailable.png'})
  await button('停止备份').click()
  await dialog.getByRole('button',{name:'停止备份'}).click()
  await panel.getByText(/已停止备份/).waitFor()
  expect((await writes()).at(-1).revision==='b'.repeat(64)&&!await button('停止备份').count(),'未使用当前备份确认信息')
  return '磁盘提醒、目录白名单、预览、取消、确认、撤销、备份、键盘和深浅色四种宽度通过'
}
