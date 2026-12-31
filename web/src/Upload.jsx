import { useEffect, useState } from 'react'
import { api } from './api.js'

export default function Upload() {
  const [file, setFile] = useState(null)
  const [cover, setCover] = useState(null)
  const [info, setInfo] = useState(null)
  const [count, setCount] = useState(0)          // 0 = let the server suggest
  const [fields, setFields] = useState({ title: '', author: '', narration: 'expressive', scene_transition: 'chime' })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const set = (name) => (e) => setFields((f) => ({ ...f, [name]: e.target.value }))

  const choose = (e) => {
    setFile(e.target.files[0] || null)
    setInfo(null)
    setCount(0)
    setError('')
    setFields((f) => ({ ...f, title: '', author: '' }))      // the new file supplies its own
  }

  // Ask what the text would become, again when the number of parts settles
  useEffect(() => {
    if (!file) return
    let current = true
    const timer = setTimeout(async () => {
      const form = new FormData()
      form.append('file', file)
      form.append('count', count)
      try {
        const next = await api('/preview', { method: 'POST', body: form })
        if (!current) return
        setInfo(next)
        setFields((f) => ({ ...f, title: f.title || next.title, author: f.author || next.author }))
      } catch (e) {
        if (current) setError(e.message)
      }
    }, 250)
    return () => { current = false; clearTimeout(timer) }
  }, [file, count])

  const submit = async (e) => {
    e.preventDefault()
    setBusy(true)
    setError('')
    const form = new FormData()
    form.append('file', file)
    if (cover) form.append('cover', cover)
    Object.entries(fields).forEach(([k, v]) => form.append(k, v))
    form.append('count', count || info.count)
    try {
      const { id } = await api('/projects', { method: 'POST', body: form })
      location.hash = `#/project/${id}`
    } catch (err) {
      setError(err.message)
      setBusy(false)
    }
  }

  return (
    <form onSubmit={submit}>
      <div className="head">
        <div>
          <h1>Upload a story</h1>
          <p>Plain text. Parts break at chapter or section ends where possible.</p>
        </div>
        <button className="primary" disabled={!info || busy}>{busy ? 'Uploading…' : 'Start processing'}</button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}

      <section className="card">
        <label>Story (.txt)<input type="file" accept=".txt,text/plain" onChange={choose} required /></label>
        {info && <p><strong>{info.words.toLocaleString()} words</strong>, about {info.minutes < 120
          ? `${info.minutes} minutes` : `${(info.minutes / 60).toFixed(1)} hours`} of audio.</p>}
        {file && !info && !error && <p>Reading the text…</p>}
      </section>

      {info && (
        <>
          <section className="card">
            <h2>Parts</h2>
            {info.max_parts > info.min_parts && (
              <label>Number of parts
                <input type="range" min={info.min_parts} max={info.max_parts} value={count || info.count}
                  onChange={(e) => setCount(Number(e.target.value))} />
              </label>
            )}
            <p>
              <strong>{info.parts} {info.parts === 1 ? 'part' : 'parts'}</strong>
              {info.parts > 1 ? ` of ${info.shortest} to ${info.longest} minutes.` : ` of ${info.longest} minutes.`}
              {info.min_parts > 1 && ` At least ${info.min_parts}, which keeps parts under 45 minutes.`}
            </p>
          </section>

          <section className="card fields">
            <label>Title<input value={fields.title} onChange={set('title')} maxLength={120} required /></label>
            <label>Author<input value={fields.author} onChange={set('author')} maxLength={120} /></label>
            <label>Narration
              <select value={fields.narration} onChange={set('narration')}>
                <option value="expressive">Expressive</option>
                <option value="selective">Selective</option>
                <option value="off">Off</option>
                <option value="all">All</option>
              </select>
            </label>
            <label>Scene change
              <select value={fields.scene_transition} onChange={set('scene_transition')}>
                <option value="chime">Chime</option>
                <option value="pause">Pause</option>
                <option value="none">None</option>
              </select>
            </label>
            <label>Cover (optional)
              <input type="file" accept="image/png,image/jpeg" onChange={(e) => setCover(e.target.files[0] || null)} />
            </label>
          </section>
        </>
      )}
    </form>
  )
}
