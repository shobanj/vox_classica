import { useState } from 'react'
import { api } from './api.js'
import { Progress, find } from './tasks.jsx'

export default function Voices({ book, send, base, busy, tasks }) {
  const [all, setAll] = useState(false)
  const [design, setDesign] = useState(null)          // { tag, description } while the description is being edited
  const [problem, setProblem] = useState('')

  const main = book.cast.filter((c) => c.narrator || c.mentions >= book.main_mentions || c.has_voice)
  const shown = all ? book.cast : main
  const without = main.filter((c) => !c.has_voice).length
  const name = (tag) => book.cast.find((c) => c.tag === tag)?.name || tag

  const redesign = async (tag) => {
    setProblem('')
    try {
      const { description } = await api(`${base.slice(4)}/voices/${tag}/description`)
      setDesign({ tag, description })
    } catch (e) {
      setProblem(e.message)
    }
  }
  const submit = async (e) => {
    e.preventDefault()
    if (await send('/tasks/design', 'POST', design)) setDesign(null)
  }

  return (
    <>
      {problem && <p className="error" role="alert">{problem}</p>}
      <section className="card">
        <div className="between">
          <h2>Voices</h2>
          <button className="primary" disabled={busy || !without || !book.has_library} onClick={() => send('/tasks/match')}>
            Choose voices for {without} without one
          </button>
        </div>
        <Progress task={find(tasks, 'match')} />
        {!book.has_library && <p className="warning">The free voice library has not been set up on this machine
          (data/voices/voices.db).</p>}
        {!book.can_design && <p>Designing new voices needs an ElevenLabs key in .env.</p>}
        <label className="switch">
          <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
          Show all {book.cast.length} characters, not only those named {book.main_mentions} times or more
        </label>
      </section>

      {shown.map((c) => (
        <section className="card" key={c.tag}>
          <div className="between">
            <div>
              <h2>{c.name}</h2>
              <p>{[c.gender, c.age || c.age_range, c.accent].filter(Boolean).join(', ')}</p>
            </div>
            {c.locked && <span className="chip ok">Locked</span>}
          </div>
          {c.shares && <p>Shares the voice of {name(c.shares)}.</p>}
          {c.has_voice
            ? <audio controls preload="none" aria-label={`Voice of ${c.name}`}
              src={`${base}/voices/${c.tag}/audio?v=${c.locked}`} />
            : <p>No voice yet.</p>}
          <div className="row">
            <button disabled={busy || !book.has_library || c.locked}
              onClick={() => send('/tasks/another', 'POST', { tag: c.tag })}>Find others</button>
            <button disabled={busy || !book.can_design || c.locked} onClick={() => redesign(c.tag)}>
              {c.has_voice ? 'Redesign' : 'Design'}
            </button>
            {c.has_voice && (
              <button disabled={busy} onClick={() => send(`/voices/${c.tag}/lock`, 'POST', { locked: !c.locked })}>
                {c.locked ? 'Unlock' : 'Lock'}
              </button>
            )}
          </div>
          <Progress task={find(tasks, ['another', 'design'], { tag: c.tag })} />
          {design?.tag === c.tag && (
            <form onSubmit={submit} className="stack">
              <label>Description of the voice
                <textarea rows={5} maxLength={900} value={design.description}
                  onChange={(e) => setDesign({ ...design, description: e.target.value })} />
              </label>
              <p>This uses ElevenLabs credits.</p>
              <div className="row">
                <button className="primary" disabled={busy}>Design three voices</button>
                <button type="button" onClick={() => setDesign(null)}>Cancel</button>
              </div>
            </form>
          )}
          {c.candidates.items && (
            <div className="stack offer">
              <strong>On offer. The current voice stays until you pick one.</strong>
              {c.candidates.items.map((item) => (
                <div className="row middle" key={item.n}>
                  <audio controls preload="none" aria-label={`Offered voice ${item.n + 1}`}
                    src={`${base}/voices/${c.tag}/candidates/${item.n}`} />
                  <span className="note">{item.note}</span>
                  <button disabled={busy} onClick={() => send(`/voices/${c.tag}/choose`, 'POST', { number: item.n })}>
                    Use this voice
                  </button>
                </div>
              ))}
              <div className="row">
                <button onClick={() => send(`/voices/${c.tag}/discard`)}>Keep the current voice</button>
              </div>
            </div>
          )}
        </section>
      ))}
    </>
  )
}
