import { scaleFor } from './motion.mjs'

// The meter and history redraw only on data changes. The only animation loop is the dragon.
export function drawGauge(canvas, speed) {
  const c = canvas.getContext('2d')
  const style = getComputedStyle(canvas)
  const start = .76*Math.PI
  const sweep = 1.48*Math.PI
  const end = start+sweep*speed/scaleFor(speed)
  const radius = 338
  c.clearRect(0,0,canvas.width,canvas.height)
  c.save()
  c.translate(380,376)
  c.lineCap='round'
  c.lineWidth=54
  c.strokeStyle=style.getPropertyValue('--field')
  c.beginPath()
  c.arc(0,0,radius,start,start+sweep)
  c.stroke()
  if(speed>0) {
    c.strokeStyle=style.getPropertyValue('--chart')
    c.beginPath()
    c.arc(0,0,radius,start,end)
    c.stroke()
    c.fillStyle='#fff'
    c.beginPath()
    c.arc(radius*Math.cos(end),radius*Math.sin(end),13,0,Math.PI*2)
    c.fill()
  }
  for(let i=0;i<=40;i++){
    c.save()
    c.rotate(start+sweep*i/40)
    c.fillStyle=style.getPropertyValue(i%5===0?'--light-ink':'--rule')
    c.fillRect(289,-2,i%5===0?-20:-11,4)
    c.restore()
  }
  c.restore()
}

export function trendScale(values) {
  const peak=Math.max(1,...values)
  const unit=10**Math.floor(Math.log10(peak))
  const step=[1,1.5,2,2.5,3,4,5,6,8,10].find(n=>n*unit>=peak)
  return step*unit
}

export function trendX(i,length) {
  return length<=1 ? .98 : .02+.96*i/(length-1)
}

export function plotIndex(fraction,length) {
  if(!length) return -1
  const nearest=Math.round((fraction-.02)/.96*(length-1))
  return Math.max(0,Math.min(length-1,nearest))
}

export function drawTrend(canvas,values,active=-1) {
  // Draw in CSS pixels so the marker stays round on wide, short plots.
  const w=canvas.clientWidth, h=canvas.clientHeight
  if(!w||!h) return
  const ratio=Math.max(2,window.devicePixelRatio)
  if(canvas.width!==Math.round(w*ratio)) canvas.width=Math.round(w*ratio)
  if(canvas.height!==Math.round(h*ratio)) canvas.height=Math.round(h*ratio)
  const c=canvas.getContext('2d')
  c.setTransform(ratio,0,0,ratio,0,0)
  const style=getComputedStyle(canvas)
  const color=style.getPropertyValue('--chart').trim()
  const high=trendScale(values)
  const x=i=>trendX(i,values.length)*w
  const y=v=>h-5-(h-10)*v/high
  c.clearRect(0,0,w,h)
  c.save()
  c.setLineDash([3,3])
  c.strokeStyle=style.getPropertyValue('--rule')
  c.lineWidth=1
  for(const tick of [high,high/2,0]){
    c.beginPath()
    c.moveTo(0,y(tick))
    c.lineTo(w,y(tick))
    c.stroke()
  }
  c.restore()
  if(!values.length) return
  c.save()
  const last=values.length-1
  const gradient=c.createLinearGradient(0,0,0,h)
  gradient.addColorStop(0,color+'50')
  gradient.addColorStop(1,color+'04')
  c.beginPath()
  values.forEach((v,i)=>c.lineTo(x(i),y(v)))
  c.strokeStyle=color
  c.lineWidth=2
  c.lineJoin='round'
  c.stroke()
  if(last>0){
    c.lineTo(x(last),y(0))
    c.lineTo(x(0),y(0))
    c.closePath()
    c.fillStyle=gradient
    c.fill()
  }
  const i=active<0?last:active
  if(active>=0){
    c.beginPath()
    c.moveTo(x(i),0)
    c.lineTo(x(i),h)
    c.lineWidth=1
    c.stroke()
  }
  c.beginPath()
  c.arc(x(i),y(values[i]),3.5,0,Math.PI*2)
  c.fillStyle=style.getPropertyValue('--surface')
  c.lineWidth=2
  c.fill()
  c.stroke()
  c.restore()
}
