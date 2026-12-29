import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { presets, tierFor, scaleFor, demoSpeed, duration, frameFor, cell, cadence } from '../src/motion.mjs'

test('五档覆盖零速、单会话、多会话及 200 以上的速度', () => {
  assert.deepEqual([0, 0.49, 0.5, 29.9, 30, 99.9, 100, 200, 249.9, 250, 320, 800].map(tierFor),
    [0, 0, 1, 1, 2, 2, 3, 3, 3, 4, 4, 4])
})

test('表盘超过 400 可扩展，同档动画随速度加快', () => {
  assert.deepEqual([0, 400, 401, 800, 801].map(scaleFor), [400, 400, 800, 800, 1600])
  assert.ok(cadence(200) > cadence(120) && cadence(450) > cadence(300))
})

test('自动轮播包含五个稳定的档位，循环回到待机', () => {
  assert.deepEqual(presets.map((_, i) => demoSpeed((i + 0.5) * duration / 5)), [0,20,60,180,320])
  assert.equal(demoSpeed(0), demoSpeed(duration))
})

test('每一档都用四个角色姿势，所有画面在透明素材边界内', () => {
  const png = readFileSync(new URL('../public/dragon.png', import.meta.url))
  for (let row=0; row<5; row++) {
    const frames = new Set(Array.from({length:120}, (_, i) => frameFor(row, i / 120)))
    assert.deepEqual([...frames].sort(), [0,1,2,3])
    for (const col of frames) {
      const [x,y,w,h] = cell(row,col)
      assert.ok(x>=0 && y>=0 && w>220 && h>220)
      assert.ok(x+w <= png.readUInt32BE(16) && y+h <= png.readUInt32BE(20))
    }
  }
})
