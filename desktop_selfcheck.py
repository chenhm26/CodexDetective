"""Drive only the in-memory WebKit page backed by the synthetic session."""

probe = """(() => {
  const find = s => document.querySelector(s)
  if (find('.mini .restore')) {
    if (innerWidth > 400) return
    window.miniChecked = true
    find('.mini .restore').click()
    return
  }
  if (!find('.instrument') || !find('footer')?.textContent.includes('上次更新')) return
  if (!window.miniChecked) {
    find('.mini-button')?.click()
    return
  }
  if (innerWidth < 760) return
  if (find('.raw-fields')?.textContent.includes('selfcheck-response')) return 'ready'
  if (find('.raw-records')) return
  if (find('.pin-tool[aria-pressed=true]')) find('.tool-choice')?.click()
  else if (find('.pin-tool')) {
    if (!window.pinning) { window.pinning = true; find('.pin-tool').click() }
  } else if (window.guideChecked) find('.desktop-tools')?.click()
  else if (find('.capture-guide')) {
    const linux = find('#root').dataset.platform === 'linux'
    if (!find('.capture-guide').textContent.includes(linux ? '导入回包' : '⌘Q')) return
    window.guideChecked = true
    find('.tool-close').click()
  } else find('.capture-entry')?.click()
})()"""
