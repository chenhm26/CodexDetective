export const presets = [
  { name: '待机', value: 0, from: 0 },
  { name: '巡航', value: 20, from: 0.5 },
  { name: '加速', value: 60, from: 30 },
  { name: '狂飙', value: 180, from: 100 },
  { name: '极限', value: 320, from: 250 },
]
export const duration = 16
export const fract = x => x - Math.floor(x)
export const tierFor = speed => Math.max(0, presets.findLastIndex(p => speed >= p.from))
export const scaleFor = speed => 400 * 2 ** Math.max(0, Math.ceil(Math.log2(Math.max(1,speed / 400))))

export function demoSpeed(time) {
  const slot = fract(time / duration) * presets.length
  const band = Math.floor(slot)
  if (band === 0) return 0
  const step = Math.min(1, fract(slot) / 0.18)
  const blend = step * step * (3 - 2 * step)
  const start = presets[band - 1].value
  return Math.round(start + blend * (presets[band].value - start))
}

// One movement cycle is a nod, wave, hop, wing beat or victory salute.
export function cadence(speed) {
  const band = tierFor(speed)
  const lo = presets[band].from
  const hi = presets[band + 1]?.from ?? 850
  const t = Math.min(1, (speed - lo) / (hi - lo))
  return [0.36, 0.51, 0.85, 1.22, 1.48][band] + t * [0, 0.18, 0.30, 0.50, 0.55][band]
}

const keys = [
  [0,0,0,1,1,2,2,3,3,3,2,1],
  [0,0,0,1,2,3,2,3,1,1,0,0],
  [0,1,1,2,2,2,2,2,3,3,0,0],
  [0,0,1,1,1,2,2,2,2,3,3,3],
  [0,1,1,2,2,2,2,2,1,1,3,3],
]
export const frameFor = (band, phase) => keys[band][Math.floor(fract(phase) * 12)]

// The generated sheet has variable margins. Register the bottom edge at the soles.
const lefts = [14, 286, 565, 835, 1115]
const tops = [4, 266, 539, 800, 1072]
const feet = [254, 528, 794, 1066, 1350]
export function cell(band, col) {
  return [lefts[col], tops[band], lefts[col + 1] - lefts[col], feet[band] - tops[band]]
}
