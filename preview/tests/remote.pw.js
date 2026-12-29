// Only current, measured remote output belongs in the live gauge.
async page => {
  const sessions='**/sessions/*'
  const row={key:'a',name:'本机任务',rate:10,minute_tokens:600,finished:false,
    recent:[],total:600,at:100,model:'demo',status:'未采集',reported:'未采集',requested:'demo'}
  const other={...row,key:'b',name:'旧设备任务',device:'旧设备',minute_tokens:6000,rate:100}
  const paired={...other,key:'c',name:'远端测量',origin:'remote-control',device:'远程 A',minute_tokens:5520,rate:92}
  const missing={...paired,key:'d',name:'远端无读数',rate:null,minute_tokens:null,at:null,catalogAt:98,finished:null}
  let rows=[row,other],ssh
  await page.route(sessions,r=>r.fulfill({json:{time:100,skipped:0,rows,ssh,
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
    const selector=page.getByLabel('按设备筛选')
    await selector.selectOption('远程 A')
    await check('92.0')
    rows=[row]
    await check('—')
    if(await selector.inputValue()!=='远程 A') throw Error('临时离线时设备筛选丢失')
    await page.getByText('所选设备在此范围内没有会话').waitFor()
    rows=[row,paired,missing]
    await check('92.0')
    await selector.selectOption('')
    await check('102.0')
    ssh={known:2,enabled:1,online:1,state:'ready',states:['online']}
    const unmatched={...missing,device:'远程 B',sshState:'local'}
    rows=[row,paired,unmatched]
    const status=page.getByRole('button',{name:/未计速.*远程 B/})
    const panel=page.getByRole('dialog',{name:'会话状态'})
    const settings=panel.getByRole('link',{name:'打开 Codex 的 SSH 设置'})
    await status.focus()
    await page.keyboard.press('Enter')
    await panel.getByText(/自动连接/).waitFor()
    if(await settings.count()) throw Error('网页只能显示手动路径')
    await page.keyboard.press('Escape')
    if(!await status.evaluate(el=>el===document.activeElement)) throw Error('关闭指引后未返回未计速按钮')

    await page.addInitScript(()=>{
      window.chrome??={}
      window.sent=[]
      window.chrome.webview=new EventTarget()
      window.chrome.webview.postMessage=value=>window.sent.push(value.action)
    })
    await page.reload()
    await page.locator('.sessions .session-name').filter({hasText:'远端无读数'}).click()
    await page.getByRole('button',{name:'如何添加 SSH 连接'}).click()
    if(await settings.getAttribute('href')!=='codex://settings/connections/ssh'||await settings.getAttribute('target')!=='_blank')
      throw Error('设置链接错误')
    if(await panel.locator('input,textarea').count()) throw Error('指引不应要求凭据')
    // Keep the real app closed. Simulate a desktop with no handler for the settings link.
    await settings.evaluate(link=>link.addEventListener('click',event=>{
      event.preventDefault()
      const failed=new MessageEvent('message',{data:{sshSettingsUnavailable:true}})
      setTimeout(()=>window.chrome.webview.dispatchEvent(failed),0)
    },{once:true}))
    await settings.press('Enter')
    await panel.getByRole('alert').filter({hasText:/手动打开/}).waitFor()
    if(!await panel.getByText(/「设置」.*「连接」.*「SSH」/).count()) throw Error('无法跳转时缺少手动路径')
    rows=[row,paired,{...unmatched,sshState:'online'}]
    await panel.getByText(/无需重新连接/).waitFor()
    if(await settings.count()||await page.locator('.guide-steps').count()) throw Error('连上后仍提示添加')
    rows=[row,paired,{...unmatched,sshState:'online',minute_tokens:600,rate:10,at:100}]
    await check('112.0')
    await panel.getByText('10.0 tok/s',{exact:true}).waitFor()
    await page.keyboard.press('Escape')
    if(await page.evaluate(()=>window.sent.length)) throw Error('查看 SSH 指引不应提交命令')
    if(!await page.locator('.sessions .session-name:focus').count()) throw Error('恢复计速后焦点丢失')
    await page.setViewportSize({width:375,height:780})
    await page.getByRole('button',{name:'紧凑监控'}).click()
    rows=[row,paired,unmatched]
    await status.click()
    await settings.waitFor()
    rows=[row,paired,{...unmatched,sshState:'offline'}]
    await panel.getByRole('status').filter({hasText:/暂时离线.*地址和端口/}).waitFor()
    if(await settings.count()) throw Error('暂时离线不应提示添加新连接')
    await page.keyboard.press('Escape')
    await page.getByRole('button',{name:'紧凑监控'}).click()
    await page.setViewportSize({width:1366,height:850})
    await page.getByRole('button',{name:'统计分析',exact:true}).click()
    await page.getByRole('button',{name:'按会话',exact:true}).waitFor()
    if(await page.getByRole('button',{name:'按设备'}).count()) throw Error('仍有设备统计')
    return '远程实测参与合计，未匹配时提供手动路径与桌面 SSH 设置，连接恢复后自动更新'
  } finally {
    await page.unroute(sessions)
    await page.reload()
  }
}
