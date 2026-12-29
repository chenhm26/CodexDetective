import test from 'node:test'
import assert from 'node:assert/strict'
import {desktopBridge} from '../src/desktop.mjs'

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
