// The same task must survive row removal, mini restore, missing data and a new turn.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  await page.addInitScript(()=>{
    const host=new EventTarget()
    host.postMessage=m=>{
      if(m.action==='compact') host.dispatchEvent(new MessageEvent('message',{data:{id:m.id,result:m.enabled}}))
    }
    window.chrome??={}
    window.chrome.webview=host
  })
  const a={key:'a'.repeat(16),name:'修复重连后订单导入页面的导出问题 · Windows 端',
    rate:57.5,at:99,minute_tokens:3450,startedAt:80,finished:false,recent:[]}
  const b={...a,key:'b'.repeat(16),name:'任务乙',rate:26.6,minute_tokens:1596}
  let rows=[a,b],time=100
  await page.route('**/sessions/*',r=>r.fulfill({json:{rows,time}}))
  const check=async value=>page.waitForFunction(([name,value])=>
    document.querySelector('.current h2')?.textContent===name&&
    document.querySelector('.dial b')?.textContent===value,[a.name,value])
  try{
    await page.reload()
    await button('跟随选中').click()
    await check('57.5')
    await button('打开悬浮窗').click()
    await page.setViewportSize({width:352,height:181})
    await page.locator('.mini-scope').waitFor()
    const end=page.locator('.task-name span').last()
    if(await end.innerText()!=='Windows 端'||await end.evaluate(e=>e.scrollWidth>e.clientWidth))
      throw Error('悬浮窗没有保留标题末尾')
    rows=[{...a,finished:true,outcome:'aborted',endedAt:++time},b]
    await page.getByText('已中止',{exact:true}).waitFor()
    await page.locator('.mini').hover()
    await button('返回主窗口').click()
    await page.setViewportSize({width:900,height:640})
    await check('57.5')
    await button('跟随下一条').waitFor()
    rows=[b]
    await check('—')
    rows=[{...a,rate:3.2,minute_tokens:192,startedAt:++time},b]
    await check('3.2')
    rows=[{...rows[0],finished:true,outcome:'complete',endedAt:++time},b]
    await button('跟随下一条').click()
    await page.waitForFunction(()=>document.querySelector('.dial b')?.textContent==='26.6')
    return '长标题、悬浮窗中止与恢复、离开范围不显示旧速度、新一轮与主动换行'
  }finally{
    await page.unroute('**/sessions/*')
  }
}
