// Original artwork coordinates, 1536 × 1024. Only the left 848 × 848 moves.
// Each part pivots at its joint. The face cells line up at the chin.
const cells={
  collar:['collar',0,0,627,310],
  wink:['heads',0,0,627,627], smile:['heads',627,0,627,627],
  sleep:['heads',0,627,627,627], laugh:['heads',627,627,627,627],
  hold:['parts',84,195,358,231], wave:['parts',586,73,320,377],
  fist:['parts',1116,109,269,337], down:['parts',65,638,394,244],
  up:['parts',570,568,371,329], crown:['parts',1111,628,323,244],
  hair:['detail',150,81,406,498], star:['detail',830,188,228,287],
  grip:['detail',156,818,356,238], reach:['detail',748,769,394,376]
}

function part(ctx,images,name,x,y,scale,ax,ay,angle=0,flip=false){
  const [sheet,sx,sy,w,h]=cells[name]
  ctx.save()
  ctx.translate(x,y)
  ctx.rotate(angle*Math.PI/180)
  ctx.scale(flip?-scale:scale,scale)
  ctx.drawImage(images[sheet],sx,sy,w,h,-ax,-ay,w,h)
  ctx.restore()
}

function arm(ctx,images,p,right){
  const amount=right?p.right:p.left
  const x=right?610-23*amount:317-49*amount
  const y=(right?537:588)-amount*(right?20:51)-p.lift*(.14+.78*amount)
  const sign=right?-1:1
  if(amount<.23){
    if(right) part(ctx,images,'grip',x,y,.4,215,153,amount*102)
    else part(ctx,images,'hold',x,y,.61,94,122,-amount*102)
  }else if(amount<.53){
    part(ctx,images,'reach',x,y,.48,92,280,sign*(28-80*amount),right)
  }else if(p.hand==='cheer'){
    // Let the sleeves turn out from the shoulder. The higher hand points to the sun.
    const reach=(amount-.53)/.47
    const angle=right?51+7*reach:-(40+27*reach)
    part(ctx,images,'fist',x+(right?43:30)*reach,y-(right?72:10)*reach,
      right?.62:.73,91,251,angle+4*p.wave,right)
  }else if(p.hand==='fist'){
    part(ctx,images,'fist',x,y,.62,91,251,10-53*amount)
  }else{
    const theta=sign*(116*(1-amount)+(right?11:18)*p.wave)
    part(ctx,images,'wave',x,y,right?.52:.59,220,292,theta,right)
  }
}

function spark(ctx,images,x,y,width,angle){
  if(width>0) part(ctx,images,'star',x,y,width/228,114,143,angle)
}

function glints(ctx,images,p){
  if(p.stars) spark(ctx,images,650,211-p.glint*30,63+26*p.glint,6-16*p.glint)
  if(p.stars>=2) spark(ctx,images,103,272-p.glint*45,54+16*p.glint,-18)
  if(p.stars>=3) spark(ctx,images,717,139-p.glint*25,42+19*p.glint,12)
  if(p.burst<=0||p.burst>=1) return
  // Leave the entire speed and quota column free, even at the top of a jump.
  const t=p.burst
  for(const [x,y,size] of [[105,139,66],[184,91,52],[75,343,46],[592,69,53],[753,240,67],[700,355,42]]){
    const travel=1-(1-t)**3
    spark(ctx,images,398+(x-398)*travel,356+(y-356)*travel+78*t*(t-.75),
      Math.sin(t*Math.PI)*size,62*t)
  }
}

export function paintCloudActor(ctx,images,p){
  ctx.clearRect(0,0,848,848)
  // Hide the dress behind the original scalloped edge, including on landing.
  part(ctx,images,'collar',438,570-p.lift*.86,.70,306,157,-12)
  ctx.globalCompositeOperation='destination-out'
  ctx.drawImage(images.base,0,0)
  ctx.globalCompositeOperation='source-over'
  part(ctx,images,'hair',309,514-p.lift*.62,.64,340,94,p.tail)
  ctx.save()
  ctx.translate(403,476-p.lift)
  ctx.rotate(p.tilt*Math.PI/180)
  part(ctx,images,p.face,0,0,1,315,428)
  if(p.crown>0) part(ctx,images,'crown',-89,-292-p.lift*.16,.54*p.crown,166,193,3+p.tilt)
  ctx.restore()
  const wy=504-p.lift*.63
  if(p.wing<.54) part(ctx,images,'down',286,wy,.68,338,59,61*p.wing-2)
  else part(ctx,images,'up',286,wy,.665,346,224,61*(p.wing-1))
  arm(ctx,images,p,false)
  arm(ctx,images,p,true)
  glints(ctx,images,p)
}
