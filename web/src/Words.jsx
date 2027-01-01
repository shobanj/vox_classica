import { useState } from 'react'
import PlayButton from './PlayButton.jsx'
import { Saved } from './fields.jsx'
import { Trouble, active, find } from './tasks.jsx'

const STATUS = { waiting: 'Waiting', changed: 'Changed, not heard', approved: 'Approved', rejected: 'Rejected' }
const PAGE = 50

export default function Words({ book, send, base, tasks }) {
  const [filter, setFilter] = useState('all')
  const [limit, setLimit] = useState(PAGE)

  const shown = book.words.filter((w) => filter === 'all' || w.status === filter)
  const count = (s) => book.words.filter((w) => w.status === s).length
  const heard = book.words.filter((w) => w.heard && ['waiting', 'changed'].includes(w.status)).length

  return (
    <section className="card">
      <div className="between">
        <h2>{book.words.length} words</h2>
        <button disabled={!heard} onClick={() => send('/words-approve-heard')}>Approve all heard ({heard})</button>
      </div>
      <p>Only approved words change the audio. A rejected word is read as written.</p>
      <div className="row" role="group" aria-label="Show">
        {['all', ...Object.keys(STATUS)].map((key) => (
          <button key={key} className={filter === key ? 'on' : ''} aria-pressed={filter === key}
            onClick={() => { setFilter(key); setLimit(PAGE) }}>
            {key === 'all' ? 'All' : `${STATUS[key]} (${count(key)})`}
          </button>
        ))}
      </div>
      <div className="scroll">
        <table className="edit">
          <thead><tr><th>Word</th><th>Say it as</th><th>Status</th><th>Listen</th><th /></tr></thead>
          <tbody>
            {shown.slice(0, limit).map((w) => {
              const path = `/words/${encodeURIComponent(w.term)}`
              const job = find(tasks, 'hear', { term: w.term })
              return (
                <tr key={w.term}>
                  <td><strong>{w.term}</strong><div className="note">{w.sample}</div></td>
                  <td>
                    <Saved value={w.respelling} label={`Respelling of ${w.term}`}
                      onSave={(respelling) => send(path, 'PATCH', { respelling })} />
                  </td>
                  <td><span className={`chip ${w.status === 'approved' ? 'ok' : w.status === 'changed' ? 'warn' : ''}`}>
                    {STATUS[w.status]}</span></td>
                  <td>
                    <PlayButton label={w.term} working={active(job)}
                      // a server started before "recorded" existed only says what has been heard
                      src={(w.recorded ?? w.heard) ? `${base}${path}/audio?v=${encodeURIComponent(w.respelling)}` : ''}
                      make={() => send('/tasks/hear', 'POST', { term: w.term })}
                      onPlay={() => { if (!w.heard) send(`${path}/heard`) }} />
                    <Trouble task={job} />
                  </td>
                  <td>
                    <div className="row">
                      <button disabled={w.status === 'approved'}
                        onClick={() => send(path, 'PATCH', { status: 'approved' })}>Approve</button>
                      <button disabled={w.status === 'rejected'}
                        onClick={() => send(path, 'PATCH', { status: 'rejected' })}>Reject</button>
                    </div>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {shown.length > limit && <button onClick={() => setLimit(limit + PAGE)}>Show {PAGE} more</button>}
    </section>
  )
}
