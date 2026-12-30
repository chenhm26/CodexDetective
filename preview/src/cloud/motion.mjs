// 0–4 match the speedometer. 5 is a record. The week is independent of speed.
export const durationMs={0:1480,1:1500,2:1500,3:1540,4:1580,5:2080,week:2650}

export function stillPose(cue){
  return {
    face:['sleep','smile','wink','smile','laugh','laugh'][cue]??'smile',
    stars:[0,0,1,2,3,3][cue]??0,
    lift:0,tilt:0,wing:0,tail:0,left:0,right:0,hand:'wave',wave:0,
    crown:0,glint:0,burst:0
  }
}

function ease(t,start,end){
  const p=Math.max(0,Math.min(1,(t-start)/(end-start)))
  return p*p*(3-2*p)
}

function pulse(t,start,peak,end){
  return t<peak?ease(t,start,peak):1-ease(t,peak,end)
}

function jump(t,start,end){
  if(t<=start||t>=end) return 0
  const u=(t-start)/(end-start)
  return 4*u*(1-u)
}

export function poseAt(cue,ms){
  const pose=stillPose(cue)
  if(cue==null||ms<0||ms>=durationMs[cue]) return pose
  const t=ms/durationMs[cue]
  const arc=pulse(t,0,.13,.24)
  const settle=pulse(t,.75,.84,.97)
  const raised=ease(t,.11,.29)*(1-ease(t,.69,.87))
  const beat=(count,lag=0)=>Math.sin((t-lag)*Math.PI*count)
  pose.glint=pulse(t,.12,.34,.54)+pulse(t,.56,.73,.95)
  switch(cue){
    case 0:{
      const nod=pulse(t,0,.41,.82)
      pose.lift=6*pulse(t,.7,.86,1)-32*nod
      pose.tilt=-5*nod
      pose.tail=9*pulse(t,.1,.54,1)
      break
    }
    case 1:
      pose.left=raised
      pose.wave=raised*beat(9,.22)
      pose.lift=19*raised-14*arc-9*settle
      pose.tilt=raised*(4+2*beat(5))
      pose.wing=.32*raised
      if(t>.32&&t<.62) pose.face='wink'
      break
    case 2:{
      const punch=pulse(t,.12,.31,.5)+pulse(t,.48,.64,.83)
      pose.lift=34*punch-21*arc-13*settle
      pose.tilt=4*punch-2*arc
      pose.hand='fist'
      pose.left=raised*(.61+.39*punch)
      pose.wing=punch*.5
      if(t<.13||t>.79&&t<.86) pose.face='laugh'
      break
    }
    case 3:
      pose.wing=(.5+.5*beat(7,.12))*pulse(t,.03,.48,.98)**.25
      pose.lift=34*pose.wing-20*arc-8*settle
      pose.tilt=5*pose.wing
      if(pose.wing>.55) pose.face='wink'
      break
    case 4:
      pose.left=pose.right=raised
      pose.wave=beat(7)*raised
      pose.wing=raised*(.75+.25*beat(8))
      pose.tilt=raised*beat(4)*5
      pose.lift=raised*(19+13*beat(5,.18))-27*arc-17*settle
      break
    case 'week':{
      const stretch=pulse(t,.13,.42,.92)
      pose.hand='cheer'
      pose.lift=39*stretch-20*pulse(t,0,.1,.21)-8*settle
      pose.tilt=-5*stretch
      pose.wing=stretch
      pose.left=ease(t,.15,.4)*(1-ease(t,.68,.87))
      pose.right=ease(t,.19,.43)*(1-ease(t,.63,.84))
      pose.wave=beat(4)*stretch
      pose.face=t<.19?'sleep':t<.69?'laugh':t<.9?'wink':'smile'
      pose.stars=2
      pose.tail=12*beat(3)*stretch
      break
    }
    case 5:{
      // Two arcs separated by a short, visible landing. The crown follows the head.
      const up=jump(ms,235,845)+jump(ms,1050,1720)
      const dip=pulse(ms,0,165,235)+pulse(ms,845,936,1050)+pulse(ms,1720,1810,2030)
      pose.lift=43*up-33*dip
      pose.tilt=up*(ms<950?5:-3)+2*dip
      pose.wing=up
      pose.left=pose.right=ease(up,0,.65)
      pose.wave=beat(6)*up
      pose.burst=ms<1010?(ms-280)/730:(ms-1080)/800
      pose.crown=ease(ms,10,214)*(1-ease(ms,1840,2070))
      if(dip>.6) pose.face='sleep'
      break
    }
  }
  if(cue>0) pose.tail=beat(cue>=3?6:4,.07)*pulse(t,.02,.5,1)*15
  return pose
}
