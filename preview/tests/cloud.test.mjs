import test from 'node:test'
import assert from 'node:assert/strict'
import { durationMs, poseAt, stillPose } from '../src/cloud/motion.mjs'
import { createRecordWatcher, lensCue } from '../src/lens.mjs'
import { tierFor } from '../src/motion.mjs'

function sample(cue) {
  const poses=[]
  for(let ms=0;ms<durationMs[cue];ms+=8) poses.push(poseAt(cue,ms))
  return poses
}

test('停在五档的表情和星光可区分，97.4 和参考图一样眨眼',()=>{
  const still=[0,20,97.4,180,320].map(rate=>stillPose(tierFor(rate)))
  assert.equal(still[2].face,'wink')
  assert.equal(new Set(still.map(p=>p.face+p.stars)).size,5)
  assert.equal(stillPose(null).stars,0)
})

test('待机点头、巡航招手、加速握拳、狂飙展翅、极限双手举高',()=>{
  const [sleep,wave,fist,fan,cheer]=[0,1,2,3,4].map(sample)
  assert.ok(sleep.some(p=>p.lift < -18 && p.face==='sleep'))
  assert.ok(wave.some(p=>p.left>.98 && p.hand==='wave' && p.right===0))
  assert.ok(fist.some(p=>p.left>.98 && p.hand==='fist' && p.face==='wink'))
  assert.ok(fan.some(p=>p.wing>.96 && p.left===0 && p.right===0))
  assert.ok(cheer.some(p=>p.left>.98 && p.right>.98 && p.face==='laugh'))
})

test('每个动作从云边起步，再落回原位。普通档无皇冠',()=>{
  for(let cue=0;cue<=5;cue++){
    assert.deepEqual(poseAt(cue,durationMs[cue]+300),stillPose(cue))
    assert.equal(poseAt(cue,0).lift,0)
    for(const p of sample(cue)){
      if(cue!==5) assert.equal(p.crown,0)
      assert.ok(p.left>=0 && p.left<=1 && p.right>=0 && p.right<=1)
      assert.ok(p.wing>=0 && p.wing<=1)
    }
  }
})

test('破纪录有两次起跳和落地，皇冠和星光在 2.2 秒内完成',()=>{
  const poses=sample(5)
  const jumps=poses.filter((p,i)=>p.lift>30 && poses[i-1]?.lift<=30)
  assert.equal(jumps.length,2)
  assert.ok(jumps.every(p=>p.crown>.9 && p.right>.8))
  assert.ok(poses.findIndex(p=>p.lift<-12 && p.crown>.9)>0)
  assert.ok(durationMs[5]<2200)
})

test('新周日出时先低头、再伸展翅膀与双手，最后趴回云边，不戴纪录皇冠',()=>{
  const poses=sample('week')
  assert.ok(poses.findIndex(p=>p.lift<0&&p.face==='sleep')>=0)
  assert.ok(poses.some(p=>p.wing>.9&&p.left>.9&&p.right>.9&&p.face==='laugh'&&p.hand==='cheer'))
  assert.ok(poses.every(p=>!p.crown&&p.lift<44))
  assert.deepEqual(poseAt('week',durationMs.week),stillPose('week'))
})

test('连续破纪录可再次触发，持平、暂停、断线和重连首读不庆祝',()=>{
  const watch=createRecordWatcher()
  const results=[200,321,321,340,null,350,360].map((rate,i)=>{
    const record=watch('all',rate,{speed:rate*10})
    return lensCue(4,rate==null?null:tierFor(rate),!!record,i===6)
  })
  assert.deepEqual(results,[null,5,null,5,null,null,null])
})
