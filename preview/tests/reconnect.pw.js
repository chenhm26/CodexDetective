// Simulate a failure only on this page. Source files and the live service stay online.
async page => {
  const sessions='**/sessions/*'
  let disconnected=false
  const demo=[
    {key:'1111111111111111', name:'测试 A', rate:54.8, batch:48.1},
    {key:'2222222222222222', name:'测试 B', rate:23.4, batch:19.2},
  ]
  await page.route(sessions,route=>{
    const time=Date.now()/1000
    const rows=demo.map(s=>({...s,at:time,status:'同名',recent:[{at:time,tokens:300,batch:s.batch}],
      requested:'demo',reported:'demo',total:300,finished:false}))
    return route.fulfill(disconnected?{status:503,body:'Test outage'}:{json:{time,rows,capturing:true,skipped:0}})
  })
  try {
    await page.reload()
    const row=page.getByRole('button',{name:'测试 B',exact:true})
    await row.press('Enter')
    await page.getByRole('heading',{name:'测试 B'}).waitFor()
    if(await row.getAttribute('aria-pressed')!=='true') throw new Error('无法读取会话选中状态')
    disconnected=true
    await page.getByRole('alert').filter({hasText:'下方数据截至'}).waitFor({timeout:5000})
    if(await page.getByText(/有更新|回包采集中/).count()) throw new Error('旧数据标记未清除')
    if(await page.getByText('等待重连',{exact:true}).count()!==2) throw new Error('未标记所有旧速度')
    disconnected=false
    await page.getByText('回包采集中').waitFor({timeout:5000})
    if(await row.getAttribute('aria-pressed')!=='true') throw new Error('恢复后选中项改变')
    return '键盘选中、断线标记和重连保留通过'
  } finally {
    await page.unroute(sessions)
    await page.reload()
  }
}
