// Run from the isolated live desktop page, never the user's Codex session.
async page => {
  await page.addInitScript(() => {
    window.tokkiMessages = []
    window.chrome ??= {}
    window.chrome.webview = { postMessage: value => window.tokkiMessages.push(value) }
  })
  await page.reload()
  const tools = page.getByRole('button', {name:'会话工具',exact:true})
  await tools.waitFor({timeout:4000})
  if (!await page.title().then(title=>title.includes('Codex 侦探姬'))) throw Error('窗口标题')
  for (const width of [390,768,1024,1366]) {
    await page.setViewportSize({width,height:830})
    if (await page.evaluate(()=>{
      const h=document.querySelector('header')
      return h.scrollWidth>h.clientWidth+1 || document.documentElement.scrollWidth>innerWidth
    })) throw Error('标题栏溢出 '+width)
  }
  if (await page.evaluate(()=>window.tokkiMessages.length)) throw Error('未经点击发出了指令')
  await tools.click()
  const panel=page.getByRole('dialog',{name:'会话工具'})
  await panel.getByRole('button',{name:/原始明细/}).waitFor({timeout:2500})
  if (await page.evaluate(()=>window.tokkiMessages.length)) throw Error('打开工具面板不应启动其他窗口或命令')
  await page.keyboard.press('Escape')
  await panel.waitFor({state:'detached',timeout:2000})
  return '标题、窄屏、主窗口内的会话工具和默认不采集通过'
}
