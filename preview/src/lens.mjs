import {cadence, cell, presets, tierFor} from './motion.mjs'

// The visible sprites and the Windows hit area share the same registration.
export const faceOffsets=[2,100,198]
export function actorFrame(pose){
  const {row,col,top}=pose??{row:0,col:0,top:0}
  const [x,y,w,h]=cell(row,col)
  return {x,y,w,h,left:4,top:top+1.5,width:57}
}

export function lensMotion(rate){
  const tier=tierFor(rate??0)
  return {
    tier, name:rate==null?'暂无读数':presets[tier].name,
    seconds:3/cadence(rate??0)
  }
}

// Cues 1–4 follow the speed bands. A new record takes precedence over a rise.
export function lensCue(previous,tier,record,paused){
  if(paused||tier==null) return null
  if(record) return 5
  return tier>(previous??0)?tier:null
}

// Each hand-drawn pose has a hold time in ms, a sprite column and a distance
// from the top of the glass in hundredths of the lens width.
const gestures={
  // A single slow stretch as the sun rises. Reuse the reserved tier-4 poses.
  week:{row:4,steps:[[230,3,8],[180,0,5],[180,1,2],[730,2,1],[190,1,2],[150,0,5],[180,3,7]]},
  1:{row:1,steps:[[110,0,7],[140,1,4],[180,2,2],[160,3,3],[200,2,2],[150,1,4],[100,0,7]]},
  2:{row:2,steps:[[110,0,8],[90,1,5],[210,2,1],[100,1,4],[130,3,7],[110,1,4],[180,2,2],[120,0,7]]},
  3:{row:3,steps:[[90,0,7],[100,1,4],[140,2,1],[120,3,3],[120,0,5],
    [110,1,2],[150,2,0],[120,3,3],[100,0,6]]},
  4:{row:4,steps:[[100,3,8],[90,0,5],[110,1,2],[260,2,0],[120,1,2],
    [120,0,4],[250,2,1],[140,1,3],[100,3,7]]},
  5:{row:4,steps:[[90,3,10],[85,0,6],[100,1,2],[250,2,0],[110,1,2],[95,0,6],[100,3,10],
    [90,0,5],[110,1,1],[330,2,0],[130,1,2],[110,0,5],[130,3,9]]},
}

export function gestureFrames(cue,elapsed=0){
  const {row,steps}=gestures[cue]
  let at=0
  const frames=steps.map(([hold,col,top])=>{
    const frame={at,pose:{row,col,top}}
    at+=hold
    return frame
  })
  frames.push({at,pose:null})
  if(elapsed<=0) return frames
  return frames.filter((frame,i)=>!frames[i+1]||frames[i+1].at>elapsed)
    .map(({at,pose})=>({at:Math.max(0,at-elapsed),pose}))
}

// Compare with the persisted best for this exact scope, never a different task's best.
// Filters and previews without stored values still use an in-memory best.
export function createRecordWatcher(){
  const best=new Map()
  let last=null
  return (scope,rate,peaks)=>{
    const stored=scope==='all'?peaks?.speed:scope.startsWith('task:')?peaks?.task:null
    const historical=Number.isSafeInteger(stored)
    const key=historical?'history:'+scope:scope
    const valid=Number.isFinite(rate)&&!(historical&&peaks.storageError)
    const consecutive=valid&&last===key
    last=valid?key:null
    if(!valid) return null
    const current=Math.round(rate*10)
    const score=historical?stored:current
    const previous=best.get(key)??0
    best.set(key,Math.max(score,previous))
    if(!consecutive||score<=previous||current!==score) return null
    return historical?'新纪录':'本次新高'
  }
}
