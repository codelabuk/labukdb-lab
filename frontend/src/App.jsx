import { useEffect, useState } from 'react'
import { EngineLab } from './EngineLab'

export default function App() {
  const [dark, setDark] = useState(() => localStorage.getItem('theme') !== 'light')
  useEffect(() => { document.documentElement.dataset.theme = dark ? 'dark' : 'light'; localStorage.setItem('theme', dark ? 'dark' : 'light') }, [dark])
  return <EngineLab theme={<button className="theme" onClick={() => setDark(!dark)} aria-label={dark ? 'Use the light theme' : 'Use the dark theme'}>{dark ? '☀' : '☾'}</button>} />
}
