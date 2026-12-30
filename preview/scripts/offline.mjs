import {mkdirSync, readFileSync, writeFileSync} from 'node:fs'
import {offlineArt, embeddedImage, embedArtwork} from './artwork.mjs'

const root = new URL('../dist/client/', import.meta.url)
const read = path => readFileSync(new URL(path, root),'utf8')
const template=read('index.html')
const js=template.match(/src="\/(assets\/[^"]+\.js)"/)[1]
const css=template.match(/href="\/(assets\/[^"]+\.css)"/)[1]
function page(html,script,style) {
  return html.replace(/<script type="module".*?<\/script>/,()=>'<script type="module">'+script.replaceAll('</script','<\\/script')+'</script>')
    .replace(/<link rel="stylesheet".*?>/,()=>style)
}
const out = new URL('../exports/', import.meta.url)
mkdirSync(out,{recursive:true})
let script=read(js)
// Ship the stylesheet in the existing compressed module. Install it before
// React measures the first frame, without an extra request at launch.
const style=read(css)
const setup='document.head.appendChild(document.createElement("style")).textContent='+JSON.stringify(style)+';\n'
writeFileSync(new URL('desktop.html',out),page(template,setup+script,''))
const html=template.replace('/detective.png',embeddedImage('detective.png'))
script=embedArtwork(script,offlineArt)
writeFileSync(new URL('白发龙娘-调速预览.html',out),page(html,script,'<style>'+style+'</style>'))
