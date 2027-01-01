// Progress of the smaller jobs: shown beside the thing being worked on, and in a bar pinned to the bottom of the window.
import { api } from './api.js'

const BUSY = ['queued', 'running', 'paused', 'waiting']
const QUICK = ['hear', 'preview']                 // these do not stop other changes

export const isBusy = (tasks) => tasks.some((t) => BUSY.includes(t.state) && !QUICK.includes(t.kind))
export const tasksKey = (tasks) => tasks.map((t) => `${t.id}:${t.state}`).join()
export const active = (task) => Boolean(task) && BUSY.includes(task.state)

// The newest job about one thing: find(tasks, ['another', 'design'], { tag })
export const find = (tasks, kinds, payload = {}) => tasks.findLast((t) =>
  [kinds].flat().includes(t.kind) && Object.entries(payload).every(([k, v]) => t.payload[k] === v))

const act = (task, action) => api(`/jobs/${task.id}/${action}`, { method: 'POST' }).catch(() => {})
const stop = (task) => act(task, 'cancel')

// Long jobs can be paused: what is finished is kept, and Resume carries on from there
function Pause({ task }) {
  if (!['render', 'script'].includes(task.kind)) return null
  if (task.state === 'running' || task.state === 'queued') return <button onClick={() => act(task, 'pause')}>Pause</button>
  if (task.state === 'paused') return <button className="primary" onClick={() => act(task, 'resume')}>Resume</button>
  return null
}

// What a recording job has to say beside its round button: why it failed, or why it is taking a while
export function Trouble({ task }) {
  if (!task || !['failed', 'waiting'].includes(task.state)) return null
  return (
    <span className="row middle">
      <State task={task} />
      <button onClick={() => stop(task)}>{task.state === 'failed' ? 'Dismiss' : 'Stop'}</button>
    </span>
  )
}

// The audio of a part being made: a line of text with Pause and Stop. The round button shows how far it has got.
export function Making({ task }) {
  const now = task.steps.find((s) => s.state === 'running' && s.label !== 'Parts finished')
  const doing = task.state === 'queued' ? 'Waiting for its turn' : task.state === 'paused' ? 'Paused'
    : now ? `${now.label}${now.total > 0 ? `, ${now.done} of ${now.total}` : ''}` : task.step || 'Starting'
  return (
    <div className="row middle" id={`task-${task.id}`} aria-live="polite">
      <span>{task.state === 'failed' ? '' : doing}</span>
      {task.state === 'failed' || task.state === 'waiting' ? <Trouble task={task} /> : (
        <>
          <Pause task={task} />
          <button onClick={() => stop(task)}>Stop</button>
        </>
      )}
    </div>
  )
}

export function fraction(task) {
  const now = task?.steps.find((s) => s.state === 'running' && s.label !== 'Parts finished')
  return now?.total > 0 ? now.done / now.total : null
}

// "Direct the dialogue (step 2 of 5)", for the one-line bar
function current(task) {
  const activities = task.steps.filter((s) => s.label !== 'Parts finished')
  const i = activities.findIndex((s) => s.state === 'running')
  return i < 0 ? '' : `: ${activities[i].label} (step ${i + 1} of ${activities.length})`
}

function State({ task }) {
  if (task.state === 'failed') return <span className="error">{task.step}: {task.error}</span>
  if (task.state === 'waiting') return <span className="warning">The daily limit for free model calls is used up. It
    carries on after the reset.</span>
  return (
    <>
      <strong>{task.state === 'queued' ? 'Waiting for its turn' : (task.step || 'Starting') + current(task)}</strong>
      {task.state === 'running' && (task.total > 0
        ? <progress value={task.done} max={task.total} /> : <progress />)}
      {task.message && <span className="note">{task.message}</span>}
    </>
  )
}

// The activities of a longer job, ticked off as they finish
function Checklist({ task }) {
  return (
    <ol className="checklist">
      {task.steps.map((s) => (s.label === 'Parts finished' ? (
        // a count across the parts, set apart so that it does not read as one of the steps
        <li key={s.label} className="overall">
          <span />
          <span>All parts</span>
          <progress value={s.done} max={s.total} />
          <span className="note">{s.done} of {s.total}</span>
        </li>
      ) : (
        <li key={s.label} className={s.state}>
          <span aria-label={s.state}>{{ done: '✓', running: '▶', skipped: '–' }[s.state] || '○'}</span>
          <span>{s.label}</span>
          {s.state === 'done' ? <progress value={1} max={1} />
            : s.state === 'running' ? (s.total > 0 ? <progress value={s.done} max={s.total} />
              : <progress {...(task.state === 'running' ? {} : { value: 0 })} />)
              : <progress value={0} max={1} />}
          <span className="note">{s.total > 1 ? `${s.state === 'done' ? s.total : s.done} of ${s.total}` : ''}</span>
        </li>
      )))}
    </ol>
  )
}

export function Progress({ task }) {
  if (!task) return null
  if (task.steps.length > 0 && task.state !== 'failed') return (
    <div id={`task-${task.id}`} aria-live="polite">
      <div className="progress">
        <strong>{task.state === 'queued' ? 'Waiting for its turn' : task.step}
          {task.state === 'paused' && ' (paused)'}</strong>
        <Pause task={task} />
        <button onClick={() => stop(task)}>Stop</button>
      </div>
      {task.state === 'waiting' && <State task={task} />}
      <Checklist task={task} />
    </div>
  )
  return (
    <div className="progress" id={`task-${task.id}`} aria-live="polite">
      <State task={task} />
      <button onClick={() => stop(task)}>{task.state === 'failed' ? 'Dismiss' : 'Stop'}</button>
    </div>
  )
}

export function TaskBar({ tasks, error, onClear }) {
  const long = tasks.filter((t) => !QUICK.includes(t.kind))    // a recording shows its progress on its own button
  const task = long.find((t) => t.state === 'running') || long.find((t) => active(t))
    || long.findLast((t) => t.state === 'failed')
  if (!task && !error) return null
  const others = long.filter((t) => active(t) && t !== task).length
  const show = () => document.getElementById(`task-${task.id}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  return (
    <div className="taskbar" role="status">
      {error && (
        <div className="progress">
          <span className="error" role="alert">{error}</span>
          <button onClick={onClear}>Dismiss</button>
        </div>
      )}
      {task && (
        <div className="progress">
          <State task={task} />
          {others > 0 && <span className="note">{others} more waiting</span>}
          <button onClick={show}>Show</button>
          <button onClick={() => stop(task)}>{task.state === 'failed' ? 'Dismiss' : 'Stop'}</button>
        </div>
      )}
    </div>
  )
}
