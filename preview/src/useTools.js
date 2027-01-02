import { useEffect, useRef, useState } from 'react'
import { isRemote } from './sessions.mjs'

function releaseRecords(bridge,sequence,key,snapshot) {
  if(!snapshot) return
  try {bridge.postMessage({id:++sequence.current,action:'records.close',key,snapshot})}
  catch(error) {console.error('无法释放原始明细',error)}
}

// The WebView sends only a fixed action, an opaque session key and explicit choices.
// The host selects paths itself. The read-only HTTP preview has no desktop bridge.
export function useTools(bridge,table,target) {
  const localRows=table.rows.filter(row=>!isRemote(row))
  const [view,setView] = useState(null)
  const [session,setSession] = useState(null)
  const [pinned,setPinned] = useState(()=>document.getElementById('root').dataset.pinned==='true')
  const [compact,setCompact] = useState(()=>document.getElementById('root').dataset.compact==='true')
  const [maximized,setMaximized] = useState(false)
  const [hidden,setHidden] = useState(false)
  const [update,setUpdate] = useState({})
  const [updateOpen,setUpdateOpen] = useState(false)
  const [phase,setPhase] = useState('idle')
  const [records,setRecords] = useState(null)
  const [billingError,setBillingError] = useState('')
  const [quotaError,setQuotaError] = useState(false)
  const [feedback,setFeedback] = useState(null)
  const [lastProbe,setLastProbe] = useState(null)
  const [busy,setBusy] = useState('')
  const [captureBusy,setCaptureBusy] = useState('')
  const pending=useRef(null)
  // Waiting for Codex must remain cancellable even during a long independent test.
  const capturePending=useRef(null)
  const sequence=useRef(Date.now())

  useEffect(()=>{
    if(!bridge?.addEventListener) return
    function receive({data}) {
      if(typeof data?.windowHidden==='boolean'){setHidden(data.windowHidden);return}
      if(typeof data?.windowMaximized==='boolean'){setMaximized(data.windowMaximized);return}
      if(typeof data?.windowCompact==='boolean'){setCompact(data.windowCompact);return}
      if(data?.windowError){setFeedback({error:data.windowError});return}
      if(data?.showAlerts) {setCompact(false);return}
      if(data?.showUpdate) {setCompact(false);setUpdateOpen(true);return}
      if(data?.update) {setUpdate(data.update);return}
      if(data?.phase) {setPhase(data.phase);return}
      if(capturePending.current && data?.id===capturePending.current.id){
        capturePending.current=null
        setCaptureBusy('')
        if(data.error) setFeedback({error:data.error})
        else setPhase(data.result)
        return
      }
      if(!pending.current || data?.id!==pending.current.id) return
      const {action,fields,closed}=pending.current
      pending.current=null
      setBusy('')
      if(closed){
        // A read or export can finish after the panel has closed.
        releaseRecords(bridge,sequence,fields.key,data.result?.snapshot??closed.snapshot)
        return
      }
      if(action.startsWith('update.')){
        if(data.error) setUpdate(old=>({...old,error:data.error}))
        return
      }
      if(action==='billing.day'){
        setBillingError(data.error||'')
        return
      }
      if(action==='quota.refresh'){
        setQuotaError(!!data.error)
        return
      }
      if(action==='probe'){
        setLastProbe({key:fields.key,model:fields.model,text:data.result,error:data.error})
        return
      }
      if(data.error) {setFeedback({error:data.error});return}
      const value=data.result
      if(value==null) return
      switch(action){
        case 'pin': setPinned(value);break
        case 'compact': setCompact(value);break
        case 'records': setRecords(value);break
        case 'export': setFeedback({text:'已导出 '+value+' 条记录'});break
        case 'import': setFeedback({imported:value});break
      }
    }
    bridge.addEventListener('message',receive)
    return ()=>bridge.removeEventListener('message',receive)
  },[bridge])

  function send(action,fields={}) {
    const capture=action.startsWith('capture.')
    const request=capture?capturePending:pending
    const mark=capture?setCaptureBusy:setBusy
    if(!bridge || request.current) return
    const id=++sequence.current
    request.current={id,action,fields}
    setFeedback(null)
    if(action.startsWith('update.')) setUpdate(old=>({...old,error:null}))
    if(action==='billing.day') setBillingError('')
    if(action==='quota.refresh') setQuotaError(false)
    mark(action)
    try {bridge.postMessage({id,action,...fields})}
    catch {
      request.current=null
      mark('')
      if(action==='billing.day') setBillingError('无法连接桌面工具')
      else if(action==='quota.refresh') setQuotaError(true)
      else if(action.startsWith('update.')) setUpdate(old=>({...old,error:'无法连接桌面工具，请重试。'}))
      else setFeedback({error:'暂时无法连接桌面工具，请重新打开侦探姬。'})
    }
  }
  function open(next) {
    if(view==='records'){
      if(pending.current) pending.current.closed={snapshot:records?.snapshot}
      else releaseRecords(bridge,sequence,session.key,records?.snapshot)
    }
    if(!view && next){
      const key=target?.key??table.selected?.key
      setSession(localRows.find(s=>s.key===key)??null)
    }
    setRecords(null)
    setFeedback(null)
    setView(next)
    if(next==='records') send('records',{key:session.key,page:1,differences:false,snapshot:null})
  }
  const probe=lastProbe && lastProbe.key===session?.key && lastProbe.model===session?.model ? lastProbe : null
  const active=!!table.capturing && !table.failed
  const updateVersion=update.state==='ready'?update.version:null
  // Show the prompt once. Never replace another dialog or expand the floating window.
  const prompted=useRef(null)
  useEffect(()=>{
    if(!updateVersion||prompted.current===updateVersion) return
    prompted.current=updateVersion
    if(!compact&&!document.querySelector('dialog[open]')) setUpdateOpen(true)
  },[updateVersion,compact])
  return {view,open,session,setSession,rows:localRows,pinned,compact,maximized,hidden,update,phase,active,
    updateVersion,updateOpen,setUpdateOpen,
    probe,clearProbe:()=>setLastProbe(null),records,feedback,busy:view==='capture'?captureBusy:busy,send,
    quotaCheck:bridge&&table.quotaCheck,quotaError,
    billingError,desktop:!!bridge,mac:bridge?.platform==='macos',linux:bridge?.platform==='linux',
    disconnected:!!table.failed,loading:table.time==null&&!table.failed}
}
