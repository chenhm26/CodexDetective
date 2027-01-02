let sequence=0

export function readNative(host,path,signal,base) {
  return requestNative(host,{action:'local.read',path,base:base??null},signal,8000)
}

export function saveReport(host,file,format,signal) {
  const bytes=typeof file==='string'?new TextEncoder().encode(file):file
  if(!['csv','xlsx'].includes(format)||bytes.length>6*1024*1024) throw new Error('无法导出此报表')
  let text=''
  for(let i=0;i<bytes.length;i+=16384) text+=String.fromCharCode(...bytes.subarray(i,i+16384))
  return requestNative(host,{action:'report.save',format,encoded:btoa(text)},signal,300000)
}

function requestNative(host,fields,signal,wait) {
  return new Promise((resolve,reject)=>{
    if(signal.aborted) return reject(signal.reason)
    const id=++sequence
    const timeout=setTimeout(()=>finish(reject,new Error('操作超时')),wait)
    function finish(done,value) {
      clearTimeout(timeout)
      signal.removeEventListener('abort',cancel)
      host.removeEventListener('codex-data',receive)
      done(value)
    }
    function cancel() {finish(reject,signal.reason)}
    function receive({data}) {
      if(data?.id!==id) return
      if(data.error) finish(reject,new Error(data.error))
      else finish(resolve,data.result)
    }
    host.addEventListener('codex-data',receive)
    signal.addEventListener('abort',cancel,{once:true})
    try {host.detectiveHost.postMessage({id,...fields})}
    catch(error) {finish(reject,error)}
  })
}

export async function readLocal(path, signal, base) {
  if(typeof document!=='undefined'&&document.getElementById('root')?.dataset.runtime==='rust')
    return readNative(window,path,signal,base)
  const headers={'X-Codex-Monitor':'1'}
  if(base){
    headers['X-Monitor-Base']=base
    headers['X-Monitor-Recent']='1'
  }
  const response=await fetch(path,{
    signal:AbortSignal.any([signal,AbortSignal.timeout(8000)]),
    headers,cache:'no-store'
  })
  if(!response.ok) throw new Error('监控数据读取失败 '+response.status)
  return response.json()
}

function restoreTrend(previous, row) {
  if(!('keepRecent' in row)) return row
  const {keepRecent,recent,...current}=row
  const old=previous?.recent
  if(!Array.isArray(old)||!Number.isInteger(keepRecent)||keepRecent<1||keepRecent>old.length
    ||!Array.isArray(recent)||keepRecent+recent.length>30) throw new Error('会话趋势数据不完整')
  return {...current,recent:old.slice(-keepRecent).concat(recent)}
}

export function mergeSessions(previous, snapshot) {
  if(!snapshot.base) return snapshot
  const {base,order,rows,...current}=snapshot
  if(base!==previous?.revision) throw new Error('实时会话版本不一致')
  if(new Set(order).size!==order.length) throw new Error('实时会话顺序重复')
  const byKey=new Map(previous.rows.map(row=>[row.key,row]))
  for(const row of rows) byKey.set(row.key,restoreTrend(byKey.get(row.key),row))
  current.rows=order.map(key=>byKey.get(key))
  if(current.rows.some(row=>!row)) throw new Error('实时会话数据不完整')
  return current
}
