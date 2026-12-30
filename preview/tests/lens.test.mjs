import test from 'node:test'
import assert from 'node:assert/strict'
import {createRecordWatcher, lensMotion, lensCue, gestureFrames} from '../src/lens.mjs'
import {alphaMask} from '../src/lens/mask.mjs'

test('固定轮廓保留一行中镜框与边缘按钮之间的透明间隙',()=>{
  const rgba=new Uint8Array(240*240*4)
  for(const x of [10,11,12,14,60,61]) rgba[x*4+3]=255
  rgba[99*4+3]=10
  const mask=alphaMask(rgba)
  assert.equal(mask.length,1280)
  assert.deepEqual([...Buffer.from(mask,'base64').subarray(0,8)],[10,15,60,62,0,0,0,0])
})

test('点击轮廓包含浅色发丝和镜框的半透明边缘',()=>{
  const rgba=new Uint8Array(240*240*4)
  for(const [x,alpha] of [[10,32],[11,255],[12,64],[81,80]]) rgba[x*4+3]=alpha
  const rows=Buffer.from(alphaMask(rgba),'base64')
  assert.deepEqual([...rows.subarray(0,4)],[10,13,81,82])
})

test('开始输出或升档时回应，持平、降速、无读数和暂停时不打断用户',()=>{
  assert.equal(lensCue(null,1,false,false),1)
  assert.equal(lensCue(1,3,false,false),3)
  assert.equal(lensCue(3,3,false,false),null)
  assert.equal(lensCue(4,2,false,false),null)
  assert.equal(lensCue(2,0,false,false),null)
  assert.equal(lensCue(1,null,false,false),null)
  assert.equal(lensCue(0,4,true,true),null)
  assert.equal(lensCue(4,4,true,false),5)
})

test('各档使用不同的分帧动作，庆祝跳两次并在纪录文字消失前落地',()=>{
  const acts=[1,2,3,4,5].map(gestureFrames)
  assert.equal(new Set(acts.map(a=>JSON.stringify(a))).size,5)
  for(const frames of acts){
    assert.ok(frames.length>=4)
    assert.ok(frames.at(-1).at<2200)
    assert.equal(frames.at(-1).pose,null)
    for(const [i,frame] of frames.entries()){
      if(i>0) assert.ok(frame.at>frames[i-1].at)
      if(frame.pose){
        const {row,col,top}=frame.pose
        assert.ok(row>=1&&row<=4&&col>=0&&col<=3&&top>=0)
      }
    }
  }
  assert.equal(acts[4].filter(frame=>frame.pose?.top===0).length,2)
})

test('255.1 tok/s 升档时举手两次，再收回双手并切到静止表情',()=>{
  const {tier}=lensMotion(255.1)
  const frames=gestureFrames(lensCue(3,tier,false,false))
  assert.equal(tier,4)
  assert.equal(frames.filter(({pose})=>pose?.col===2).length,2)
  assert.deepEqual(frames.at(-2).pose,{row:4,col:3,top:7})
  assert.deepEqual(frames.at(-1),{at:1290,pose:null})
})

test('新周只伸一次懒腰，每格沿用已有的透明窗口轮廓，中途切回不重播',()=>{
  const reserved=gestureFrames(4).map(({pose})=>JSON.stringify(pose))
  const frames=gestureFrames('week')
  assert.ok(frames.every(({pose})=>reserved.includes(JSON.stringify(pose))))
  assert.equal(frames.filter(({pose})=>pose?.col===2).length,1)
  assert.ok(frames.at(-1).at>1500)
  const tail=gestureFrames('week',1000)
  assert.equal(tail[0].at,0)
  assert.equal(tail.at(-1).at,frames.at(-1).at-1000)
  assert.deepEqual(gestureFrames('week',4200),[{at:0,pose:null}])
})

test('镜片沿用主窗分档，同档提速会加快追光，断线和零有区别',()=>{
  assert.deepEqual([0,.4,.5,29.9,30,99.9,100,249.9,250,700].map(x=>lensMotion(x).tier),
    [0,0,1,1,2,2,3,3,4,4])
  assert.ok(lensMotion(99).seconds<lensMotion(31).seconds)
  assert.equal(lensMotion(null).name,'暂无读数')
  assert.equal(lensMotion(0).name,'待机')
})

test('本机纪录按十分位比较，连续突破逐次触发，持平和只增加会话数都不触发',()=>{
  const see=createRecordWatcher()
  const all=(rate,speed)=>see('all',rate,{speed})
  assert.equal(all(97.4,974),null)
  assert.equal(all(97.4,974),null)
  assert.equal(all(95.1,974),null)
  assert.equal(all(97.5,975),'新纪录')
  assert.equal(all(97.6,976),'新纪录')
  assert.equal(see('all',97.6,{speed:976,sessions:22}),null)
  assert.equal(all(100,1010),null)
  assert.equal(all(101,1010),null)
})

test('无数据、断线、读写异常和重连的首个样本都不能重播旧纪录',()=>{
  const see=createRecordWatcher()
  see('all',0,{speed:0})
  assert.equal(see('all',2,{speed:20}),'新纪录')
  assert.equal(see('all',null,{speed:20}),null)
  assert.equal(see('all',5,{speed:50}),null)
  assert.equal(see('all',6,{speed:60,storageError:true}),null)
  assert.equal(see('all',6,{speed:60}),null)
  assert.equal(see('all',7,{speed:70}),'新纪录')
})

test('跟随任务比较自己的历史纪录，换任务或追平时不会庆祝',()=>{
  const see=createRecordWatcher()
  const observe=(key,rate,speed,storageError=false)=>see('task:'+key,rate,{task:speed,storageError})
  assert.equal(observe('a',21,500),null)
  assert.equal(observe('a',38,500),null)
  assert.equal(observe('a',50,500),null)
  assert.equal(observe('a',50.1,501),'新纪录')
  assert.equal(observe('b',8,80),null)
  assert.equal(observe('b',10,100),'新纪录')
  assert.equal(observe('a',50.2,502),null)
  assert.equal(observe('a',50.3,503,true),null)
  assert.equal(observe('a',50.3,503),null)
})

test('没有持久纪录时跟随任务和筛选范围只比本次，切换不触发',()=>{
  const see=createRecordWatcher()
  assert.equal(see('task:a',5,{speed:700}),null)
  assert.equal(see('task:a',6,{speed:710}),'本次新高')
  assert.equal(see('task:b',35),null)
  assert.equal(see('task:a',1),null)
  assert.equal(see('task:a',5.9),null)
  assert.equal(see('task:a',6.1),'本次新高')
  assert.equal(see('all',90,{speed:900}),null)
  assert.equal(see('filter',100),null)
  assert.equal(see('filter',101),'本次新高')
  assert.equal(see('all',125,{speed:1250}),null)
})
