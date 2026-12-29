import {mkdirSync, readFileSync, writeFileSync} from 'node:fs'

const root = new URL('../dist/client/', import.meta.url)
const read = path => readFileSync(new URL(path, root),'utf8')
const template=read('index.html')
const js=template.match(/src="\/(assets\/[^"]+\.js)"/)[1]
const css=template.match(/href="\/(assets\/[^"]+\.css)"/)[1]
function page(html,script) {
  return html.replace(/<script type="module".*?<\/script>/,()=>'<script type="module">'+script.replaceAll('</script','<\\/script')+'</script>')
    .replace(/<link rel="stylesheet".*?>/,()=>'<style>'+read(css)+'</style>')
}
const out = new URL('../exports/', import.meta.url)
mkdirSync(out,{recursive:true})
let script=read(js)
// The desktop requests the artwork separately after the first render.
writeFileSync(new URL('desktop.html',out),page(template,script))
let html=template
for (const name of ['monitor.png','dragon.png','detective.png','lens-frame.webp','lens-expressions.webp']) {
  const path='./'+name
  if (!script.includes(path)) throw new Error('找不到动画素材 '+name)
  const mime=name.endsWith('.webp')?'image/webp':'image/png'
  const data='data:'+mime+';base64,'+readFileSync(new URL(name,root)).toString('base64')
  if(name==='detective.png') html=html.replace('/detective.png',data)
  script=script.replaceAll(path,data)
}
writeFileSync(new URL('白发龙娘-调速预览.html',out),page(html,script))
