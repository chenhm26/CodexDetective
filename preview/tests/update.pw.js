// Run with the synthetic desktop fixture. No real update check or file dialog.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const panel=page.getByRole('dialog',{name:'会话工具'})
  const reply=data=>page.evaluate(value=>window.reply(value),data)
  const last=()=>page.evaluate(()=>window.calls.at(-1))
  const has=text=>panel.getByText(text,{exact:false}).first().waitFor()
  if(await button('会话工具').count())throw Error('网页不应显示桌面更新入口')
  await page.addInitScript(()=>{
    const host=new EventTarget()
    window.calls=[]
    window.reply=data=>host.dispatchEvent(new MessageEvent('message',{data}))
    host.postMessage=m=>window.calls.push(m)
    window.chrome??={}
    window.chrome.webview=host
  })
  await page.reload()
  await button('会话工具').click()
  await button('检查更新').click()
  const check=await last()
  if(check.action!=='update.check'||Object.keys(check).length!==2)throw Error('检查请求包含多余字段')
  await reply({update:{state:'checking'}})
  await reply({id:check.id,result:null})
  await has('正在检查')
  for(const [state,label] of [['current','已是最新版'],['unpublished','暂无公开版本'],
      ['unavailable','暂无适用的安装包'],['failed','检查失败']]){
    await reply({update:{state}})
    await has(label)
  }
  await button('重试').click()
  await reply({id:(await last()).id,result:null})
  await reply({update:{state:'available',version:'1.2.3',actions:['update.save','update.zip']}})
  await has('发现新版本 1.2.3')
  if(await button('下载 DMG').count())throw Error('Windows 出现 Mac 选项')
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({colorScheme,reducedMotion:'reduce'})
    for(const width of [1366,780,390,320]){
      await page.setViewportSize({width,height:670})
      if(await panel.evaluate(d=>d.scrollWidth>d.clientWidth+1||document.documentElement.scrollWidth>innerWidth+1||
        [...d.querySelectorAll('button')].some(b=>b.getBoundingClientRect().right>d.getBoundingClientRect().right+1)))
        throw Error('更新区溢出 '+width)
    }
  }
  await button('下载安装包').click()
  const install=await last()
  if(install.action!=='update.save')throw Error('错误的下载操作')
  await reply({id:install.id,result:null})
  await button('下载免安装版').click()
  const zip=await last()
  if(zip.action!=='update.zip')throw Error('未请求 ZIP')
  await reply({updateProgress:52})
  await has('52%')
  await reply({id:zip.id,error:'校验失败，原文件未变更。'})
  await has('原文件未变更')
  await button('下载免安装版').click()
  await reply({id:(await last()).id,result:'1.2.3'})
  await has('解压到新目录')
  await page.keyboard.press('Escape')
  await button('会话工具').click()
  await has('解压到新目录')
  await reply({update:{state:'available',version:'1.2.4',actions:['update.dmg']}})
  await button('下载 DMG').click()
  if((await last()).action!=='update.dmg')throw Error('未请求 DMG')
  await reply({id:(await last()).id,result:'1.2.4'})
  await has('应用程序')
  await page.keyboard.press('Escape')
  await page.setViewportSize({width:1366,height:850})
  await button('偏好设置').click()
  const pref=page.getByLabel('启动时检查更新',{exact:true})
  if(!await pref.isChecked())throw Error('未启用默认检查')
  await pref.uncheck()
  if((await last()).value.autoCheck!==false)throw Error('关闭更新未保存')
  return '检查、重试、取消、各平台选择、校验、进度、偏好与宽窄屏均通过'
}
