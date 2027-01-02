(() => {
  if(window.checkStarted) return
  window.checkStarted=true
  const find=selector=>document.querySelector(selector)
  const step=(stage,ok=true)=>window.detectiveHost.postMessage({id:9,action:'selfcheck',stage,ok})
  const wait=ms=>new Promise(r=>setTimeout(r,ms))
  const painted=selector=>{
    const canvas=find(selector)
    if(!canvas?.width) return false
    const {width,height}=canvas
    const pixels=canvas.getContext('2d').getImageData(0,0,width,height).data
    let filled=0
    for(let i=3;i<pixels.length;i+=124) if(pixels[i]>120) filled++
    return filled*31>width*height*.035
  }
  async function until(name,query,timeout=6500) {
    const deadline=Date.now()+timeout
    while(Date.now()<deadline){
      const value=query()
      if(value) return value
      await wait(70)
    }
    throw new Error(name)
  }
  const click=async selector=>{
    const button=await until(selector,()=>{const b=find(selector);return b&&!b.disabled&&b})
    button.click()
    await wait(120)
  }
  async function subscription(){
    const tab=n=>click('[aria-label="订阅视图"] button:nth-of-type('+n+')')
    const waiting=()=>find('.quota-view .notice')?.textContent.includes('尚未收到套餐回报')
    await until('local usage without quota',()=>waiting()&&find('.current-month .token-total'))
    await tab(2)
    await until('weeks without quota',()=>waiting()&&find('.weekly-usage'))
    await tab(3)
    await until('model sample without quota',()=>waiting()&&find('.usage-profile'))
    await tab(1)
    await until('monthly usage',()=>waiting()&&find('.current-month'))
    step('awaiting quota')
    // Allow one history sync (5 s) followed by a page refresh (3 s).
    await until('late quota',()=>find('.quota-meters .meter-value')?.textContent.includes('77%'),11000)
    await tab(2)
    await until('weekly quota',()=>find('.quota-meters')&&find('.current-week'))
    await tab(3)
    await until('model sample with quota',()=>find('.quota-meters')&&find('.usage-profile'))
    await click('.subscription .back')
    await until('return to live',()=>find('.instrument'))
  }
  async function diagnostics(){
    const show=id=>click('.issue-toggle[aria-describedby="status-'+id+'"]')
    await click('.common-issues .run-checks')
    await until('diagnostics snapshot',()=>find('.checks-status')?.textContent.includes('上次检查'))
    await show('history')
    await click('#details-history .inline-operation')
    await until('rollouts',()=>find('#details-history [role=status]')?.textContent.includes('1 份记录'))
    await show('disk')
    await until('disk sizes',()=>find('#details-disk .storage-measures')?.textContent.includes('磁盘剩余'))
    step('diagnostics history and disk')
    await show('config')
    await click('#details-config .rule-result button')
    const started=performance.now()
    step('backup confirmation')
    await click('dialog.config-confirm button.primary')
    await until('encrypted backup',()=>find('#details-config .storage-list')?.textContent.includes('与当前配置相同'))
    step('backup visible after '+Math.round(performance.now()-started)+' ms')
    await click('#details-config .rule-result button')
    await click('dialog.config-confirm button.primary')
    await until('stop backup',()=>find('#details-config .rule-result')?.textContent.includes('本机备份未开启'))
    step('diagnostics encrypted backup')
    await show('mcp')
    await click('#details-mcp summary')
    for(const op of ['停用','恢复']){
      await click('#details-mcp button[aria-label="'+op+' sample"]')
      await click('dialog.change-confirm button.primary')
    }
    await until('service undo',()=>find('#details-mcp button[aria-label="停用 sample"]'))
    step('diagnostics service pause and undo')
    if(find('#root').dataset.platform==='linux'){
      await show('compact')
      await click('#details-compact .migrate-hook')
      const commands=Array.from(document.querySelectorAll('dialog.change-confirm code'),c=>c.textContent)
      if(commands.length!==2||!commands[0].includes('tokki.py')||!commands[1].endsWith(' --detective-compact')) throw new Error('upgrade paths')
      await click('dialog.change-confirm .secondary')
      await click('#details-compact .migrate-hook')
      await click('dialog.change-confirm button.primary')
      await until('hook migrated',()=>find('#details-compact')?.textContent.includes('已配置，请在 Codex'))
      step('linux confirmed legacy hook upgrade')
    }
  }
  const split=find('#root').dataset.platform==='linux'
  async function checkMini(){
    await until('mini size',()=>find('.mini .restore')&&innerWidth<=400)
    step('standard '+innerWidth+'x'+innerHeight)
    const kinds=['small','cloud','tech','dial','standard']
    const selectors=['[data-lens]','[data-cloud]','[data-instrument=tech]','[data-instrument=dial]',':not([data-instrument],[data-cloud],[data-lens])']
    for(let i=0;i<kinds.length;i++){
      const previousWidth=innerWidth
      await click('.mini .mini-style')
      await click('.style-options button:nth-child('+((i+1)%5+1)+')')
      await until(kinds[i],()=>innerWidth!==previousWidth&&find('.mini'+selectors[i]+' .restore')&&!find('.style-options'))
      if(kinds[i]==='cloud'){
        await until('cloud art',()=>painted('.cloud-layers canvas'))
        const gap=find('.cloud-unit').getBoundingClientRect().left-find('.cloud-digits').getBoundingClientRect().right
        if(gap<1) throw new Error('cloud gap '+gap.toFixed(1))
      }
      if(kinds[i]==='tech'){
        const width=innerWidth,height=innerHeight
        await click('.mini .mini-active')
        await until('activity panel',()=>split?window.checkListOpen===true:find('.mini-activity-list')&&innerWidth>width)
        const face=find('.mini-area').getBoundingClientRect()
        const list=split?null:find('.mini-activity-list').getBoundingClientRect()
        if(Math.abs(face.width-width)>1||Math.abs(face.height-height)>1||
          (list&&list.right>face.left&&list.left<face.right))throw new Error('activity overlaps reading')
        step('activity expanded')
        window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))
        await until('activity collapsed',()=>(split?window.checkListOpen===false:!find('.mini-activity-list'))&&innerWidth===width&&innerHeight===height)
        if(split)step('activity collapsed')
      }
      step(kinds[i]+' '+innerWidth+'x'+innerHeight)
      await wait(100)
    }
    await click('.mini .restore')
  }
  async function run(){
    if(split&&find('#root').dataset.compact==='true')return checkMini()
    await until('live',()=>find('footer')?.textContent.includes('上次更新') &&
      find('.sessions .session-name[aria-label="窗口验收"]') &&
      find('.dial')?.getAttribute('aria-label')?.includes('100.0 tok/s'))
    step('live 100.0')
    const image=await until('icon',()=>find('header img')?.complete&&find('header img').naturalWidth)
    await until('art',()=>painted('.stage canvas'))
    await wait(260)
    step('icon '+image)
    await wait(200)
    for(const name of ['请求明细','异常记录','统计分析','订阅额度','常见问题','实时监控']){
      await click('nav button[aria-label="'+name+'"]')
      await until(name,()=>find('.page-heading')?.textContent===name)
      if(name==='请求明细') await until('history row',()=>find('td.output')&&document.body.textContent.includes('selfcheck-model'))
      if(name==='订阅额度') await subscription()
      if(name==='常见问题') await diagnostics()
      step('page '+name)
    }
    await click('.mini-button')
    if(split)await until('mini returned',()=>window.miniReturned,20000)
    else await checkMini()
    await until('main size',()=>innerWidth>=720&&find('.instrument'))
    await click('.capture-entry')
    await until('guide',()=>find('.capture-guide'))
    await click('.tool-close')
    await click('.desktop-tools')
    await click('.software-update button')
    await until('offline updater',()=>find('.software-update [role=status]')?.textContent.includes('暂无适用'))
    if(!find('.software-update')?.textContent.includes(find('#root').dataset.version)) throw new Error('version')
    step('update offline')
    await click('.pin-tool')
    await until('pin',()=>find('.pin-tool[aria-pressed=true]'))
    await click('.tool-choice')
    await until('record fields',()=>find('.raw-fields')?.textContent.includes('selfcheck-response'))
    step('records')
    step('done')
  }
  run().catch(error=>step(('failed '+error.message+' '+innerWidth+'x'+innerHeight+' '+(find('.page-heading')?.textContent||'')+
    ' '+(find('.dial')?.getAttribute('aria-label')||'')+' '+(find('footer')?.textContent||'')).slice(0,105),false))
})()
