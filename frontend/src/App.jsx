import { useEffect, useState } from 'react'
import { EngineLab } from './EngineLab'

export default function App() {
  const [dark, setDark] = useState(() => localStorage.getItem('theme') === 'dark')
  useEffect(() => { document.documentElement.dataset.theme = dark ? 'dark' : 'light'; localStorage.setItem('theme', dark ? 'dark' : 'light') }, [dark])
  return <>
    <header className="bar"><a className="brand" href="#/"><i aria-hidden="true" />labukDB Lab</a>
      <button className="theme" style={{ marginLeft: 'auto' }} onClick={() => setDark(!dark)}>{dark ? 'Light' : 'Dark'}</button></header>
    <EngineLab />
  </>
}
