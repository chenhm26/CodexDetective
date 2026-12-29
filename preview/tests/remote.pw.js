// Only current, measured remote output belongs in the live gauge.
async page => {
  const sessions='**/sessions/*'
  const row={key:'a',name:'本机任务',rate:10,minute_tokens:600,finished:false,
    recent:[],total:600,at:100,model:'demo',status:'未采集',reported:'未采集',requested:'demo'}
  const other={...row,key:'b',name:'旧设备任务',device:'旧设备',minute_tokens:6000,rate:100}
  const paired={...other,key:'c',name:'远端测量',origin:'remote-control',device:'远程 A',minute_tokens:5520,rate:92}
  const missing={...paired,key:'d',name:'远端无读数',rate:null,minute_tokens:null,at:null,catalogAt:98,finished:null}
  let rows=[row,other]
  await page.route(sessions,r=>r.fulfill({json:{time:100,skipped:0,rows,
    remote:{count:1,devices:[{name:'旧设备',linked:1}],folders:[]}}}))
  try {
    await page.reload()
    await page.getByRole('button',{name:'全部会话',exact:true}).click()
    await page.waitForFunction(()=>document.querySelector('.gauge b')?.textContent==='10.0')
    if(await page.getByText(/远程用量|旧设备任务|仅目录|远程会话/).count()) throw Error('仍有远程入口或会话')
    rows=[row,other,paired,missing]
    const check=async value=>page.waitForFunction(value=>document.querySelector('.gauge b')?.textContent===value,
      value,{timeout:4000})
    await check('102.0')
    if(await page.locator('.sessions tr[data-remote]').count()!==2) throw Error('远程会话数量错误')
    await page.locator('.sessions button').filter({hasText:'远端无读数'}).click()
    await page.getByRole('button',{name:'跟随选中',exact:true}).click()
    await check('—')
    await page.locator('.no-remote-speed').waitFor()
    await page.locator('.sessions button').filter({hasText:'远端测量'}).click()
    await check('92.0')
    await page.getByRole('button',{name:'全部会话',exact:true}).click()
    await check('102.0')
    await page.getByRole('button',{name:'统计分析',exact:true}).click()
    await page.getByRole('button',{name:'按会话',exact:true}).waitFor()
    if(await page.getByRole('button',{name:'按设备'}).count()) throw Error('仍有设备统计')
    return '远程实测参与合计，缺失和旧快照不计速，可进入统计页查看会话汇总'
  } finally {
    await page.unroute(sessions)
    await page.reload()
  }
}
