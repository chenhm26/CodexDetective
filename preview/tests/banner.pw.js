// A new notification must stay outside the rows, then retire without marking an event as read.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const rows=Array.from({length:12},(_,i)=>({key:String(i+1).padStart(16,'0'),name:'工作 '+(i+1),rate:25-i,
    at:100,startedAt:10,finished:false,recent:[]}))
  let time=101
  const finish=i=>Object.assign(rows[i],{finished:true,outcome:'complete',endedAt:++time})
  await page.route('**/sessions/*',r=>r.fulfill({json:{time,rows}}))
  const banner=page.getByRole('region',{name:'新提醒'})
  try{
    await page.setViewportSize({width:900,height:640})
    await page.reload()
    await button('工作 1').waitFor()
    finish(0)
    await banner.waitFor()
    const rect=await page.locator('.scroll').boundingBox(),notice=await banner.boundingBox()
    if(notice.y<rect.y+rect.height-1||notice.y+notice.height>640)throw Error('横幅覆盖会话或超出视野')
    await button('收起横幅').click()
    await banner.waitFor({state:'hidden'})
    await button('1 条提醒').waitFor()
    finish(1)
    await banner.getByRole('button',{name:/查看提醒.*工作 2/}).click()
    await button('工作 2').waitFor()
    await button('返回原筛选').click()
    await page.mouse.move(1,1)
    await button('工作 3').waitFor()
    finish(2)
    await banner.waitFor()
    await banner.waitFor({state:'hidden',timeout:9500})
    await button('2 条提醒').waitFor()
    return '单条定位、收起保留未读、列表无遮挡与 7 秒自动消失'
  }finally{
    await page.unroute('**/sessions/*')
  }
}
