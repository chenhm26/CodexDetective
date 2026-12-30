import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowLeft, ChevronLeft, ChevronRight, Copy } from 'lucide-react'
import { Dialog } from './Dialog.jsx'
import { Segments } from './Controls.jsx'
import { Audit } from './Instrument.jsx'
import { readLocal } from './local.mjs'
import { clock, count, formatSpeed, sessionLabel } from './sessions.mjs'
import { coverage, dayLabel, demoHistory, describeChecks, diagnostic, findings, historyParams, historyWindow, issueCount, issueKinds } from './history.mjs'
import { demoQuota } from './quota.mjs'
import { demoPeriods } from './subscription.mjs'
import { Fee } from './Fee.jsx'
import { Insights, ExportReport } from './Insights.jsx'
import { SpeedDigits } from './MotionUI.jsx'
import './history.css'

const ranges = [['1','近 1 小时'],['24','近 24 小时'],['168','近 7 天'],['360','近 15 天'],['custom','自定义日期']]
const categories = [['matched','同名'],['diff','有差异'],['missing','未采集'],['unknown','无法核对']]

function timestamp(time) {
  return dayLabel(new Date(time*1000)).slice(5)+' '+clock(time)
}

export function useHistory(live, params, onState, fixed=false, refreshAt) {
  const query = params && new URLSearchParams(params).toString()
  const [result, setResult] = useState({})
  useEffect(()=>{
    if(!query) return
    const controller = new AbortController()
    const {signal} = controller
    let timer
    async function load() {
      let data
      try {
        if(live) {
          data = await readLocal('/history?'+query,signal)
        } else {
          data = ['months','weeks'].includes(params.view)?demoPeriods(params):demoHistory(params)
          if(params.view==='quota') data.quota=demoQuota(data)
        }
        if(signal.aborted) return
        setResult({query,data,project:params.project,failed:data.error})
        onState?.(data.error?'error':data.ready&&!data.refreshing?'ready':'sync')
      } catch(error) {
        if(signal.aborted) return
        console.error(error)
        setResult(prev=>({query,data:prev.query===query?prev.data:null,project:params.project,failed:true}))
        onState?.('error')
      }
      if(!live || signal.aborted || (fixed && data?.ready && !data.refreshing && !data.error)) return
      const wait = data && !data.ready ? 900 : params.view==='choices'&&data?.ready&&!data.refreshing ? 30000 : 3000
      timer=setTimeout(load,wait)
    }
    load()
    return ()=>{ controller.abort(); clearTimeout(timer) }
  },[query,live,onState,fixed,refreshAt])
  return {data:query===result.query?result.data:null,failed:query===result.query&&result.failed,
    previous:result.project===params?.project?result.data:null,query}
}

export function Period({range,change,live}) {
  const today = live ? new Date() : new Date(2026,11,21)
  const earliest = new Date(today)
  earliest.setDate(earliest.getDate()-14)
  return <div className="period">
    <select aria-label="统计时段" value={range.hours} onChange={e=>change({...range,hours:e.target.value})}>
      {ranges.map(([h,label])=><option key={h} value={h}>{label}</option>)}
    </select>
    {range.hours==='custom' && <div className="dates">
      <input aria-label="开始日期" type="date" min={dayLabel(earliest)} max={dayLabel(today)}
        value={range.from} onChange={e=>change({...range,from:e.target.value})}/>
      <span>至</span>
      <input aria-label="结束日期" type="date" min={dayLabel(earliest)} max={dayLabel(today)}
        value={range.to} onChange={e=>change({...range,to:e.target.value})}/>
    </div>}
  </div>
}

function Metrics({total:t}) {
  return <dl className="metrics">
    <div><dt>回报批数</dt><dd>{count(t.count)}</dd></div>
    <div><dt>累计输出 <small>tokens</small></dt><dd>{t.count?count(t.tokens):'—'}</dd></div>
    <div><dt>API 等值 <small>非扣款</small></dt><dd><Fee row={t} compact/></dd>
      {t.priced<t.count&&<small className="warning">{count(t.count-t.priced)} 批未计价</small>}</div>
    <div title={'按 '+t.timed+' 个有计时的批次取算术平均'}><dt>平均速度 <small>tok/s</small></dt>
      <dd className="good">{Number.isFinite(t.avg)?<SpeedDigits rate={t.avg}/>:formatSpeed(t.avg)}</dd></div>
    <div><dt>峰值速度 <small>tok/s</small></dt><dd>{formatSpeed(t.peak)}</dd></div>
    <div title="同名和有差异的批次占全部批次的比例"><dt>核对覆盖率</dt><dd>{coverage(t)}</dd></div>
  </dl>
}

function TableHead({labels}) {
  return <thead><tr>{labels.map(label=><th key={label} scope="col">{label}</th>)}</tr></thead>
}

function Stats({data,view,open}) {
  if(!data.filtered) return <div className="empty">所选时段暂无回报</div>
  if(view==='models') return <table className="distribution">
    <TableHead labels={['请求模型','回包模型','回报批数','批次占比','输出 / API 等值']}/>
    <tbody>{data.models.map(row=>{
      const fraction = row.count/data.total.count
      return <tr key={row.requested+'|'+row.reported}>
        <td data-label="请求" title={row.requested}>{row.requested}</td>
        <td data-label="回包" title={row.reported}>{row.reported}</td>
        <td data-label="批次">{count(row.count)}</td>
        <td><div className="share"><progress aria-label={row.requested+' 批次占比'} value={fraction} max="1"/>
          {(100*fraction).toFixed(1)}%</div></td>
        <td data-label="输出 / API 等值" className="with-cost">{count(row.tokens)}<Fee row={row}/></td>
      </tr>
    })}</tbody>
  </table>
  const projects=view==='projects'
  return <table className={projects?'summary projects':'summary'}>
    <TableHead labels={[projects?'项目':'会话','批次','输出 / API 等值','均速 tok/s','峰值 tok/s','同名','有差异','未采集','无法核对','末批时间']}/>
    <tbody>{data[view].map(row=><tr key={row.key} onClick={()=>open(row)}>
      <td>{projects?<button data-project={row.key} className="session-name" title={row.name+' · 查看项目会话'}>
        <span>{row.name}</span>
        <small>{count(row.sessionCount)} 个会话 <ChevronRight aria-hidden="true"/></small>
      </button>:<button title={sessionLabel(row)+' · 查看请求明细'} className="session-name">
        {sessionLabel(row)}</button>}</td>
      <td data-label="批次">{count(row.count)}</td>
      <td data-label="输出/估值" className="with-cost">{count(row.tokens)}<Fee row={row}/></td>
      <td data-label="均速" className="speed">{formatSpeed(row.avg)}</td>
      <td data-label="峰值">{formatSpeed(row.peak)}</td>
      <td data-label="同名">{count(row.matched)}</td>
      <td data-label="有差异" className={row.diff?'warning':''}>{count(row.diff)}</td>
      <td data-label="未采集">{count(row.missing)}</td><td data-label="无法核对">{count(row.unknown)}</td>
      <td>{timestamp(row.at)}</td>
    </tr>)}</tbody>
  </table>
}

function ModelName({value,other}){
  if(!value||!other||value===other) return value||'—'
  let start=0,end=value.length
  while(start<end&&value[start]===other[start]) start++
  while(end>start&&other.length-(value.length-end)>start&&value[end-1]===other.at(end-value.length-1)) end--
  return <>{value.slice(0,start)}<mark>{value.slice(start,end)}</mark>{value.slice(end)}</>
}

function Evidence({call,close}) {
  const [message,setMessage]=useState('')
  const summary=diagnostic(call)
  const [label,reason]=findings[call.category]??findings.unknown
  async function copy(){
    try{
      await navigator.clipboard.writeText(summary)
      setMessage('已复制脱敏摘要')
    }catch{
      setMessage('未能访问剪贴板，请选中上方摘要手动复制。')
    }
  }
  return <Dialog title={'本批依据 · '+label} close={close} variant="evidence-panel">
    <p>{reason}</p>
    <dl>{[['回报时间',timestamp(call.at)],['当时选择',call.selected],['请求模型',call.requested],
      ['回包模型',call.reported],['回包依据',call.source]].map(([key,value])=>
      <div key={key}><dt>{key}</dt><dd>{call.category==='diff'&&['请求模型','回包模型'].includes(key)?
        <ModelName value={value} other={key==='请求模型'?call.reported:call.requested}/>:value||'—'}</dd></div>)}</dl>
    <h3>脱敏摘要预览</h3>
    <pre tabIndex={0}>{summary}</pre>
    <p role="status">{message}</p>
    <div className="tool-actions"><button className="primary" onClick={copy}><Copy/>复制脱敏摘要</button></div>
  </Dialog>
}

function Calls({data,all,open,inspect}) {
  const names = new Map(data.sessions.map(s=>[s.key,s]))
  const labels = ['回报时间','本批速度 tok/s','输出 / API 估值','当时选择','请求模型','回包模型','核对结果','回包依据']
  if(all) labels.unshift('会话')
  return <table className={'history-calls'+(all?' multiple':'')}>
    <TableHead labels={labels}/>
    <tbody>{data.items.map((s,i)=>{
      const session=names.get(s.key)
      return <tr key={s.key+'-'+s.at+'-'+i} onClick={()=>inspect(s)}>
        {all && <td><button title={sessionLabel(session)+' · 只看此会话'} className="session-name" onClick={e=>{e.stopPropagation();open(session)}}>
          {sessionLabel(session)}</button></td>}
        <td className="stamp">{timestamp(s.at)}</td><td className="speed">{formatSpeed(s.batch)}<small> tok/s</small></td>
        <td data-label="输出 / API 估值" className="output with-cost">{count(s.tokens)}<Fee row={s}/></td>
        <td data-label="当时选择" className="chosen" title={s.selected}>{s.selected}</td>
        <td data-label="请求模型" className="request" title={s.requested}>{s.requested}</td>
        <td data-label="回包模型" className="response" title={s.reported}>{s.reported}</td>
        <td className="verdict"><div className="audit"><Audit status={s.status}/>{s.status}</div></td>
        <td data-label="依据" className="evidence"><button title={s.source}
          aria-label={'查看本批依据 '+timestamp(s.at)}>{s.source||'查看依据'}<ChevronRight/></button></td>
      </tr>
    })}</tbody>
  </table>
}

export function Pager({pager,setPager,data,loading}) {
  const [draft,setDraft]=useState(null)
  const first=()=>setPager({page:1,size:pager.size})
  function go(page) {
    setDraft(null)
    if(!Number.isSafeInteger(page) || page<1 || page>data.pages || page===data.page) return
    setPager({page,size:pager.size,snapshot:{start:data.start,end:data.end}})
  }
  return <div className="pager" role="group" aria-label="列表分页" aria-busy={loading}>
    {pager.snapshot && <button className="good" onClick={first}>回到最新</button>}
    <select aria-label="每页条数" value={pager.size}
      onChange={e=>setPager({page:1,size:Number(e.target.value)})}>
      {[10,20,50,100].map(size=><option key={size} value={size}>{size} 条/页</option>)}
    </select>
    <button aria-label="上一页" disabled={loading||data.page===1} onClick={()=>go(data.page-1)}><ChevronLeft/></button>
    <form className="page-index" onSubmit={e=>{e.preventDefault();go(Number(draft))}}>
      <input aria-label="跳转页码" title="输入页码，按 Enter 跳转" inputMode="numeric"
        value={draft ?? String(data.page)} disabled={loading||data.pages===1}
        onFocus={e=>e.target.select()} onBlur={()=>setDraft(null)}
        onKeyDown={e=>{if(e.key==='Escape') e.currentTarget.blur()}}
        onChange={e=>{if(/^\d{0,8}$/.test(e.target.value)) setDraft(e.target.value)}}/>
      <span aria-label={'共 '+data.pages+' 页'}>/ {count(data.pages)}</span>
    </form>
    <button aria-label="下一页" disabled={loading||data.page>=data.pages} onClick={()=>go(data.page+1)}><ChevronRight/></button>
  </div>
}

export function HistoryView({tab,title,target,choose,range,setRange,live,onState,back,open,initialStats}) {
  const stats=tab===2
  const exceptions=tab===3
  const [kind,setKind]=useState(exceptions?(initialStats==='diff'?'diff':'issues'):'all')
  const [dimension,setDimension]=useState(stats&&initialStats?initialStats:'sessions')
  const [project,setProject]=useState(null)
  const list=useRef(null)
  const restore=useRef(null)
  const [sort,setSort]=useState('at')
  const [evidence,inspect]=useState(null)
  const insights=stats&&['performance','daily'].includes(dimension)
  const [pager,setPager]=useState({size:20,page:1})
  const key=stats?'':target?.key??''
  const view=project?'sessions':stats?dimension:'calls'
  const params=historyParams(range,pager,key,kind,view)
  if(params && (view==='sessions'||view==='projects')) params.sort=sort
  if(params && project) params.project=project.key
  if(params && exceptions) params.scope='local'
  const fixed=!!pager.snapshot
  const {data,failed,previous,query}=useHistory(live,params,onState,fixed)
  const choices=useHistory(live,!stats&&params?{...(pager.snapshot??historyWindow(range)),view:'choices',...(exceptions?{scope:'local'}:{})}:null,null,fixed)
  const options=(choices.data??choices.previous)?.sessions??data?.sessions??[]
  const current=data?.sessions.find(s=>s.key===key)??options.find(s=>s.key===key)
  const ready=data?.ready
  const pending=!!params&&!data&&!failed
  const shown=data??(pending?previous:null)
  const total=shown?.total
  const values=exceptions?categories.filter(([kind])=>issueKinds.includes(kind)):categories
  const allLabel=exceptions?['issues','全部待查']:['all','全部']
  const reset=()=>setPager({page:1,size:pager.size})
  function openProject({key,name}) {
    setProject({key,name,pager,sort,range,top:list.current.scrollTop})
    setPager({...pager,page:1})
  }
  function backToProjects() {
    if(project.range===range && project.pager.size===pager.size) {
      restore.current=project
      setPager(project.pager)
    } else reset()
    setSort(project.sort)
    setProject(null)
  }
  useLayoutEffect(()=>{
    if(view!=='projects'||!ready||!restore.current) return
    const {key,top}=restore.current
    restore.current=null
    list.current.scrollTop=top
    list.current.querySelector('[data-project="'+CSS.escape(key)+'"]')?.focus({preventScroll:true})
  },[view,ready])
  function changeDimension(next) {
    if(next===dimension) {
      if(project) backToProjects()
      return
    }
    reset()
    setProject(null)
    setDimension(next)
  }
  let message
  if(!params) message='请选择有效的起止日期'
  else if(!ready) message=failed?'暂时无法读取历史记录，正在重试':data?
    '正在补读历史 '+data.progress.join(' / '):'正在读取历史记录…'
  else if(!total.count) message=key&&target?.origin==='remote-control'?
    '这条远程会话在所选时段暂无可读用量。仅有任务活动时无法统计。':'所选时段暂无回报'
  else if(!stats && !data.filtered) message=kind==='issues'?'所选范围内暂无异常记录':'没有符合筛选条件的回报'
  return <section className="records history" aria-label={title}>
    <div className="toolbar">
      {project&&<div className="project-path">
        <button autoFocus aria-label="返回项目列表" onClick={backToProjects}><ChevronLeft/>全部项目</button>
        <strong title={project.name}>{project.name}</strong>
      </div>}
      <span className="local-only" title={exceptions?'仅核对本机回包':'仅统计有输出计数的批次。缺少输入或缓存数据时不估算费用。'}>
        {exceptions?'仅本机':total?.remoteCount?'含远程 '+count(total.remoteCount)+' 批':key&&target?.origin==='remote-control'?'远程':'实测用量'}
      </span>
      {!stats && <>
        <select aria-label="选择会话" className="chooser" title={sessionLabel(current??target)??'全部会话'}
          value={key} onChange={e=>{reset();choose(options.find(s=>s.key===e.target.value)??null)}}>
          <option value="">全部会话</option>
          {key && !options.some(s=>s.key===key) && <option value={key}>{sessionLabel(current??target)}</option>}
          {options.map(s=><option key={s.key} value={s.key}>{sessionLabel(s)}</option>)}
        </select>
        {current?.finished && <span className="ended">已结束</span>}
      </>}
      <Period live={live} range={range} change={v=>{reset();setRange(v)}}/>
      <button className="back" onClick={back} aria-label="返回实时会话"><ArrowLeft/> <span>返回实时会话</span></button>
    </div>
    {failed && <div role="alert" className="notice">历史同步中断，正在重试{data?.synced?' · 数据截至 '+timestamp(data.synced):''}</div>}
    {ready && data.skipped>0 && <div className="notice">{data.skipped} 个数据源读取失败，所选时段的统计可能不完整</div>}
    {ready && data.projectsPartial && <div className="notice">部分项目资料无法读取，相关用量已按目录或「未识别项目」汇总。</div>}
    {ready && data.refreshing && <div className="catchup" role="status">已显示本机缓存，正在补读历史 {data.progress.join(' / ')}</div>}
    {stats && shown?.ready && <>
      <Metrics total={total}/>
      <div className="breakdown">
        <Segments className="dimensions" label="统计维度" value={dimension} onChange={changeDimension}
          options={[[ 'sessions','按会话' ],['projects','按项目'],['models','模型分布'],['performance','模型表现'],['daily','每日报告']]}/>
        {insights?<ExportReport data={data} live={live}/>:view==='models'?<span>按请求和回包模型组合统计</span>:
          <select aria-label={view==='projects'?'项目排序':'会话排序'} value={sort} onChange={e=>{setSort(e.target.value);reset()}}>
            <option value="at">最近回报</option><option value="tokens">输出最多</option>
            <option value="usd">API 估值最高</option><option value="avg">平均速度最快</option>
          </select>}
      </div>
    </>}
    {!stats && shown?.ready && <div className="breakdown">
      <div className="filters" role="group" aria-label="核对状态">
        {[allLabel,...values].map(([value,label])=>{
          const amount=value==='all'?total.count:value==='issues'?issueCount(total):total[value]
          return <button key={value} aria-pressed={kind===value} onClick={()=>{reset();setKind(value)}}>
            {label} <b>{count(amount)}</b></button>
        })}
      </div>
      {ready&&(exceptions ? <span>{total.missing?count(total.missing)+' 批未采集，不计为异常 · ':''}点记录查看本批依据</span> :
        total.count>0 && <span>{describeChecks(total)}</span>)}
    </div>}
    <div className="scroll" aria-busy={pending} key={query} ref={list}>
      {insights && ready?<Insights data={data} daily={dimension==='daily'}/>:
        message?<div className="empty"><span>{message}</span>
          {exceptions&&ready&&total.count>0&&<span>{describeChecks(total)}</span>}
          {exceptions&&ready&&key&&<button onClick={()=>{choose(null);setKind('issues');reset()}}>查看本机全部待查
            {data.allIssues!=null?'（'+count(data.allIssues)+' 条）':''}</button>}
        </div>:stats?<Stats data={data} view={view} open={view==='projects'?openProject:open}/>:
        <Calls data={data} all={!key} inspect={inspect} open={s=>{reset();choose(s)}}/>}
    </div>
    {evidence&&<Evidence call={evidence} close={()=>inspect(null)}/>}
    {shown?.ready && <footer>
      <span className="updated">{!live?'离线示例':fixed?'固定至 '+timestamp(shown.end):shown.synced?'更新于 '+clock(shown.synced):'本机缓存'}</span>
      <span className="page-total" aria-live="polite">共 {count(shown.filtered)} {stats?{sessions:'个会话',projects:'个项目',models:'种组合',performance:'个模型',daily:'天'}[view]:'条'}</span>
      <Pager {...{pager,setPager}} data={shown} loading={pending}/>
    </footer>}
  </section>
}
