import {toolOutlines} from '../lens/mask.mjs'
import {durationMs,poseAt} from './motion.mjs'
import {paintCloudActor} from './paint.mjs'

// Reserve all moving parts once. The host adds a few physical pixels of padding.
// Changing expressions must never move the edge of the native window.
const side=240
let silhouette
function body(images){
  if(silhouette) return silhouette
  const layer=document.createElement('canvas')
  layer.width=layer.height=side
  const ctx=layer.getContext('2d')
  ctx.drawImage(images.base,0,0,side,side)
  const cel=document.createElement('canvas')
  cel.width=Math.ceil(848*side/1536)
  cel.height=Math.ceil(848*side/1024)
  const actor=cel.getContext('2d')
  actor.scale(side/1536,side/1024)
  for(const cue of [0,1,2,3,4,5,'week']){
    for(let t=0;t<durationMs[cue];t+=48){
      paintCloudActor(actor,images,poseAt(cue,t))
      ctx.drawImage(cel,0,0)
    }
  }
  silhouette=layer
  return layer
}

export function cloudOutlines(root,images){
  const canvas=document.createElement('canvas')
  canvas.width=canvas.height=side
  const ctx=canvas.getContext('2d')
  ctx.drawImage(body(images),0,0)
  const box=root.getBoundingClientRect()
  ctx.scale(side/box.width,side/box.height)
  // Only the sunrise needs space above the right half of the cloud.
  if(root.querySelector('.week-sun')) ctx.fillRect(.48*box.width,0,.41*box.width,.48*box.height)
  return toolOutlines(ctx,box,root.querySelectorAll('.cloud-tools button'),()=>{
    // Keep a continuous path from the cloud to the three detached buttons.
    const {width:w,height:h}=box
    ctx.beginPath()
    ctx.moveTo(.48*w,.29*h)
    ctx.lineTo(.93*w,.11*h)
    ctx.lineTo(.99*w,.45*h)
    ctx.lineTo(.93*w,.62*h)
    ctx.lineTo(.48*w,.69*h)
    ctx.fill()
  })
}
