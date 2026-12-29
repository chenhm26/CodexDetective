// A normal browser can read the instructions. It cannot start a desktop action.
async page => {
  const button=name=>page.getByRole('button',{name,exact:true})
  const sessions='**/sessions/*'
  const rows=[{key:'a'.repeat(16),name:'网页演示',model:'demo',requested:'demo',reported:'未采集',
    rate:5,at:100,total:300,recent:[],status:'未采集'}]
  await page.route(sessions,r=>r.fulfill({json:{time:101,rows,capturing:false,skipped:0}}))
  try {
    await page.reload()
    await button('回包采集指引').click({timeout:3000})
    const panel=page.getByRole('dialog',{name:'回包采集'})
    await panel.getByText(/网页仅展示教程/).waitFor({timeout:2000})
    if(await page.locator('.desktop-tools').count() || await button('确认开启采集').count())
      throw Error('网页不应提供桌面指令')
    await button('知道了').click()
    await button('回包采集未开启').click()
    await panel.waitFor({timeout:2000})
    await page.keyboard.press('Escape')
    await button('如何采集').click()
    await panel.waitFor({timeout:2000})
    await button('关闭').click()
    return '网页三个入口都只展示说明'
  } finally {
    await page.unroute(sessions)
    await page.reload()
  }
}
