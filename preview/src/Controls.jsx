import { useId, useLayoutEffect, useRef, useState } from 'react'
import { Button, Segmented, Toggle, f7 } from 'framework7-react'

export function Segments({label,options,value,onChange,className=''}) {
  return <Segmented strong className={'ranges '+className} role="group" aria-label={label}>
    {options.map(([id,text,hint])=><Button type="button" key={id} active={id===value}
      aria-pressed={id===value} onClick={event=>onChange(id,event)}>
      <span title={hint}>{text}</span>
    </Button>)}
  </Segmented>
}

export function SwitchRow({label,description,icon:Icon,checked,onChange}) {
  const id=useId()
  return <div className="switch-row">
    <label htmlFor={id}>
      {Icon&&<Icon aria-hidden="true"/>}
      <span>{label}{description&&<small>{description}</small>}</span>
    </label>
    <Toggle defaultChecked={checked} onChange={event=>onChange(event.target.checked)}
      ref={({el})=>{
        // Framework7 exposes the outer label. Bind the visible caption to the actual checkbox.
        const input=el?.querySelector('input')
        if(input) {
          input.id=id
          input.setAttribute('aria-label',label)
          // Reflect tray changes and rejected saves without firing another change or losing focus.
          if(input.checked!==checked) input.checked=checked
        }
      }}/>
  </div>
}

const {runtime,platform}=document.getElementById('root').dataset
const nativeAppearance=runtime==='rust'||['macos','linux'].includes(platform)
const appearanceKey='detective.appearance'
function loadAppearance() {
  try {
    const {settings}=document.getElementById('root').dataset
    const saved=nativeAppearance?JSON.parse(settings||'{}').appearance:localStorage.getItem(appearanceKey)
    if(saved==='dark'||saved==='light') return saved
  } catch (error) {
    console.warn('无法读取外观偏好',error)
  }
  return 'auto'
}
export const initialAppearance=loadAppearance()
export const darkMode=value=>value==='auto'?'auto':value==='dark'

export function useAppearance({prefs,updatePrefs}) {
  const [local,setLocal]=useState(initialAppearance)
  const value=nativeAppearance?(prefs.appearance??'auto'):local
  // Framework7 applies initialAppearance on startup. Keep the theme and the
  // selected button in sync even if a failed save arrives after the panel closes.
  const applied=useRef(initialAppearance)
  useLayoutEffect(()=>{
    if(applied.current===value) return
    f7.setDarkMode(darkMode(value))
    applied.current=value
  },[value])
  return [value,nativeAppearance?appearance=>updatePrefs({appearance}):setLocal]
}

export function Appearance({value,setValue}) {
  const [temporary,setTemporary]=useState(false)
  function change(next) {
    if(next===value) return
    setValue(next)
    if(nativeAppearance) return
    try {
      localStorage.setItem(appearanceKey,next)
      setTemporary(false)
    } catch {
      setTemporary(true)
    }
  }
  return <>
    <div className="appearance">
      外观
      <Segments label="外观" value={value} onChange={change}
        options={[[ 'auto','跟随系统' ],['light','浅色'],['dark','深色']]}/>
    </div>
    {temporary&&<p role="status">外观仅在本次打开时生效。</p>}
  </>
}
