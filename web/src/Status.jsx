const LABELS = {
  queued: 'Queued', running: 'Analysing', paused: 'Paused', waiting: 'Waiting for quota', done: 'Analysed',
  failed: 'Failed', cancelled: 'Stopped',
}

export default function Status({ job }) {
  if (!job) return <span className="chip">Not started</span>
  const kind = job.state === 'done' ? 'ok' : ['failed', 'waiting', 'paused'].includes(job.state) ? 'warn' : ''
  return <span className={`chip ${kind}`}>{LABELS[job.state] || job.state}</span>
}
