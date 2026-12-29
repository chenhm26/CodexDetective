export async function readLocal(path, signal, base) {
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
