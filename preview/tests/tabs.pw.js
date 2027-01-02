// 从实时监控页运行 playwright-cli run-code --filename=tests/tabs.pw.js
async page => {
  const show = name => page.getByRole('button', {name, exact: true}).click()
  const panel = page.getByRole('region', {name:'选中会话'})
  const session = await panel.getByRole('heading').innerText()
  const motion = page.getByRole('button', {name:/角色动画/})
  const paused = await motion.getAttribute('aria-label') === '播放角色动画'
  if (!paused) await show('暂停角色动画')
  const controls = () => page.locator('header button:visible').evaluateAll(buttons =>
    buttons.map(button => button.getAttribute('aria-label')).join('/'))
  const expected = await controls()
  for (const name of ['请求明细','异常记录','统计分析','订阅额度']) {
    await show(name)
    if (await panel.count() || await page.locator('canvas').count()) {
      throw new Error(name + ' 仍显示仪表或角色')
    }
    if (await controls() !== expected) throw Error(name + ' 顶栏操作改变，当前为 ' + await controls())
    if (['请求明细','异常记录'].includes(name) && session !== '暂无会话' && !await page.locator('.toolbar').getByText(session, {exact:true}).count()) {
      throw new Error(name + ' 缺少会话名')
    }
    const nav = await page.getByRole('navigation').boundingBox()
    const bar = await page.locator('.toolbar').boundingBox()
    const top = nav.height > nav.width ? nav.y : nav.y + nav.height
    if (Math.abs(bar.y - top) > 2) throw new Error(name + ' 上方留有空白')
  }
  await show('播放角色动画')
  await show('预览悬浮窗')
  await page.getByRole('dialog',{name:'悬浮窗预览'}).waitFor()
  await page.keyboard.press('Escape')
  await show('暂停角色动画')
  await show('实时监控')
  if (await controls() !== expected) throw Error('从订阅额度返回后，暂停状态未保留')
  if (await panel.getByRole('heading').innerText() !== session) throw new Error('选中的会话已改变')
  await page.waitForFunction(() => {
    const c = document.querySelector('canvas.mascot')
    return c && c.getContext('2d').getImageData(0,0,c.width,c.height).data.some(x => x > 0)
  }, null, {timeout:3000})
  if (!paused) await show('播放角色动画')
  return '五页布局、返回会话和暂停画面检查通过'
}
