// The native host also verifies the main frame, origin and message fields.
export function desktopBridge(host,flags) {
  if(flags.live!=='1'||flags.desktop!=='1') return null
  const {platform}=flags
  if(!platform) return host.chrome?.webview??null
  const channel=platform==='linux'?host.codexDetective:
    platform==='macos'?host.webkit?.messageHandlers?.codexDetective:null
  if(!channel) return null
  return {
    platform,
    postMessage(value) { channel.postMessage(JSON.stringify(value)) },
    addEventListener(type,listener) {
      if(type==='message') host.addEventListener('codex-detective',listener)
    },
    removeEventListener(type,listener) {
      if(type==='message') host.removeEventListener('codex-detective',listener)
    },
  }
}
