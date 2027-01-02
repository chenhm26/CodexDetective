import test from 'node:test'
import assert from 'node:assert/strict'
import {desktopBridge,linuxMiniDrag,linuxMenuState,miniHosts,miniPointerVisit,miniToolsState,versionLabel} from '../src/desktop.mjs'
import {readNative,saveReport} from '../src/local.mjs'

test('Linux 独立小窗让原生外形和拖动共用宿主',()=>{
  const bridge={platform:'linux'}
  assert.deepEqual(miniHosts(bridge,null,{}),{outline:bridge,drag:bridge})
})
test('Mac 单独监听原生拖动，透明显隐不等待外形确认',()=>{
  const bridge={platform:'macos'}
  assert.deepEqual(miniHosts(bridge,null,{}),{outline:null,drag:bridge})
})
test('Windows 自绘窗口继续使用现有边框通道',()=>{
  const frame={}
  assert.deepEqual(miniHosts({platform:'windows'},frame,{}),{outline:frame,drag:frame})
})
test('旧宿主和离线预览不会切换到原生小窗处理',()=>{
  for(const bridge of [null,{platform:'linux'},{platform:'macos'}])
    assert.deepEqual(miniHosts(bridge,null,undefined),{outline:null,drag:null})
})

test('Linux 实色卡片已有完整点击区，即使未获轮廓确认，悬停也须显示工具',()=>{
  assert.equal(miniToolsState(true,false,'linux','solid'),'shown')
})
test('窗口轮廓未确认时，透明悬浮窗不能提前显示不可点击的工具',()=>{
  for(const platform of ['linux','macos',undefined]){
    assert.equal(miniToolsState(true,false,platform,undefined),'idle')
    assert.equal(miniToolsState(true,true,platform,undefined),'shown')
  }
  assert.equal(miniToolsState(true,false,'windows','solid'),'idle')
})
test('操作结束时实色卡片仍收起工具，不因轮廓确认改变拖动时冻结的状态',()=>{
  for(const ready of [true,false]){
    assert.equal(miniToolsState(false,ready,'linux','solid'),'idle')
    assert.equal(miniToolsState(true,ready,'linux','solid'),'shown')
  }
})

test('Linux 原生窗口隐藏后不保留本次指针访问的收起状态',()=>{
  assert.deepEqual(linuxMenuState('window',true),{open:false,dismissed:false})
})
test('Linux 关闭面板时指针仍在小窗内，进入新一次悬停之前不展开',()=>{
  assert.deepEqual(linuxMenuState('dismiss',true),{open:false,dismissed:true})
})
test('Linux 指针已离开时收起不会压制下一次移入',()=>{
  assert.deepEqual(linuxMenuState('dismiss',false),{open:false,dismissed:false})
})
test('Linux 主动点击或按键可直接解除收起状态并展开',()=>{
  assert.deepEqual(linuxMenuState('activate',true),{open:true,dismissed:false})
})

test('隐藏后补送的移动不能占用重新显示后的第一次悬停',()=>{
  const events=[]
  const pointer=miniPointerVisit(value=>events.push(value))
  const mouse={pointerType:'mouse'}
  for(let i=0;i<2;i++){
    pointer.enter(mouse)
    pointer.show(false)
    pointer.enter(mouse)
    pointer.show(true)
    pointer.enter(mouse)
  }
  assert.deepEqual(events,[true,false,true,true,false,true])
})
test('隐藏时既不响应进入也不响应连续移动，重新显示不自动展开',()=>{
  const events=[]
  const pointer=miniPointerVisit(value=>events.push(value))
  pointer.show(false)
  for(const pointerType of ['mouse','pen','mouse'])pointer.enter({pointerType})
  pointer.show(true)
  assert.deepEqual(events,[false])
})
test('没有原生显隐消息的窗口照常响应鼠标与笔输入',()=>{
  const events=[]
  const pointer=miniPointerVisit(value=>events.push(value))
  for(const pointerType of ['mouse','pen'])pointer.enter({pointerType})
  assert.deepEqual(events,[true,true])
})
test('恢复显示后触摸仍依赖明确点击，不触发鼠标悬停',()=>{
  const events=[]
  const pointer=miniPointerVisit(value=>events.push(value))
  pointer.show(false)
  pointer.show(true)
  pointer.enter({pointerType:'touch'})
  assert.deepEqual(events,[false])
})

function linuxPointer(control='instrument-speed'){
  const moves=[]
  const handlers=linuxMiniDrag(active=>moves.push(active),()=>moves.push('native'))
  const target={closest:selector=>selector.split(',').some(s=>s==='button'||s==='.'+control||s==='.instrument-face')?target:null}
  const event={button:0,screenX:80,screenY:50,target,detail:1,
    preventDefault(){moves.push('blocked')},stopPropagation(){}}
  handlers.onMouseDownCapture(event)
  return {handlers,event,moves}
}

test('Linux 按住速度拖动只请求一次系统移动，释放不打开换任务',()=>{
  for(const name of ['instrument-speed','cloud-reading','lens-readout','mini-number']){
    const {handlers,event,moves}=linuxPointer(name)
    handlers.onMouseMoveCapture({...event,screenX:71})
    handlers.onMouseMoveCapture({...event,screenX:62})
    handlers.onMouseUpCapture(event)
    handlers.onClickCapture(event)
    assert.deepEqual(moves,[true,'native','blocked'])
  }
})

test('Linux 单击速度允许轻微抖动，点击活动和工具按钮不发起拖动',()=>{
  const {handlers,event,moves}=linuxPointer()
  handlers.onMouseMoveCapture({...event,screenX:82})
  handlers.onMouseUpCapture(event)
  handlers.onClickCapture(event)
  assert.deepEqual(moves,[true,false])
  for(const control of ['mini-active','restore','mini-style','mini-close']){
    assert.deepEqual(linuxPointer(control).moves,[])
  }
})

test('WebKitGTK 拖动后会丢失 pointerup 和下次 pointerdown，下一次拖动和点击仍然有效',()=>{
  const {handlers,event,moves}=linuxPointer()
  handlers.onMouseMoveCapture({...event,screenX:60})
  handlers.onMouseDownCapture(event)
  handlers.onMouseMoveCapture({...event,screenY:41})
  handlers.onMouseDownCapture(event)
  handlers.onMouseUpCapture(event)
  handlers.onClickCapture(event)
  assert.deepEqual(moves,[true,'native',true,'native',true,false])
})

test('Linux 按下后从边缘直接移出，松开再移入不应开始拖动',()=>{
  const {handlers,event,moves}=linuxPointer()
  handlers.onMouseLeave(event)
  handlers.onMouseMoveCapture({...event,screenX:42})
  assert.deepEqual(moves,[true,false])
})

test('Linux 实色底板的留白能拖动，透明桌面和活动列表不扩大命中区',()=>{
  for(const [surface,expected] of [['[data-mini-surface=solid] .mini-area',[true,'native']],['.mini-area',[]],['.activity-anchor',[]]]){
    const moves=[]
    const handlers=linuxMiniDrag(active=>moves.push(active),()=>moves.push('native'))
    const target={closest:selector=>selector.split(',').includes(surface)?target:null}
    handlers.onMouseDownCapture({target,button:0,screenX:20,screenY:18})
    handlers.onMouseMoveCapture({screenX:30,screenY:24})
    assert.deepEqual(moves,expected)
  }
})

test('窗口使用宿主版本，离线演示和缺少版本的新版窗口不显示旧客户端版本',()=>{
  const desktop={desktop:'1',live:'1'}
  assert.equal(versionLabel({...desktop,runtime:'rust',version:'1.2.3'}),'1.2.3')
  assert.equal(versionLabel({...desktop,runtime:'rust'}),'版本未知')
  assert.equal(versionLabel({}),'预览版')
  assert.equal(versionLabel(desktop),'0.2.35')
})

test('脱敏报表按字节传给原生保存窗口，不从页面接收保存路径',async()=>{
  const host=new EventTarget()
  const file='\ufeff"会话数","12"'
  host.detectiveHost={postMessage:({id,action,format,encoded,...others})=>{
    assert.equal(action,'report.save')
    assert.deepEqual(others,{})
    assert.equal(format,'csv')
    assert.equal(Buffer.from(encoded,'base64').toString('utf8'),file)
    host.dispatchEvent(new MessageEvent('codex-data',{data:{id,result:true}}))
  }}
  assert.equal(await saveReport(host,file,'csv',new AbortController().signal),true)
})

test('Rust 窗口只用主文档注入的通道，缺失时不借用旧宿主',()=>{
  const flags={desktop:'1',live:'1',runtime:'rust'}
  const host=new EventTarget()
  host.chrome={webview:{}}
  assert.equal(desktopBridge(host,flags),null)
  const sent=[]
  host.detectiveHost={postMessage:value=>sent.push(value)}
  const bridge=desktopBridge(host,flags)
  bridge.postMessage({id:5,action:'pin',enabled:false})
  assert.deepEqual(sent,[{id:5,action:'pin',enabled:false}])
  assert.equal(bridge.platform,undefined)
  assert.equal(desktopBridge(host,{...flags,platform:'macos'}).platform,'macos')
})

test('Rust 数据请求按编号匹配，取消后丢弃迟到的答复',async()=>{
  const host=new EventTarget()
  const sent=[]
  host.detectiveHost={postMessage:value=>sent.push(value)}
  const controller=new AbortController()
  const a=readNative(host,'/sessions/1',controller.signal,'a'.repeat(32))
  const b=readNative(host,'/history?view=calls',new AbortController().signal)
  controller.abort()
  await assert.rejects(a,{name:'AbortError'})
  assert.equal(sent[0].base,'a'.repeat(32))
  assert.equal(sent[1].base,null)
  for(const {id,path} of sent) host.dispatchEvent(new MessageEvent('codex-data',{data:{id,result:path}}))
  assert.equal(await b,'/history?view=calls')
})

test('普通网页和离线预览不能调用桌面工具',()=>{
  const host={chrome:{webview:{}},webkit:{messageHandlers:{codexDetective:{}}}}
  for(const flags of [{},{live:'1'},{desktop:'1'},{platform:'macos',live:'1'}])
    assert.equal(desktopBridge(host,flags),null)
})

test('Windows 继续使用 WebView2，Mac 宿主缺失时不冒用其他桥接',()=>{
  const host={chrome:{webview:{}}}
  const flags={live:'1',desktop:'1'}
  assert.equal(desktopBridge(host,flags),host.chrome.webview)
  assert.equal(desktopBridge(host,{...flags,platform:'macos'}),null)
})

test('Mac 只向指定 WebKit 通道发送 JSON，回复可订阅和取消',()=>{
  const host=new EventTarget()
  const sent=[]
  host.webkit={messageHandlers:{codexDetective:{postMessage:value=>sent.push(value)}}}
  const bridge=desktopBridge(host,{live:'1',desktop:'1',platform:'macos'})
  assert.equal(bridge.platform,'macos')
  const request={id:5,action:'compact',enabled:true}
  bridge.postMessage(request)
  assert.deepEqual(sent,[JSON.stringify(request)])
  const seen=[]
  const listen=e=>seen.push(e.data)
  bridge.addEventListener('message',listen)
  const event=new MessageEvent('codex-detective',{data:{id:5,result:true}})
  host.dispatchEvent(event)
  bridge.removeEventListener('message',listen)
  host.dispatchEvent(event)
  assert.deepEqual(seen,[{id:5,result:true}])
})

test('Linux 只接受独立窗口在主文档注入的通道',()=>{
  const flags={live:'1',desktop:'1',platform:'linux'}
  const host={chrome:{webview:{}},webkit:{messageHandlers:{codexDetective:{}}}}
  assert.equal(desktopBridge(host,flags),null)
  const sent=[]
  host.codexDetective={postMessage:value=>sent.push(value)}
  const bridge=desktopBridge(host,flags)
  assert.equal(bridge.platform,'linux')
  bridge.postMessage({id:8,action:'update.restart',confirm:true})
  assert.deepEqual(sent,[JSON.stringify({id:8,action:'update.restart',confirm:true})])
  assert.equal(desktopBridge(host,{...flags,desktop:'0'}),null)
})
