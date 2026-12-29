// The native host also verifies the main frame, origin and message fields.
export function desktopBridge(host,flags) {
  if(flags.live!=='1'||flags.desktop!=='1') return null
  if(flags.platform!=='macos') return host.chrome?.webview??null
  const channel=host.webkit?.messageHandlers?.codexDetective
  if(!channel) return null
  return {
    platform:'macos',
    postMessage(value) { channel.postMessage(JSON.stringify(value)) },
    addEventListener(type,listener) {
      if(type==='message') host.addEventListener('codex-detective',listener)
    },
    removeEventListener(type,listener) {
      if(type==='message') host.removeEventListener('codex-detective',listener)
    },
  }
}
