import { useState } from 'react'
import { ACCENTS, Gender, Saved } from './fields.jsx'
import { Progress, find } from './tasks.jsx'

const FILTERS = { all: 'Everyone', main: 'Who matters', missing: 'Missing details', duplicate: 'Possible duplicates' }

export default function Cast({ book, send, busy, tasks }) {
  const [filter, setFilter] = useState('all')
  const [ticked, setTicked] = useState([])
  const [keep, setKeep] = useState('')
  const [name, setName] = useState('')
  const [removing, setRemoving] = useState('')

  const chosen = book.cast.filter((c) => ticked.includes(c.tag))
  const kept = chosen.some((c) => c.tag === keep) ? keep : (chosen.find((c) => c.narrator) || chosen[0])?.tag
  const shown = book.cast.filter((c) => ({
    all: true,
    main: c.narrator || c.mentions >= book.main_mentions,
    missing: c.missing.length > 0,
    duplicate: c.duplicate_of,
  })[filter])
  const missing = book.cast.filter((c) => !c.narrator && c.missing.length).length

  const merge = async () => {
    if (await send('/cast-merge', 'POST', { tags: chosen.map((c) => c.tag), keep: kept })) setTicked([])
  }
  const add = async (e) => {
    e.preventDefault()
    if (await send('/cast', 'POST', { name })) setName('')
  }

  return (
    <>
      <section className="card">
        <div className="between">
          <h2>{book.cast.length} characters</h2>
          <div className="row">
            <button disabled={busy || !missing} onClick={() => send('/tasks/fill')}>Fill missing ({missing})</button>
            <button disabled={busy || !book.can_undo} onClick={() => send('/cast-undo')}>Undo</button>
          </div>
        </div>
        <Progress task={find(tasks, 'fill')} />
        <div className="row" role="group" aria-label="Show">
          {Object.entries(FILTERS).map(([key, label]) => (
            <button key={key} className={filter === key ? 'on' : ''} aria-pressed={filter === key}
              onClick={() => setFilter(key)}>{label}</button>
          ))}
        </div>
        {chosen.length > 1 && (
          <div className="row merge">
            <label>Merge {chosen.length}, keeping the name
              <select value={kept} onChange={(e) => setKeep(e.target.value)}>
                {chosen.map((c) => <option key={c.tag} value={c.tag}>{c.name}</option>)}
              </select>
            </label>
            <button className="primary" disabled={busy} onClick={merge}>Merge</button>
            <button onClick={() => setTicked([])}>Clear ticks</button>
          </div>
        )}
        <datalist id="accents">{ACCENTS.map((a) => <option key={a} value={a} />)}</datalist>
        <div className="scroll">
          <table className="edit">
            <thead><tr><th /><th>Name</th><th>Gender</th><th>Age</th><th>Accent</th><th>Named</th><th /></tr></thead>
            <tbody>
              {shown.map((c) => {
                const set = (field) => (value) => send(`/cast/${c.tag}`, 'PATCH', { [field]: value })
                return (
                  <tr key={c.tag}>
                    <td><input type="checkbox" aria-label={`Select ${c.name}`} checked={ticked.includes(c.tag)}
                      onChange={(e) => setTicked(e.target.checked ? [...ticked, c.tag] : ticked.filter((t) => t !== c.tag))} />
                    </td>
                    <td>
                      <Saved value={c.name} onSave={set('name')} label="Name" className="wide" />
                      {c.aliases.length > 0 && <div className="note">{c.aliases.slice(0, 5).join(', ')}</div>}
                      {c.duplicate_of && <div className="warning note">Same person as {c.duplicate_of}?</div>}
                      {c.inferred && <div className="note">Inferred, {c.inferred}</div>}
                    </td>
                    <td><Gender value={c.gender} onChange={set('gender')} label={`Gender of ${c.name}`} /></td>
                    <td><Saved value={c.age} onSave={set('age')} label={`Age of ${c.name}`} inputMode="numeric"
                      className="small" placeholder="?" /></td>
                    <td><Saved value={c.accent} onSave={set('accent')} label={`Accent of ${c.name}`} list="accents"
                      placeholder="?" className="wide" /></td>
                    <td>{c.mentions}</td>
                    <td>
                      {c.narrator ? null : removing === c.tag ? (
                        <button className="danger" onClick={() => send(`/cast/${c.tag}`, 'DELETE')}>Confirm</button>
                      ) : <button onClick={() => setRemoving(c.tag)}>Remove</button>}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
        <form className="row" onSubmit={add}>
          <input aria-label="New character's name" placeholder="New character's name" value={name}
            onChange={(e) => setName(e.target.value)} />
          <button disabled={busy || !name.trim()}>Add character</button>
        </form>
      </section>
    </>
  )
}
