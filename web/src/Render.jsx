import { useCallback, useEffect, useState } from 'react'
import CreditsAlert from './Credits.jsx'
import PlayButton from './PlayButton.jsx'
import { api } from './api.js'
import { Making, Progress, TaskBar, active, find, fraction, isBusy, tasksKey } from './tasks.jsx'

const STATES = {
  unwritten: ['No script yet', ''], not_made: ['Not made', ''], ready: ['Ready', 'ok'], out_of_date: ['Out of date', 'warn'],
}

export default function Render({ id, tasks }) {
  const [parts, setParts] = useState(null)
  const [error, setError] = useState('')
  const [checking, setChecking] = useState(false)
  const [asking, setAsking] = useState(null)            // { number, all, names } while a warning is up
  const base = `/projects/${id}`

  const load = useCallback(async () => {
    setChecking(true)
    try {
      setParts(await api(`${base}/render`))
    } catch (e) {
      setError(e.message)
    }
    setChecking(false)
  }, [base])
  const changed = tasksKey(tasks)
  useEffect(() => { load() }, [load, changed])

  const make = async (number, all = false, agreed = false) => {
    setError('')
    const designs = (parts || []).filter((p) => (all ? p.state !== 'unwritten' && p.state !== 'ready' : p.n === number))
    const names = [...new Set(designs.filter((p) => p.designs).flatMap((p) => p.needs_voice))]
    if (names.length && !agreed) return setAsking({ number, all, names })
    setAsking(null)
    try {
      await api(`${base}/parts/${number}/tasks/render`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ all }),
      })
    } catch (e) {
      setError(e.message)
    }
  }

  const busy = isBusy(tasks)
  const due = (parts || []).filter((p) => p.state === 'not_made' || p.state === 'out_of_date')
  const sum = (key) => due.reduce((n, p) => n + p[key], 0)
  const whole = find(tasks, 'render', { part: 0 })

  return (
    <>
      {!parts ? (!error && <p>Checking what needs to be made…</p>) : (
        <>
          <section className="card">
            <div className="between">
              <h2>Audio</h2>
              {parts.length > 1 && due.length > 0 && (
                <button className="primary" disabled={busy || checking} onClick={() => make(1, true)}>
                  Make {due.length} {due.length === 1 ? 'part' : 'parts'}
                </button>
              )}
            </div>
            <p>{due.length
              ? `${sum('to_voice')} lines to speak (${sum('characters').toLocaleString()} characters). Lines already spoken are reused.`
              : parts.some((p) => p.state === 'unwritten') ? 'Every written part is up to date.' : 'Everything is up to date.'}
              {checking && ' Checking again…'}</p>
            {asking?.all && (
              <CreditsAlert base={base} names={asking.names} onCancel={() => setAsking(null)}
                onConfirm={() => make(asking.number, true, true)} />
            )}
            <Progress task={whole} />
          </section>

          {parts.map((p) => {
            const task = find(tasks, 'render', { part: p.n })
            const [label, tone] = STATES[p.state]
            const audio = `/api${base}/parts/${p.n}/audio`
            const made = p.state === 'ready' || p.state === 'out_of_date'
            // the job for this part, or the job for all of them while it is on this one
            const making = active(task) ? task
              : active(whole) && whole.step.endsWith(`of part ${p.n}`) ? whole : null
            return (
              <section className="card" key={p.n}>
                <div className="between">
                  <div>
                    <h2>{parts.length > 1 ? `Part ${p.n}` : 'The whole story'}</h2>
                    <p>{parts.length > 1 ? `${p.label}, ` : ''}about {p.minutes} minutes</p>
                  </div>
                  <span className={`chip ${tone}`}>{label}</span>
                </div>
                {p.state === 'unwritten'
                  ? <p><a href={`#/project/${id}/script/${p.n}`}>Write its script</a> first.</p>
                  : p.to_voice > 0 && <p>{p.to_voice} of {p.lines} lines to speak.</p>}
                {p.needs_voice.length > 0 && (
                  <p>{p.needs_voice.join(', ')} will get a new voice when you make this,{' '}
                    {p.designs ? 'designed with ElevenLabs (uses credits)' : 'from the free library'}. To choose it
                    yourself, use the <a href={`#/project/${id}/voices`}>Voices</a> tab first.</p>
                )}
                {p.state !== 'unwritten' && <div className="row middle">
                  <PlayButton seek label={parts.length > 1 ? `part ${p.n}` : 'the story'} disabled={busy || checking}
                    working={Boolean(making)} progress={fraction(making)}
                    src={made ? `${audio}?v=${p.made}` : ''}
                    make={p.state === 'not_made' ? () => make(p.n) : undefined} />
                  {p.state === 'out_of_date' && !making && (
                    <button disabled={busy || checking} onClick={() => make(p.n)}>Rebuild</button>
                  )}
                  {made && <a href={`${audio}?download=true`}>Download MP3</a>}
                </div>}
                {p.state === 'out_of_date' && <p className="note">This is the earlier version, until you rebuild it.</p>}
                {asking && !asking.all && asking.number === p.n && (
                  <CreditsAlert base={base} names={asking.names} onCancel={() => setAsking(null)}
                    onConfirm={() => make(p.n, false, true)} />
                )}
                {(making || task?.state === 'failed') && <Making task={making || task} />}
              </section>
            )
          })}
        </>
      )}
      <TaskBar tasks={tasks} error={error} onClear={() => setError('')} />
    </>
  )
}
