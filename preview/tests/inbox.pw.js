// Three otherwise identical completion messages must be distinguishable and independently actionable.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const rows=['报表系统','文档中心','账号服务','其他'].map((project,i)=>({project,name:i===3?'还在运行':'检查订单同步',
    key:String(i+1).padStart(16,'0'),rate:45-i,at:99,startedAt:90,finished:false,recent:[]}))
  let time=100
  await page.route('**/sessions/*',r=>r.fulfill({json:{rows,time}}))
  const alert=page.locator('.alert-item.done')
  const search=page.getByRole('searchbox',{name:'搜索提醒'})
  try{
    await page.setViewportSize({width:900,height:640})
    await page.reload()
    await page.locator('.sessions .favorite').nth(1).click()
    await page.getByRole('searchbox').fill('其他')
    time++
    for(const row of rows.slice(0,3)) Object.assign(row,{finished:true,outcome:'complete',endedAt:time})
    await button('3 条提醒').click()
    for(const row of rows.slice(0,3))
      if(await alert.filter({hasText:row.project}).count()!==1)throw Error('无法辨别同名提醒所属的项目')
    const before=await search.boundingBox()
    await search.fill('文档')
    if(Math.abs((await search.boundingBox()).y-before.y)>1)throw Error('输入时提醒搜索框移位')
    if(await alert.count()!==1||await button('清除记录').count()||await button('全部已读').count())
      throw Error('筛选结果含无关消息或可全局清除记录')
    await button('标为已读').click()
    await alert.getByText('已读',{exact:true}).waitFor()
    await search.fill('')
    await page.getByText('2 条未读',{exact:true}).waitFor()
    await button('只看收藏提醒').click()
    await button('提醒设置').click()
    await button('提醒记录').click()
    if(await alert.count()!==1||!(await alert.innerText()).includes('文档中心'))throw Error('收藏提醒不符合预期')
    await search.fill('账号')
    await page.getByText('没有匹配的提醒').waitFor()
    await button('重置筛选').click()
    await page.setViewportSize({width:320,height:650})
    if(await alert.count()!==3||await page.locator('dialog').evaluate(el=>el.scrollWidth>el.clientWidth+1))
      throw Error('窄屏恢复全部提醒失败')
    await alert.filter({hasText:'账号服务'}).click()
    await page.locator('tr[data-selected=true] .project-name',{hasText:'账号服务'}).waitFor()
    await button('返回原筛选').click()
    if(await page.getByRole('searchbox').inputValue()!=='其他')throw Error('提醒搜索改变了主窗的搜索词')
    await button('1 条提醒').click()
    if(await search.inputValue()!=='')throw Error('重新打开仍然隐藏其他提醒')
    await button('全部已读').click()
    if(await alert.count()!==3)throw Error('批量已读删除了记录')
    return '区分同名提醒、按项目和收藏过滤、仅匹配项已读、窄屏定位及原筛选恢复'
  }finally{
    await page.unroute('**/sessions/*')
  }
}
