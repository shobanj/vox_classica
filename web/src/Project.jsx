import { useEffect, useState } from 'react'
import { api } from './api.js'
import Render from './Render.jsx'
import Reset from './Reset.jsx'
import Script from './Script.jsx'
import Setup from './Setup.jsx'
import Status from './Status.jsx'
import { tasksKey } from './tasks.jsx'

const MARKS = { done: ['✓', 'done'], part: ['◐', 'partly done'], stale: ['!', 'out of date'] }

const TABS = { '': 'Analysis', cast: 'Cast', narrator: 'Narrator', voices: 'Voices', pronunciation: 'Pronunciation', script: 'Script and sounds', render: 'Render' }

export default function Project({ id, tab = '', part, jobs }) {
  const [project, setProject] = useState(null)
  const [error, setError] = useState('')
  const [marks, setMarks] = useState({})
  const [changes, setChanges] = useState(0)
  const pushed = jobs?.[id]?.job
  // results change when a step ends, so read the project again then
  const when = `${pushed?.id}:${pushed?.state}:${pushed?.step_index}`

  useEffect(() => {
    api(`/projects/${id}`).then(setProject).catch((e) => setError(e.message))
  }, [id, when])

  // tab marks are read again after anything changes: a request from a screen, or a job moving on
  useEffect(() => {
    const changed = () => setChanges((n) => n + 1)
    window.addEventListener('studio-changed', changed)
    return () => window.removeEventListener('studio-changed', changed)
  }, [])
  const moved = tasksKey(jobs?.[id]?.tasks ?? project?.tasks ?? [])
  useEffect(() => {
    api(`/projects/${id}/progress`).then(setMarks).catch(() => setMarks({}))
  }, [id, when, moved, changes])

  if (!project) return error ? <p className="error" role="alert">{error}</p> : <p>Loading…</p>

  const job = pushed ?? project.job
  const { steps, results } = project

  const act = async (path) => {
    setError('')
    try {
      await api(path, { method: 'POST' })
    } catch (e) {
      setError(e.message)
    }
  }

  const state = job?.state
  const tasks = jobs?.[id]?.tasks ?? project.tasks
  const setting = state === 'done' && tab in TABS && tab !== ''
  return (
    <>
      <div className="head">
        <div>
          <h1>{project.title}</h1>
          <p>{project.author || 'Unknown author'}</p>
        </div>
        <Status job={job} />
      </div>
      {error && <p className="error" role="alert">{error}</p>}

      {state === 'done' && (
        <nav className="tabs">
          {Object.entries(TABS).map(([key, label]) => {
            const mark = MARKS[marks[key || 'analysis']]
            return (
              <a key={key} href={`#/project/${id}${key && `/${key}`}`} aria-current={(setting ? tab : '') === key ? 'page' : undefined}>
                {label}
                {mark && <span className={`mark ${marks[key || 'analysis']}`} title={mark[1]} aria-label={mark[1]}> {mark[0]}</span>}
              </a>
            )
          })}
        </nav>
      )}
      {setting && tab === 'render' ? <Render id={id} tasks={tasks} />
        : setting && tab === 'script' ? <Script id={id} number={Number(part) || 1} tasks={tasks} />
        : setting ? <Setup id={id} screen={tab} tasks={tasks} /> : (
      <>
      <section className="card">
        <h2>Analysis</h2>
        <ol className="steps">
          {steps.map((name, i) => {
            const finished = state === 'done' || i < (job?.step_index ?? 0)
            const current = !finished && i === job?.step_index && job?.step
            return (
              <li key={name} className={finished ? 'finished' : current ? 'current' : ''}>
                <span>{name}</span>
                <span className="note">{finished ? 'Done' : current ? '' : 'To do'}</span>
                {current && (
                  <div className="detail">
                    {state === 'running' && (job.total > 0
                      ? <progress value={job.done} max={job.total} aria-label={name} />
                      : <progress aria-label={name} />)}
                    <span>{job.message}{job.total > 1 ? ` (${job.done} of ${job.total})` : ''}</span>
                  </div>
                )}
              </li>
            )
          })}
        </ol>
        {state === 'queued' && <p>Waiting for its turn: one job runs at a time.</p>}
        {state === 'waiting' && (
          <p className="warning">The daily limit for free model calls is used up. It carries on by itself after{' '}
            {new Date(job.retry_at * 1000).toLocaleString()}.</p>
        )}
        {state === 'failed' && <p className="error">{job.error}</p>}
        {state === 'running' && job.request && <p>Stopping after the current item…</p>}
        <div className="row">
          {(state === 'running' || state === 'queued') && <button onClick={() => act(`/jobs/${job.id}/pause`)}>Pause</button>}
          {(state === 'paused' || state === 'waiting') && (
            <button className="primary" onClick={() => act(`/jobs/${job.id}/resume`)}>
              {state === 'waiting' ? 'Try now' : 'Resume'}
            </button>
          )}
          {['running', 'queued', 'paused', 'waiting'].includes(state) && <button onClick={() => act(`/jobs/${job.id}/cancel`)}>Stop</button>}
          {['failed', 'cancelled'].includes(state) && (
            <button className="primary" onClick={() => act(`/projects/${id}/analyse`)}>Try again</button>
          )}
        </div>
        {state === 'failed' && project.log && (
          <details><summary>Log</summary><pre>{project.log}</pre></details>
        )}
      </section>

      {results.parts.length > 0 && (
        <section className="card">
          <h2>{results.parts.length} {results.parts.length === 1 ? 'part' : 'parts'}</h2>
          <div className="scroll short">
            <table>
              <thead><tr><th>Part</th><th>Minutes</th><th>Starts at</th></tr></thead>
              <tbody>{results.parts.map((p) => <tr key={p.n}><td>{p.n}</td><td>{p.minutes}</td><td>{p.label}</td></tr>)}</tbody>
            </table>
          </div>
        </section>
      )}

      {results.cast.length > 0 && (
        <section className="card">
          <h2>{results.cast.length} characters</h2>
          <div className="scroll">
            <table>
              <thead><tr><th>Name</th><th>Role</th><th>Gender</th><th>Age</th><th>Accent</th></tr></thead>
              <tbody>
                {results.cast.map((c) => (
                  <tr key={c.tag}>
                    <td>{c.name}{c.aliases.length > 0 && <div className="note">{c.aliases.slice(0, 4).join(', ')}</div>}</td>
                    <td>{c.role}</td><td>{c.gender}</td><td>{c.age}</td><td>{c.accent}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {state === 'done' && (
        <section className="card">
          <p>{results.documents} letters, diaries and similar documents found. {results.words} words have a suggested
            pronunciation.</p>
          <p>Check the <a href={`#/project/${id}/cast`}>cast</a> next, then the narrator, voices and pronunciation.
            Then write and check each part's <a href={`#/project/${id}/script/1`}>script and sounds</a>,
            and <a href={`#/project/${id}/render`}>render</a> the audio.</p>
        </section>
      )}
      </>
      )}
      {state === 'done' && <Reset key={setting ? tab : ''} id={id} tab={setting ? tab : ''} tasks={tasks} />}
    </>
  )
}
