import { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import Cast from './Cast.jsx'
import Narrator from './Narrator.jsx'
import { TaskBar, isBusy, tasksKey } from './tasks.jsx'
import Voices from './Voices.jsx'
import Words from './Words.jsx'

const SCREENS = { cast: Cast, narrator: Narrator, voices: Voices, pronunciation: Words }

// Loads the book once for the four setup screens and keeps it current
export default function Setup({ id, screen, tasks }) {
  const [book, setBook] = useState(null)
  const [error, setError] = useState('')
  const base = `/projects/${id}`

  const load = useCallback(() => api(`${base}/book`).then(setBook).catch((e) => setError(e.message)), [base])
  const changed = tasksKey(tasks)
  useEffect(() => { load() }, [load, changed])

  // Every change goes through here: send it, show any refusal, then read the book again
  const send = useCallback(async (path, method = 'POST', body) => {
    setError('')
    try {
      await api(base + path, {
        method,
        headers: body ? { 'Content-Type': 'application/json' } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      })
      await load()
      return true
    } catch (e) {
      setError(e.message)
      return false
    }
  }, [base, load])

  const busy = isBusy(tasks)
  const Screen = SCREENS[screen]
  return (
    <>
      {!book ? (!error && <p>Loading…</p>)
        : <Screen book={book} send={send} base={`/api${base}`} busy={busy} tasks={tasks} />}
      <TaskBar tasks={tasks} error={error} onClear={() => setError('')} />
    </>
  )
}
