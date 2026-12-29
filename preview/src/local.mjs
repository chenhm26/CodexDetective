export async function readLocal(path, signal) {
  const response=await fetch(path,{
    signal:AbortSignal.any([signal,AbortSignal.timeout(8000)]),
    headers:{'X-Codex-Monitor':'1'},cache:'no-store'
  })
  if(!response.ok) throw new Error('监控数据读取失败 '+response.status)
  return response.json()
}
