// Run against an isolated live page. The session values here are synthetic.
async page => {
  const path = '**/sessions/*'
  let offline = false
  const sample = (name,minute_tokens,finished=false) => ({
    name, key:minute_tokens.toString(16).padStart(16,'0'), minute_tokens, rate:Number((minute_tokens/60).toFixed(1)),
    finished, model:name, requested:name, reported:'未采集', status:'未采集',
    recent:[{at:100,batch:9,tokens:90}], batch:9, total:1000, at:100,
  })
  let rows = [sample('任务甲',192),sample('任务乙',4546),sample('任务丙',1940),sample('已完成',600,true)]
  const button = name => page.getByRole('button',{name,exact:true})
  const expect = async value => {
    await page.waitForFunction(text => document.querySelector('.gauge b')?.textContent===text,value,{timeout:4000})
  }
  await page.route(path,route=>route.fulfill(offline ? {status:503} :
    {json:{time:110,rows,skipped:0,capturing:false}}))
  try {
    await page.reload()
    await page.locator('.sessions .speed').first().waitFor({timeout:4000})
    if(!await button('全部会话').count()) throw Error('仪表缺少全部会话入口')
    await expect('111.3')
    await button('任务丙').click()
    await expect('111.3')
    if(await page.locator('.current h2').innerText()!=='任务丙' ||
      await page.locator('.model-row b').first().innerText()!=='任务丙') throw Error('合计模式的会话选择未生效')
    await button('跟随选中').press('Enter')
    await expect('32.3')
    await button('任务甲').click()
    await expect('3.2')
    await button('请求明细').click()
    if(await page.locator('.gauge').count()) throw Error('明细页不应有仪表')
    await button('实时监控').click()
    await expect('3.2')
    await button('全部会话').click()
    await button('近 1 小时').click()
    await expect('121.3')
    await button('近 24 小时').click()
    await expect('121.3')
    await button('进行中').click()
    await expect('111.3')
    await button('暂停角色动画').click()
    rows = Array.from({length:6},(_,i)=>({...sample('小任务'+i,2),key:String(i).padStart(16,'0')}))
    await expect('0.2')
    offline = true
    await page.getByText('已断开 · 重连中').waitFor({timeout:4500})
    await expect('—')
    offline = false
    rows = [sample('空闲',0)]
    await expect('0.0')
    rows = []
    await page.getByText('暂无进行中的会话').waitFor({timeout:4000})
    await expect('—')
    rows = [sample('高速甲',36012),sample('高速乙',48000)]
    await expect('1400.2')
    if(!await page.locator('.gauge').getByText('量程 1600',{exact:true}).count()) throw Error('缺少实际量程')
    for(const width of [320,390,621,768,1024,1366,1689]){
      await page.setViewportSize({width,height:width===1024?600:844})
      const ok=await page.locator('.gauge').evaluate(g=>{
        const parent=g.closest('.instrument').getBoundingClientRect()
        const {right}=g.getBoundingClientRect()
        return [...g.querySelectorAll('b,small,button')].every(e=>{
          const r=e.getBoundingClientRect()
          return r.left>=parent.left-1 && r.right<=right+1 && r.bottom<=parent.bottom+1 &&
            r.top>=parent.top-1 && e.scrollWidth<=e.clientWidth+1
        })
      })
      if(!ok) throw Error('仪表溢出 '+width)
    }
    return '合计、单行、筛选、切页、精度、暂停、断线、空闲和七档宽度通过'
  } finally {
    await page.unroute(path)
    await page.reload()
  }
}
