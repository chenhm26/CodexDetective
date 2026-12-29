import { cell, frameFor, fract } from './motion.mjs'

const turn = Math.PI * 2
// The UI's own cloud, glints, sleeping marks and crown form the effects atlas.
const effects = {
  cloud: [1422, 190, 82, 66],
  sleepy: [241, 642, 42, 35],
  star: [1080, 181, 31, 32],
  gold: [1441, 634, 37, 42],
  crown: [1347, 617, 44, 30],
  wave: [1480, 156, 47, 44],
}

// The effects in the original atlas have an opaque navy matte. Convert that
// matte to transparency once so the sprites work in either appearance.
export function prepareEffects(image) {
  const sprites={}
  for(const [name,[x,y,w,h]] of Object.entries(effects)) {
    const tile=document.createElement('canvas')
    tile.width=w
    tile.height=h
    const ctx=tile.getContext('2d')
    ctx.drawImage(image,x,y,w,h,0,0,w,h)
    const pixels=ctx.getImageData(0,0,w,h)
    const data=pixels.data
    for(let i=0;i<data.length;i+=4) {
      const light=Math.max(data[i],data[i+1],data[i+2])
      data[i+3]=(light-48)*3
      if(name==='star'||name==='wave') data[i+1]=(data[i]+data[i+2])/2
    }
    ctx.putImageData(pixels,0,0)
    sprites[name]=tile
  }
  return sprites
}

function effect(c, img, key, x, y, scale = 1, opacity = 1, angle = 0) {
  const {width:w,height:h} = img[key]
  c.save()
  c.translate(x, y)
  c.rotate(angle)
  c.globalAlpha = opacity
  c.drawImage(img[key], -w*scale/2, -h*scale/2, w*scale, h*scale)
  c.restore()
}

function arc(c, x, y, rx, ry, angle, sweep, color, opacity, width = 2, lean = 0) {
  c.save()
  c.lineWidth = width
  c.lineCap = 'round'
  c.strokeStyle = color
  c.globalAlpha = opacity
  c.beginPath()
  c.ellipse(x, y, rx, ry, lean, angle, angle + sweep)
  c.stroke()
  c.restore()
}

function glow(c, x, y, r, color) {
  const light = c.createRadialGradient(x,y,0,x,y,r)
  light.addColorStop(0, color)
  light.addColorStop(1, color.slice(0,7)+'00')
  c.fillStyle = light
  c.fillRect(x-r, y-r, r*2, r*2)
}

function sleep(c, img, t) {
  for (let i=0; i<2; ++i) {
    const p = fract(t*0.47+i/2)
    effect(c,img,'sleepy', 1386+71*p, 208-98*p, 0.75+p*0.66, Math.sin(p*Math.PI), -p*0.22)
  }
}

function wave(c, img, t) {
  const x = 1447 + 21*Math.cos(t*3.1)
  const y = 202 + 13*Math.sin(t*4.5)
  effect(c,img,'cloud',x,y,1,1,Math.sin(t*2.8)*0.11)
  effect(c,img,'wave',x+39,y-42,0.9,0.46+0.43*Math.sin(t*5.6))
}

function twinkle(c, img, t, speed, count) {
  for (let i=0; i<count; ++i) {
    const p = fract(t*speed + i*0.618)
    const light = Math.sin(Math.PI*p)**2
    const x = 1270 + (i%2 === 0 ? 1 : -1) * (139 + 72*fract(i*0.34))
    effect(c,img,'star',x,190+fract(i*0.43)*244-36*p,0.28+light*0.75,light)
  }
}

function wings(c, img, t, phase) {
  for (let i=0;i<3;i++) {
    const a = (phase*0.68+i/3)*turn
    arc(c,1270,461,228,46,a,1.5,'#d5e3f5',0.86,2.2,-0.04)
    arc(c,1270,461,236,54,a+0.48,0.77,'#80a8db',0.6,1.6,-0.04)
    glow(c,1270+228*Math.cos(a+1.5),461+46*Math.sin(a+1.5),22,'#729bd74a')
  }
  for (let i=0;i<4;i++) {
    const p = fract(t*0.88+i/7)
    const a = i%2 ? 5.35 : 2.22
    arc(c,1270,317,217+6*i,125+9*i,a+p,0.53,'#9dbce2',0.71*Math.sin(p*Math.PI),1.8,-0.21)
  }
  twinkle(c,img,t,0.94,10)
}

function celebrate(c, img, phase) {
  // Stagger two short showers. The sparks decelerate on their way up.
  for (let j=0; j<2; ++j) {
    const p = fract(phase*0.55 + j*0.5)
    const cx = j===0 ? 1101 : 1440
    const cy = 254+52*j
    for (let i=0; i<12; ++i) {
      const a = turn*i/12 + 0.32*j
      const r = (102+28*Math.sin(i*10))*p
      const x = cx + Math.cos(a)*r
      const y = cy + Math.sin(a)*r*1.4 - 84*p + 155*p*p
      if (x<1038 || x>1523) continue
      const alpha = Math.sin(Math.PI*p)
      if (i%3===0) {
        effect(c,img,'gold',x,y,0.32+0.28*alpha,alpha,a+p)
      } else {
        c.save()
        c.translate(x,y)
        c.rotate(a+8*p)
        c.globalAlpha = alpha
        c.fillStyle = ['#ffe18c','#ffa7b2','#a8c7ed','#d1a0ff'][i%4]
        c.fillRect(-2,-6,4,12)
        c.restore()
      }
    }
  }
}

export function performer(c, assets, { band, phase, time, speed }, { x=1271, floor=525, zoom=1, ambient=true } = {}) {
  const { dragon, monitor } = assets
  const p = fract(phase)
  const beat = Math.sin(turn*p)
  const hop = Math.min(1,Math.max(0,(p-0.09)/0.76))
  const lift = 4*hop*(1-hop)
  const jump = [2+2*beat,4+3*beat,38*lift,33+15*beat,43*lift][band]
  const sway = [2,6,3,12,10][band] * Math.sin(phase*Math.PI)
  const scale = [1.65,1.61,1.55,1.58,1.34][band]
  const [sx,sy,w,h] = cell(band,frameFor(band,p))
  c.save()
  c.translate(x,floor)
  c.scale(zoom,zoom)
  c.translate(-1271,-525)
  if (ambient) {
    glow(c,1270,315,237, ['#9377cb24','#9aaeca20','#83a9da30','#6b98cc40','#ffbc4930'][band])
    if (band===2) {
      const ring = fract(phase+0.13)
      arc(c,1271,501,128+96*ring,14+14*ring,0,turn,'#8cadd7',(1-ring)*0.9,3)
    }
    if (band===3) wings(c, monitor, time, phase)
    if (band===4) celebrate(c,monitor,phase)
  }
  c.save()
  c.translate(1271+sway, 525-jump)
  c.rotate([0.012,0.019,0.024,0.041,0.061][band]*Math.sin(phase*Math.PI))
  c.drawImage(dragon,sx,sy,w,h,-w*scale/2,-h*scale,w*scale,h*scale)
  c.restore()
  if (band===0) sleep(c,monitor,time)
  if (band===1) wave(c,monitor,time)
  if (band===2) twinkle(c,monitor,time,1.45,8)
  if (band===3) {
    effect(c,monitor,'cloud',1454+12*Math.cos(time*3.7),194+14*Math.sin(time*5),0.83,1,beat*0.07)
    effect(c,monitor,'wave',1492,153+14*Math.sin(time*5),0.7,0.7+beat*0.3)
    arc(c,1270,462,228,46,0.35,0.72,'#d7e2f3',0.8,1.8,-0.04)
  }
  if (band===4) {
    glow(c,1270+sway,133-jump*0.6,58,'#ffc25e6a')
    effect(c,monitor,'crown',1270+sway, 133-jump*0.6,1.56,1,0.12*beat)
    effect(c,monitor,'cloud',1471,218+beat*18,0.78,1,0.18*beat)
    if (speed>400) twinkle(c,monitor,time,1.7,12)
  }
  c.restore()
}
