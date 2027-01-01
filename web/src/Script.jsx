import { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import PlayButton from './PlayButton.jsx'
import { Saved } from './fields.jsx'
import { Progress, TaskBar, Trouble, active, find, isBusy, tasksKey } from './tasks.jsx'

const ROOMS = { '': 'From the place', none: 'No room sound', small: 'Small room', room: 'Room', corridor: 'Corridor',
  hall: 'Hall', outdoor: 'Outdoors' }
const POSITIONS = ['before', 'during', 'after']

export default function Script({ id, number, tasks }) {
  const [parts, setParts] = useState(null)
  const [part, setPart] = useState(null)
  const [selected, setSelected] = useState('')
  const [error, setError] = useState('')
  const base = `/projects/${id}/parts`

  const load = useCallback(async () => {
    try {
      const list = await api(base)
      setParts(list)
      setPart({ ...(await api(`${base}/${number}`)), number })
    } catch (e) {
      setError(e.message)
    }
  }, [base, number])
  const changed = tasksKey(tasks)
  useEffect(() => { load() }, [load, changed])
  useEffect(() => { setSelected(''); setError('') }, [number])

  const send = useCallback(async (path, method = 'POST', body) => {
    setError('')
    try {
      await api(`${base}/${number}${path}`, {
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
  }, [base, number, load])

  const busy = isBusy(tasks)
  const go = (n) => { location.hash = `#/project/${id}/script/${n}` }

  if (!parts || part?.number !== number) return error ? <p className="error" role="alert">{error}</p> : <p>Loading…</p>

  return (
    <>
      <section className="card">
        <div className="between">
          <div className="row middle">
            <button disabled={number <= 1} onClick={() => go(number - 1)}>Previous</button>
            <select aria-label="Part" value={number} onChange={(e) => go(Number(e.target.value))}>
              {parts.map((p) => (
                <option key={p.n} value={p.n}>Part {p.n}{p.written ? '' : ' (not written)'}: {p.label.slice(0, 40)}</option>
              ))}
            </select>
            <button disabled={number >= parts.length} onClick={() => go(number + 1)}>Next</button>
          </div>
          {parts.length > 1 && (
            <button disabled={busy} onClick={() => send('/tasks/script', 'POST', { all: true })}>Write all parts</button>
          )}
          {part.written ? (
            <div className="row">
              <button disabled={busy || !part.can_undo} onClick={() => send('/undo')}>Undo</button>
              <button disabled={busy} onClick={() => send('/tasks/script', 'POST', { again: true })}>Write again</button>
            </div>
          ) : (
            <button className="primary" disabled={busy} onClick={() => send('/tasks/script')}>Write the script</button>
          )}
        </div>
        <Progress task={find(tasks, 'script', { part: number })} />
        <Progress task={find(tasks, 'script', { part: 0 })} />
        <Progress task={find(tasks, 'boundary', { part: number })} />
        {!part.written && <p>Writing a part's script and its scenes uses the language model.</p>}
        {parts.length > 1 && <p>{parts.filter((p) => p.written).length} of {parts.length} parts written. Write all parts
          does the rest one after another, and leaves finished ones alone.</p>}
        {part.written && <p>Select a line to change it. Writing again keeps your line changes.</p>}
      </section>

      {part.lost.length > 0 && (
        <section className="card">
          <h2>Changes that no longer have a line</h2>
          {part.lost.map((l) => (
            <div key={l.id} className="between">
              <p>Was: {l.was}{l.text && <><br />Yours: {l.text}</>}</p>
              <button onClick={() => send(`/lost/${l.id}`, 'DELETE')}>Discard</button>
            </div>
          ))}
        </section>
      )}

      {part.written && (
        <section className="card manuscript">
          {part.lines.map((line) => {
            const scene = part.scenes.find((s) => s.start === line.id)
            return (
              <div key={line.id}>
                {scene && <Scene scene={scene} part={part} send={send} busy={busy} tasks={tasks} base={`/api${base}/${number}`} />}
                <Line line={line} part={part} send={send} busy={busy} tasks={tasks} base={`/api${base}/${number}`}
                  number={number} total={parts.length} open={selected === line.id} onOpen={() => setSelected(selected === line.id ? '' : line.id)} />
              </div>
            )
          })}
        </section>
      )}
      <TaskBar tasks={tasks} error={error} onClear={() => setError('')} />
    </>
  )
}

function Scene({ scene, part, send, busy, base, tasks }) {
  const [open, setOpen] = useState(false)
  const change = (body) => send(`/scenes/${scene.id}`, 'PATCH', body)
  const phrases = scene.ambience.map((a) => a.sound)
  return (
    <div className="scene">
      <button className="link" aria-expanded={open} onClick={() => setOpen(!open)}>
        <strong>{scene.place}</strong>, {scene.time}
        <span className="note"> {phrases.length ? `♪ ${phrases.join(', ')}` : 'no background sound'}</span>
      </button>
      {open && (
        <div className="stack panel">
          <label>Room
            <select value={scene.room} disabled={busy} onChange={(e) => change({ room: e.target.value })}>
              {Object.entries(ROOMS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          {[0, 1].map((i) => {
            const bed = scene.ambience[i]
            if (i > phrases.length) return null
            return (
              <div key={i} className="stack">
                <label>Background sound {i + 1}
                  <Saved value={bed?.sound || ''} label={`Background sound ${i + 1}`} placeholder="none"
                    onSave={(text) => change({ ambience: Object.assign([...phrases], { [i]: text }).filter(Boolean) })} />
                </label>
                {bed && <Sound target={`ambience-${scene.id}-${i}`} sound={bed} part={part} send={send} busy={busy} base={base} tasks={tasks} />}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

function Line({ line, part, send, busy, base, tasks, number, total, open, onOpen }) {
  const [moving, setMoving] = useState('')
  const recording = find(tasks, 'preview', { line_id: line.id })
  const [text, setText] = useState(line.text)
  const [sound, setSound] = useState('')
  const [position, setPosition] = useState('before')
  useEffect(() => { setText(line.text) }, [line.text])
  const name = part.cast.find((c) => c.tag === line.speaker)?.name || line.speaker
  const audio = `${base}/lines/${line.id}/audio?v=${line.take}-${encodeURIComponent(line.speaker)}`
  const record = (again) => send('/tasks/preview', 'POST', { line_id: line.id, again })

  const addCue = async (e) => {
    e.preventDefault()
    if (await send('/cues', 'POST', { line_id: line.id, sound, position })) setSound('')
  }
  const cue = (c) => (
    <button key={c.id} className="cue" onClick={onOpen}>♪ {c.sound} ({c.position}){c.found ? '' : ', not found yet'}</button>
  )

  return (
    <div className={`line ${open ? 'open' : ''} ${line.paragraph_end ? 'end' : ''}`}>
      {line.cues.filter((c) => c.position === 'before').map(cue)}
      <button className="link words" aria-expanded={open} onClick={onOpen}>
        {!line.narration && <strong>{name}: </strong>}
        <span className={line.narration ? 'narration' : ''}>{line.text}</span>
        {line.edited && <span className="chip"> edited</span>}
      </button>
      {line.cues.filter((c) => c.position !== 'before').map(cue)}
      {open && (
        <div className="stack panel">
          <label>Words, with [mood] and [sound] tags
            <textarea rows={Math.min(8, 2 + Math.floor(text.length / 90))} value={text} disabled={busy}
              onChange={(e) => setText(e.target.value)} />
          </label>
          <div className="row middle">
            <button className="primary" disabled={busy || text === line.text}
              onClick={() => send(`/lines/${line.id}`, 'PATCH', { text })}>Save words</button>
            <label className="inline">Speaker
              <select value={line.speaker} disabled={busy}
                onChange={(e) => send(`/lines/${line.id}`, 'PATCH', { speaker: e.target.value })}>
                {part.cast.map((c) => <option key={c.tag} value={c.tag}>{c.name}</option>)}
              </select>
            </label>
          </div>
          <div className="row middle">
            <PlayButton label="this line" disabled={busy} working={active(recording)}
              src={line.recorded ? audio : ''} make={() => record(false)} />
            {line.recorded && (
              <button disabled={busy || active(recording)} onClick={() => record(true)}>Record again</button>
            )}
          </div>
          <Trouble task={recording} />
          {total > 1 && (
            <div className="row middle">
              {[['previous', number > 1, `This paragraph and all above to part ${number - 1}`],
                ['next', number < total, `This paragraph and all below to part ${number + 1}`]]
                .filter(([, possible]) => possible).map(([direction, , label]) => (
                  <button key={direction} disabled={busy} className={moving === direction ? 'danger' : ''}
                    onClick={() => {
                      if (moving !== direction) return setMoving(direction)
                      setMoving('')
                      send('/tasks/boundary', 'POST', { line_id: line.id, direction })
                    }}>
                    {moving === direction ? `Confirm: ${label}` : `Move: ${label}`}
                  </button>
                ))}
            </div>
          )}
          {line.cues.map((c) => (
            <div key={c.id} className="stack panel">
              <div className="row middle">
                <Saved value={c.sound} label="Sound" onSave={(v) => send(`/cues/${c.id}`, 'PATCH', { sound: v })} />
                <select aria-label="When it plays" value={c.position} disabled={busy}
                  onChange={(e) => send(`/cues/${c.id}`, 'PATCH', { position: e.target.value })}>
                  {POSITIONS.map((p) => <option key={p} value={p}>{p} the line</option>)}
                </select>
                <button disabled={busy} onClick={() => send(`/cues/${c.id}`, 'DELETE')}>Remove sound</button>
              </div>
              <Sound target={`effect-${c.id}`} sound={c} part={part} send={send} busy={busy} base={base} tasks={tasks} />
            </div>
          ))}
          {part.scenes.length > 0 && (
            <form className="row middle" onSubmit={addCue}>
              <input aria-label="New sound" placeholder="Add a sound, e.g. door creaking open" value={sound}
                onChange={(e) => setSound(e.target.value)} />
              <select aria-label="When the new sound plays" value={position} onChange={(e) => setPosition(e.target.value)}>
                {POSITIONS.map((p) => <option key={p} value={p}>{p} the line</option>)}
              </select>
              <button disabled={busy || !sound.trim()}>Add sound</button>
            </form>
          )}
        </div>
      )}
    </div>
  )
}

// Hear a cue's or a background's sound, and find or generate another
function Sound({ target, sound, part, send, busy, base, tasks }) {
  const url = `${base}/sounds/${target}/audio`
  return (
    <div className="stack">
      <div className="row middle">
        <PlayButton label={sound.sound} working={active(find(tasks, 'sound', { target }))}
          src={sound.found ? `${url}?v=${encodeURIComponent(sound.sound)}` : ''} />
        {!sound.found && <span className="note">No sound file yet.</span>}
        <button disabled={busy || !part.can_find} onClick={() => send('/tasks/sound', 'POST', { target })}>Find others</button>
        <button disabled={busy || !part.can_generate}
          onClick={() => send('/tasks/sound', 'POST', { target, generate: true })}>Generate (uses credits)</button>
      </div>
      <Trouble task={find(tasks, 'sound', { target })} />
      {sound.offers.map((o, i) => (
        <div key={o.file} className="row middle">
          <PlayButton label={o.name} src={`${url}?offer=${i}&v=${encodeURIComponent(o.file)}`} />
          <span className="note">{o.name}, {o.by}</span>
          <button disabled={busy} onClick={() => send(`/sounds/${target}/choose`, 'POST', { offer: i })}>Use this</button>
        </div>
      ))}
    </div>
  )
}
