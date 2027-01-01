import { useState } from 'react'
import { api } from './api.js'
import CreditsAlert from './Credits.jsx'
import PlayButton from './PlayButton.jsx'
import { Progress, Trouble, active, find } from './tasks.jsx'

export default function Voices({ book, send, base, busy, tasks }) {
  const [all, setAll] = useState(false)
  const [design, setDesign] = useState(null)          // { tag, description } while the description is being edited
  const [problem, setProblem] = useState('')
  const [confirm, setConfirm] = useState(false)

  const designing = book.voice_source === 'design'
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
          {designing ? book.to_design.length > 0 && (
            <button className="primary" disabled={busy || confirm} onClick={() => setConfirm(true)}>
              Design {book.to_design.length} {book.to_design.length === 1 ? 'voice' : 'voices'}
            </button>
          ) : without > 0 && (
            <button className="primary" disabled={busy || !book.has_library} onClick={() => send('/tasks/match')}>
              Look up {without} {without === 1 ? 'voice' : 'voices'}
            </button>
          )}
        </div>
        <fieldset className="stack">
          <legend>Where new voices come from</legend>
          {[['design', 'Design voices with ElevenLabs (uses credits)', !book.can_design],
            ['library', 'Look up voices in the free Common Voice library', !book.has_library]].map(([value, label, off]) => (
            <label className="switch" key={value}>
              <input type="radio" name="source" checked={book.voice_source === value} disabled={busy || off}
                onChange={() => { setConfirm(false); send('/voice-source', 'PUT', { source: value }) }} />
              {label}
            </label>
          ))}
          <p className="note">This also applies to speakers who still have no voice when you make the audio.</p>
        </fieldset>
        {confirm && designing && book.to_design.length > 0 && (
          <CreditsAlert base={base.slice(4)} names={book.to_design} onCancel={() => setConfirm(false)}
            onConfirm={() => { setConfirm(false); send('/tasks/design_all') }} />
        )}
        {designing && book.to_design.length > 0 && !confirm && (
          <p>{book.to_design.join(', ')} {book.to_design.length === 1 ? 'has' : 'have'} no designed voice yet. Designing
            replaces any free voice, except a locked one.</p>
        )}
        <Progress task={find(tasks, ['match', 'design_all'])} />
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
          <div className="row middle">
            <PlayButton label={`the voice of ${c.name}`} disabled={busy || c.locked}
              working={active(find(tasks, ['another', 'design'], { tag: c.tag }))}
              src={c.has_voice ? `${base}/voices/${c.tag}/audio?v=${c.version}` : ''}
              make={designing ? (book.can_design ? () => redesign(c.tag) : undefined)
                : (book.has_library ? () => send('/tasks/another', 'POST', { tag: c.tag }) : undefined)} />
            {!c.has_voice && <p>No voice yet.</p>}
            <button disabled={busy || !book.has_library || c.locked}
              onClick={() => send('/tasks/another', 'POST', { tag: c.tag })}>Find free voices</button>
            <button disabled={busy || !book.can_design || c.locked} onClick={() => redesign(c.tag)}>
              {c.has_voice ? 'Redesign' : 'Design'} (credits)
            </button>
            {c.has_voice && (
              <button disabled={busy} onClick={() => send(`/voices/${c.tag}/lock`, 'POST', { locked: !c.locked })}>
                {c.locked ? 'Unlock' : 'Lock'}
              </button>
            )}
          </div>
          <Trouble task={find(tasks, ['another', 'design'], { tag: c.tag })} />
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
                  <PlayButton label={`offered voice ${item.n + 1} for ${c.name}`}
                    src={`${base}/voices/${c.tag}/candidates/${item.n}?v=${encodeURIComponent(item.note)}`} />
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
