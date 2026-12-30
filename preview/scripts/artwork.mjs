import {readFileSync} from 'node:fs'

export const cloudArt=['cloud-base.webp','cloud-heads.webp','cloud-parts.webp','cloud-detail.webp','cloud-collar.webp']
export const weekArt=['week-sun.webp','week-cloud.webp']
export const offlineArt=['monitor.png','dragon.png','detective.png','lens-frame.webp','lens-expressions.webp',
  ...weekArt,...cloudArt]

export function embeddedImage(name){
  const mime=name.endsWith('.webp')?'image/webp':'image/png'
  const bytes=readFileSync(new URL('../public/'+name,import.meta.url))
  return 'data:'+mime+';base64,'+bytes.toString('base64')
}

export function embedArtwork(script,names){
  for(const name of names){
    const path='./'+name
    if(!script.includes(path)) throw new Error('找不到动画素材 '+name)
    script=script.replaceAll(path,embeddedImage(name))
  }
  return script
}
