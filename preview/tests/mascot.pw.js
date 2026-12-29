// Verify the frames actually drawn on the mascot canvas, independent of its label.
async page => {
  await page.addInitScript(()=>{
    const draw=CanvasRenderingContext2D.prototype.drawImage
    CanvasRenderingContext2D.prototype.drawImage=function(image,...args) {
      if(this.canvas.classList.contains('mascot') && args.length===8 && args[2]>220 && args[3]>220) {
        const band=[4,266,539,800,1072].indexOf(args[1])
        if(band>=0) this.canvas.dataset.drawnBand=String(band)
      }
      return draw.call(this,image,...args)
    }
  })
  const sessions='**/sessions/*'
  const sample=(name,n,finished=false)=>({name,key:name,rate:n/60,minute_tokens:n,
    model:'test',requested:'test',reported:'未采集',status:'未采集',finished,recent:[],total:n,at:500})
  let rows=[sample('丙',1940),sample('乙',4546),sample('甲',192)]
  let fail=false
  await page.route(sessions,r=>r.fulfill(fail?{status:503}:{json:{rows,time:502,capturing:false,skipped:0}}))
  const press=name=>page.getByRole('button',{name,exact:true}).click({timeout:3000})
  const checkSource=async (range,value,band)=>{
    const stage=page.locator('.stage')
    await stage.hover()
    const title=await stage.getAttribute('title')
    if(!title?.includes(range)||!title.includes(value+' tok/s')||!title.includes(band)) {
      throw Error('角色的范围、速度或档位有误 '+title)
    }
  }
  const expect=async (value,band)=>{
    await page.waitForFunction(([v,b])=>document.querySelector('.gauge b')?.textContent===v &&
      document.querySelector('.mascot')?.dataset.drawnBand===String(b),[value,band],{timeout:3200})
      .catch(async()=>{throw Error(value+' 应绘制第 '+band+' 档，实际 '+await page.locator('.mascot').getAttribute('data-drawn-band'))})
  }
  try {
    await page.reload()
    await press('丙')
    await expect('111.3',3)
    // Read the actual sprite cell immediately on the same DOM update as the gauge.
    await page.evaluate(()=>{
      window.unsynced=[]
      const dial=document.querySelector('.gauge b')
      window.changes=new MutationObserver(()=>{
        const expected={'32.3':2,'3.2':1,'111.3':3,'32.0':2,'124.0':3,'134.0':3,'250.0':4}[dial.textContent]
        const band=document.querySelector('.mascot').dataset.drawnBand
        if(expected!==undefined&&band!==String(expected)) window.unsynced.push([dial.textContent,band])
      })
      window.changes.observe(dial,{subtree:true,characterData:true,childList:true})
    })
    await press('跟随选中')
    await expect('32.3',2)
    await press('甲')
    await expect('3.2',1)
    await press('全部会话')
    await expect('111.3',3)
    const local=sample('甲',1920)
    const second=tokens=>sample('乙',tokens)
    rows=[local]
    await expect('32.0',2)
    rows=[local,second(5520)]
    await expect('124.0',3)
    const gaps=await page.evaluate(()=>window.unsynced)
    if(gaps.length) throw Error('仪表更新时角色仍是上一档 '+JSON.stringify(gaps))
    await checkSource('全部会话','124.0','狂飙')
    await press('跟随选中')
    await expect('32.0',2)
    await checkSource('当前会话','32.0','加速')
    await press('全部会话')
    await expect('124.0',3)
    rows=[local,second(6120)]
    await expect('134.0',3)
    await checkSource('全部会话','134.0','狂飙')
    rows=[local,second(13079)]
    await expect('250.0',4)
    await checkSource('全部会话','250.0','极限')
    rows=[local,second(0)]
    await expect('32.0',2)
    const late=await page.evaluate(()=>{window.changes.disconnect();return window.unsynced})
    if(late.length) throw Error('本机会话合计切档滞后 '+JSON.stringify(late))
    await press('暂停角色动画')
    const frame=()=>page.locator('.mascot').evaluate(c=>c.toDataURL())
    await page.waitForFunction(()=>!document.querySelector('button[aria-label="暂停角色动画"]'))
    const paused=await frame()
    rows=[sample('甲',192),sample('乙',85000)]
    await page.waitForFunction(()=>document.querySelector('.gauge b').innerText==='1419.9',null,{timeout:3000})
    if(await frame()!==paused) throw Error('暂停期间画面变化')
    await press('播放角色动画')
    await expect('1419.9',4)
    rows=[sample('甲',192,true),sample('乙',6000)]
    await press('近 1 小时')
    await press('甲')
    await expect('103.2',3)
    fail=true
    await page.getByText('已断开 · 重连中').waitFor({timeout:4000})
    const frozen=await frame()
    await page.waitForResponse(r=>r.url().includes('/sessions/'),{timeout:4000})
    if(await frame()!==frozen) throw Error('断线期间画面变化')
    rows=[]
    fail=false
    await expect('—',0)
    return '实测五档绘制、合计与单行切换、选中已结束行、暂停与重连'
  } finally {
    await page.unroute(sessions)
    await page.reload()
  }
}
