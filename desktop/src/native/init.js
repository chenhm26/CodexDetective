(() => {
  'use strict'
  if (window !== window.top || location.href !== '__ORIGIN__') return
  const send = body => window.ipc.postMessage(JSON.stringify({document:'__DOCUMENT__',body}))
  Object.defineProperty(window, 'detectiveHost', {value:Object.freeze({postMessage:send})})
  const command = action => send({id:3,action})
  const drag = 'header,.mini-bar,.mini-reading,.mini-dial,.mini .stage,.cloud-window,.lens,.instrument-face'
  const interactive = 'button,input,label,a,select,textarea,[role=button],.window-controls,.window-resize,.mini-activity'
  function title(e) {
    const enabled=document.querySelector('#root[data-frame]')||e.target.closest('#root[data-platform=macos] .mini')
    return e.button===0 && enabled && e.target.closest(drag) && !e.target.closest(interactive)
  }
  document.addEventListener('pointerdown',e=>{
    if(!e.isPrimary || !title(e)) return
    if(e.target.closest('.mini')){
      // Cancel the hover timer before the OS takes over the mouse.
      e.preventDefault()
      window.dispatchEvent(new MessageEvent('codex-detective',{data:{miniDragging:true}}))
    }
    command('window.drag')
  },true)
  document.addEventListener('dblclick',e=>{
    if(title(e) && !document.querySelector('.mini')) command('window.toggle')
  })
  document.addEventListener('contextmenu',e=>{
    if(!e.target.closest('input,textarea,[contenteditable]') && !String(window.getSelection())) e.preventDefault()
  })
  document.addEventListener('DOMContentLoaded',()=>command('ready'),{once:true})
  if (__CHECKING__) {
    const fault = event => send({id:9,action:'selfcheck',ok:false,
      stage:'js '+String(event.message||event.reason||event.target?.src||'resource').slice(0,88)})
    addEventListener('error',fault,true)
    addEventListener('unhandledrejection',fault)
  }
})()
