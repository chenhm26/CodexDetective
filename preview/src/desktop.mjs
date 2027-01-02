export function versionLabel(flags=document.getElementById('root').dataset) {
  if(flags.version) return flags.version
  if(flags.runtime==='rust') return '版本未知'
  // The previous desktop host has no version field. Never label the web demo as an installed build.
  return flags.desktop==='1' && flags.live==='1' ? '0.2.35' : '预览版'
}

// macOS uses native mouse dragging, but its WebView does not need the GTK/Win32 outline.
export function miniHosts(bridge,frame,rustHost){
  const outline=frame??(rustHost&&bridge?.platform==='linux'?bridge:null)
  const drag=rustHost&&bridge?.platform==='macos'?bridge:outline
  return {outline,drag}
}

// GTK takes over a window drag. WebKitGTK can then miss pointerup and the
// next pointerdown, but it still delivers mousedown for every new press.
export function linuxMiniDrag(freeze,start){
  let press=null,moved=false
  function end(){
    if(!press)return
    press=null
    freeze(false)
  }
  return {
    onMouseDownCapture(e){
      if(e.button!==0)return
      moved=false
      const target=e.target
      if(!target.closest('.mini-bar,.mini-reading,.mini-dial,.mini .stage,.cloud-window,.lens,.instrument-face,[data-mini-surface=solid] .mini-area'))return
      if(target.closest('button,input,label,a,select,textarea,[role=button]')&&
        !target.closest('.instrument-speed,.lens-readout,.cloud-reading,.mini-number'))return
      press={x:e.screenX,y:e.screenY}
      freeze(true)
    },
    onMouseMoveCapture(e){
      if(!press||Math.hypot(e.screenX-press.x,e.screenY-press.y)<4)return
      // Only the native miniDragging notification can now end this drag.
      press=null
      moved=true
      start()
    },
    onMouseUpCapture:end,
    onMouseLeave:end,
    onClickCapture(e){
      if(moved&&e.detail>0){e.preventDefault();e.stopPropagation()}
    }
  }
}

// WebKitGTK can deliver a final trusted move *after* the native window hid.
// Reject it synchronously so the next real move can start a new hover visit.
export function miniPointerVisit(setInside){
  let visible=true
  return {
    show(next){
      visible=next
      if(!visible)setInside(false)
    },
    enter(event){
      if(!visible||event.pointerType==='touch')return false
      setInside(true)
      return true
    }
  }
}

// Only a deliberate dismissal is tied to the current pointer visit.
// Hiding and restoring the native window start a new visit.
export function linuxMenuState(reason,inside){
  return {open:reason==='activate',dismissed:reason==='dismiss'&&inside}
}

// The entire solid X11 card is already clickable. Alpha-shaped windows must
// still wait for the host to include the tools in their input region.
export function miniToolsState(requested,outlineReady,platform,surface){
  const fixedCard=platform==='linux'&&surface==='solid'
  return requested&&(fixedCard||outlineReady)?'shown':'idle'
}

// The native host also verifies the main frame, origin and message fields.
export function desktopBridge(host,flags) {
  if(flags.live!=='1'||flags.desktop!=='1') return null
  const {platform}=flags
  const rust=flags.runtime==='rust'
  if(!rust&&!platform) return host.chrome?.webview??null
  const channel=rust?host.detectiveHost:platform==='linux'?host.codexDetective:
    platform==='macos'?host.webkit?.messageHandlers?.codexDetective:null
  if(!channel) return null
  return {
    platform,
    postMessage(value) { channel.postMessage(rust?value:JSON.stringify(value)) },
    addEventListener(type,listener) {
      if(type==='message') host.addEventListener('codex-detective',listener)
    },
    removeEventListener(type,listener) {
      if(type==='message') host.removeEventListener('codex-detective',listener)
    },
  }
}
