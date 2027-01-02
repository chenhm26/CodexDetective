import {actorFrame, faceOffsets, gestureFrames} from '../lens.mjs'

// Only bounds the native hit area. WebView2 paints the original alpha.
// 240 rows × 2 intervals × 2 bytes fit in a single desktop message.
const side=240
export function alphaMask(pixels){
  const rows=new Uint8Array(side*4)
  for(let y=0;y<side;y++){
    let left=-1,end=0,gapStart=0,gapEnd=0
    for(let x=0;x<side;x++){
      if(pixels[(y*side+x)*4+3]<16) continue
      if(left<0) left=x
      else if(x-end>gapEnd-gapStart){
        gapStart=end
        gapEnd=x
      }
      end=x+1
    }
    if(left>=0) rows.set(gapEnd?[left,gapStart,gapEnd,end]:[left,end,0,0],y*4)
  }
  return btoa(String.fromCharCode(...rows))
}

// Reserve the union once, so a late host message can never clip a new pose.
function includeMascot(ctx,art,box){
  const actor=art.querySelector('.lens-pop img')
  const faces=art.querySelector('.lens-mascot img')
  const face=faces.parentElement.getBoundingClientRect()
  const tile=faces.naturalWidth/3
  for(const offset of faceOffsets){
    for(const row of [0,1]){
      ctx.drawImage(faces,offset*tile/100,row*tile,tile,tile,
        face.left-box.left,face.top-box.top,face.width,face.height)
    }
  }
  const unit=box.width/100
  for(const cue of [1,2,3,4,5]){
    for(const {pose} of gestureFrames(cue)){
      if(!pose) continue
      const {x,y,w,h,left,top,width}=actorFrame(pose)
      ctx.drawImage(actor,x,y,w,h,left*unit,top*unit,width*unit,width*unit*h/w)
      if(cue===5) ctx.fillRect((left+width*.4)*unit,top*unit,width*.21*unit,width*.25*unit)
    }
  }
}

// Both outlines reuse the same artwork. Hovering never repaints the actor.
export function toolOutlines(ctx,box,buttons,connect){
  const mask=()=>alphaMask(ctx.getImageData(0,0,side,side).data)
  const idle=mask()
  connect?.()
  for(const button of buttons){
    const r=button.getBoundingClientRect()
    ctx.beginPath()
    ctx.arc(r.left-box.left+r.width/2,r.top-box.top+r.height/2,r.width/2,0,2*Math.PI)
    ctx.fill()
  }
  return {idle,shown:mask()}
}

export function lensOutlines(art){
  const canvas=document.createElement('canvas')
  canvas.width=canvas.height=side
  const ctx=canvas.getContext('2d')
  const box=art.getBoundingClientRect()
  const frame=art.querySelector('.lens-frame')
  const rect=frame.getBoundingClientRect()
  ctx.setTransform(side/box.width,0,0,side/box.height,0,0)
  includeMascot(ctx,art,box)
  ctx.drawImage(frame,rect.left-box.left,rect.top-box.top,rect.width,rect.height)
  const buttons=art.querySelectorAll('.lens-tools button')
  return toolOutlines(ctx,box,buttons,()=>{
    // Connect each circle to the lens, including the lower-left palette.
    for(const button of buttons){
      const r=button.getBoundingClientRect()
      ctx.beginPath()
      ctx.moveTo(box.width/2,box.height/2)
      ctx.lineTo(r.left-box.left+r.width/2,r.top-box.top+r.height/2)
      ctx.lineWidth=r.width
      ctx.stroke()
    }
  })
}
