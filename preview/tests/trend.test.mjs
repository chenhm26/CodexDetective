import test from 'node:test'
import assert from 'node:assert/strict'
import { trendScale, plotIndex, trendX } from '../src/panel.mjs'
import { labelState } from '../src/sessions.mjs'

test('空数据、零值和大于 400 的峰值都在图表刻度以内',()=>{
  assert.equal(trendScale([]),1)
  assert.equal(trendScale([0,0]),1)
  for(const v of [1.7,8.5,42,200,405,1024]) {
    assert.ok(trendScale([2,v])>=v)
    assert.ok(Number.isFinite(trendScale([v])))
  }
})

test('指针坐标与绘图使用同一个横轴，越界时保持在首尾批次',()=>{
  assert.equal(plotIndex(.2,0),-1)
  assert.equal(plotIndex(.5,1),0)
  assert.equal(plotIndex(-1,4),0)
  assert.equal(plotIndex(1,4),3)
  for(let i=0;i<30;i++)assert.equal(plotIndex(trendX(i,30),30),i)
})

test('监控失去连接时不再把旧回报标为有更新',()=>{
  assert.equal(labelState({at:12},13,true),'等待重连')
  assert.equal(labelState({at:12},13,false),'有更新')
})
