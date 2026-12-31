import { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import Cast from './Cast.jsx'
import Narrator from './Narrator.jsx'
import Voices from './Voices.jsx'
import Words from './Words.jsx'

const SCREENS = { cast: Cast, narrator: Narrator, voices: Voices, pronunciation: Words }
const BUSY = ['queued', 'running', 'paused', 'waiting']

// Loads the book once for the four setup screens and keeps it current
export default function Setup({ id, screen, task }) {
  const [book, setBook] = useState(null)
  const [error, setError] = useState('')
  const base = `/projects/${id}`

  const load = useCallback(() => api(`${base}/book`).then(setBook).catch((e) => setError(e.message)), [base])
  useEffect(() => { load() }, [load, task?.id, task?.state])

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

  const busy = task && BUSY.includes(task.state)
  const Screen = SCREENS[screen]
  return (
    <>
      {error && <p className="error" role="alert">{error}</p>}
      {task && (busy || task.state === 'failed') && (
        <section className="card task" aria-live="polite">
          {busy ? (
            <>
              <strong>{task.step || 'Waiting for its turn'}</strong>
              {task.state === 'waiting' && <p className="warning">The daily limit for free model calls is used up.
                It carries on after the reset.</p>}
              {task.state === 'running' && (task.total > 0
                ? <progress value={task.done} max={task.total} /> : <progress />)}
              <p>{task.message}</p>
              <div className="row">
                <button onClick={() => api(`/jobs/${task.id}/cancel`, { method: 'POST' }).catch((e) => setError(e.message))}>
                  Stop
                </button>
              </div>
            </>
          ) : <p className="error">{task.step}: {task.error}</p>}
        </section>
      )}
      {!book ? (!error && <p>Loading…</p>) : <Screen book={book} send={send} base={`/api${base}`} busy={busy} />}
    </>
  )
}
