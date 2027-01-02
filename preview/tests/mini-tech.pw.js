// The compact readout uses the same snapshot and selected task as the main view.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const check=(ok,why)=>{if(!ok)throw Error(why)}
  const errors=[]
  page.on('pageerror',e=>errors.push(e.message))
  await page.addInitScript(()=>{
    const host=new EventTarget()
    window.reply=data=>host.dispatchEvent(new MessageEvent('message',{data}))
    window.outlines=[]
    window.chrome??={}
    window.chrome.webview=host
    host.postMessage=m=>{
      if(m.action==='window.outline'){
        window.outlines.push(m.mask)
        if(m.mask)window.reply({miniOutline:m.id})
      }
      if(m.action==='preferences')window.saved=m.value
      if(m.action==='compact')window.reply({id:m.id,result:m.enabled})
    }
  })
  const task={name:'修复长标题截断和重连问题 · Windows 端',key:'a'.repeat(16),
    rate:57.5,minute_tokens:3450,startedAt:490,at:596,finished:false,recent:[]}
  const other={...task,name:'整理测试记录',key:'b'.repeat(16),rate:39.9,minute_tokens:2394}
  let rows=[task,other],failed=false
  let meter={plan:'pro',minutes:10080,used:36,at:600}
  await page.route('**/sessions/*',r=>failed?r.fulfill({status:503,json:{}}):r.fulfill({json:{time:600,rows,meter}}))
  await page.emulateMedia({colorScheme:'light',reducedMotion:'reduce'})
  await page.reload()
  await button('整理测试记录').waitFor()
  await button('偏好设置').click()
  const options=page.getByRole('group',{name:'悬浮窗样式'})
  check(await options.getByRole('button').count()===5,'偏好设置缺少新样式')
  for(const width of [320,390,1160]){
    await page.setViewportSize({width,height:760})
    check(await options.evaluate(el=>[el.parentNode,el,...el.querySelectorAll('button,button span')].every(n=>n.scrollWidth<=n.clientWidth+1)),
      '偏好设置文字被截断 '+width)
  }
  await button('状态条').click()
  check(await page.evaluate(()=>window.saved.miniSize==='tech'),'没有保存状态条')
  await page.keyboard.press('Escape')
  await button('打开悬浮窗').click()
  const root=page.locator('main.mini'),number=root.locator('.instrument-speed'),quota=root.locator('.instrument-quota')
  const fits=async()=>{
    const failed=await root.evaluate(el=>{
      const nodes=[...el.querySelectorAll('button,.instrument-quota,.instrument-bars')]
      const outside=nodes.filter(n=>{
        const b=n.getBoundingClientRect()
        return b.x<-.5||b.y<-.5||b.right>innerWidth+.5||b.bottom>innerHeight+.5
          ||n.scrollWidth>n.clientWidth+1||n.scrollHeight>n.clientHeight+1
      })
      const collide=nodes.filter((a,i)=>nodes.slice(i+1).some(b=>{
        if(a.contains(b)||b.contains(a))return false
        const A=a.getBoundingClientRect(),B=b.getBoundingClientRect()
        return A.right>B.left+.5&&B.right>A.left+.5&&A.top<B.bottom-.5&&B.top<A.bottom-.5
      }))
      return [...outside,...collide].map(n=>n.className+' '+n.innerText+' '+[n.clientWidth,n.scrollWidth,n.clientHeight,n.scrollHeight])
    })
    check(!failed.length,'溢出或重叠 '+JSON.stringify(page.viewportSize())+' '+failed.join('/'))
  }
  const read=async value=>number.getByText(value,{exact:true}).waitFor({timeout:4000})
  const open=async label=>{
    await root.hover()
    await button('切换风格').click()
    check(!await page.evaluate(()=>window.outlines.at(-1)),'风格面板仍有裁切')
    await button(label).click()
  }
  for(const [style,label,sizes] of [
    ['tech','状态条',[[280,116],[410,176],[240,150],[240,104]]],
    ['dial','圆形仪表',[[224,212],[336,318],[320,200],[200,190]]]
  ]){
    if(style==='dial')await open(label)
    for(const [width,height] of sizes){
      await page.setViewportSize({width,height})
      await read('97.4')
      await quota.getByText('64%').waitFor()
      await root.hover()
      await fits()
      const safe=await root.evaluate(el=>{
        const body=el.querySelector('.instrument-window').getBoundingClientRect()
        const rows=atob(window.outlines.at(-1))
        function hit(x,y){
          const i=Math.floor((y-body.y)*240/body.height)*4,v=(x-body.x)*240/body.width
          return [i,i+2].some(k=>rows.charCodeAt(k)<=v&&v<rows.charCodeAt(k+1))
        }
        const nodes=document.querySelectorAll('.instrument-tools button,.window-resize span')
        for(let i=110;i<148;i++)if(!hit(body.x+body.width/2,body.y+(i+.5)*body.height/240))return false
        return nodes.length===13&&[...nodes].every(n=>{
          const r=n.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2
          if(!n.contains(document.elementFromPoint(x,y)))return false
          for(let j=0;j<=10;j++){
            if(!hit(x+(body.x+body.width/2-x)*j/10,y+(body.y+body.height/2-y)*j/10))return false
          }
          return true
        })
      })
      check(safe,'点击轮廓或缩放热区断开 '+label+' '+width)
      await button('切换风格').click()
      check(await button(label).getAttribute('aria-pressed')==='true','当前样式未选中')
      await fits()
      await page.keyboard.press('Escape')
      check(await button('切换风格').evaluate(el=>el===document.activeElement),'风格切换丢失焦点')
    }
    if(style==='tech'){
      check(await root.locator('.instrument-bars i').count()===7,'缺少速度波形')
      const peak=async()=>root.locator('.instrument-bars i').nth(3).evaluate(n=>n.getBoundingClientRect().height)
      const before=await peak()
      task.rate=260.1
      task.minute_tokens=15606
      await read('300.0')
      check(await peak()>before,'速度变快后波形没有升高')
      task.rate=57.5
      task.minute_tokens=3450
      await read('97.4')
      await button('悬浮窗始终置顶').click()
      check(await page.evaluate(()=>window.saved.miniPinned===false),'图钉没有关闭')
    }else{
      check(await button('悬浮窗始终置顶').getAttribute('aria-pressed')==='false','置顶状态没有保留')
      check(await root.locator('.instrument-ticks [data-lit]').count()===33,'刻度未按周余量点亮')
    }
  }
  await button('换任务').click()
  await page.getByRole('button',{name:/跟随 .*Windows 端/}).click()
  await read('57.5')
  check(await root.locator('.instrument-ticks [data-lit]').count()===33,'切换任务后额度刻度跟着速度变化')
  check((await button('换任务').getAttribute('title')).includes('Windows 端'),'未保留任务信息')
  await root.hover()
  await button('查看提醒与设置').click()
  await root.getByText('暂无待查看的提醒').waitFor()
  await page.keyboard.press('Escape')
  check(await button('查看提醒与设置').evaluate(el=>el===document.activeElement),'提醒返回失焦')
  await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'})
  task.rate=12345.6
  task.minute_tokens=740736
  meter={...meter,minutes:300,used:91.5}
  await root.getByText('额度偏低',{exact:true}).waitFor()
  await read('12345.6')
  await quota.getByText('8.5%').waitFor()
  await fits()
  await button('收起悬浮窗提示').click()
  await open('状态条')
  await page.setViewportSize({width:240,height:104})
  await read('12345.6')
  await fits()
  meter={...meter,used:100}
  await quota.getByText('0%',{exact:true}).waitFor()
  meter={...meter,expired:true,used:1.3}
  await quota.getByText(/上次/).waitFor()
  await fits()
  await open('圆形仪表')
  await page.setViewportSize({width:200,height:190})
  check(!await root.locator('.instrument-ticks [data-lit]').count(),'过期额度仍显示实时刻度')
  await fits()
  failed=true
  await quota.getByText('已断开').waitFor()
  check((await number.innerText()).includes('—'),'断线后沿用旧速度')
  failed=false
  rows=[other]
  meter=null
  await quota.getByText('暂无额度').waitFor()
  check((await number.innerText()).includes('—'),'跟随的任务消失后显示了其他读数')
  await button('换任务').click()
  await button('全部会话').click()
  await read('39.9')
  await page.evaluate(()=>window.reply({update:{state:'ready',version:'1.2.5'}}))
  await button('查看新版本 1.2.5').click({trial:true})
  await open('状态条')
  await page.setViewportSize({width:240,height:104})
  await button('查看新版本 1.2.5').click({trial:true})
  await root.hover()
  await button('返回主窗口').click()
  await root.waitFor({state:'detached'})
  check(!await page.evaluate(()=>window.outlines.at(-1)),'主窗口仍被裁切')
  check(!errors.length,errors.join(' / '))
  return '状态条和圆形仪表的偏好、缩放、热区、焦点、跟随、余量、低额提醒和断线重连'
}
