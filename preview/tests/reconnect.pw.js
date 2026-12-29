// Simulate a failure only on this page. Source files and the live service stay online.
async page => {
  const sessions='**/sessions/*'
  let disconnected=false
  let incremental=false, resumed=false, lost=false
  const demo=[
    {key:'1111111111111111', name:'测试 A', rate:54.8, batch:48.1},
    {key:'2222222222222222', name:'测试 B', rate:23.4, batch:19.2},
  ]
  await page.route(sessions,route=>{
    const time=Date.now()/1000
    const rows=demo.map(s=>({...s,at:time,status:'同名',recent:[{at:time,tokens:300,batch:s.batch}],
      requested:'demo',reported:'demo',total:300,finished:false}))
    const base=route.request().headers()['x-monitor-base']
    if(disconnected){
      lost=true
      return route.fulfill({status:503,body:'Test outage'})
    }
    if(lost&&!base) resumed=true
    if(base==='initial'&&route.request().headers()['x-monitor-recent']==='1'){
      incremental=true
      return route.fulfill({json:{time,base,revision:'next',rows:[{...rows[1],rate:31.7,keepRecent:1}],
        order:rows.map(r=>r.key),capturing:true,skipped:0}})
    }
    return route.fulfill({json:{time,rows,revision:'initial',capturing:true,skipped:0}})
  })
  try {
    await page.reload()
    const row=page.getByRole('button',{name:'测试 B',exact:true})
    await row.press('Enter')
    await page.getByRole('heading',{name:'测试 B'}).waitFor()
    if(await row.getAttribute('aria-pressed')!=='true') throw new Error('无法读取会话选中状态')
    await page.locator('.sessions tr[data-selected=true] .speed',{hasText:'31.7'}).waitFor()
    if(!incremental||await page.locator('.sessions tbody tr').count()!==2) throw new Error('增量刷新丢失会话')
    const plot=page.getByRole('slider',{name:'逐批查看输出速度'})
    if(await plot.getAttribute('aria-valuemax')!=='2') throw new Error('追加批次后丢失旧趋势')
    disconnected=true
    await page.getByRole('alert').filter({hasText:'下方数据截至'}).waitFor({timeout:5000})
    if(await page.getByText(/有更新|回包采集中/).count()) throw new Error('旧数据标记未清除')
    if(await page.getByText('等待重连',{exact:true}).count()!==2) throw new Error('未标记所有旧速度')
    if(await page.locator('.sessions .speed').evaluateAll(cells=>cells.some(el=>/\d/.test(el.textContent))))
      throw new Error('断开时列表仍有实时速度')
    if(await page.getByRole('slider',{name:'逐批查看输出速度'}).count()) throw new Error('断开时仍有实时趋势')
    disconnected=false
    await page.getByText('回包采集中').waitFor({timeout:5000})
    if(!resumed) throw new Error('重连没有获取完整数据')
    if(await plot.getAttribute('aria-valuemax')!=='1') throw new Error('重连没有替换旧趋势')
    if(await row.getAttribute('aria-pressed')!=='true') throw new Error('恢复后选中项改变')
    return '键盘选中、趋势追加、断线标记和重连恢复通过'
  } finally {
    await page.unroute(sessions)
    await page.reload()
  }
}
