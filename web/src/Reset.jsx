import { useState } from 'react'
import { api } from './api.js'
import { Progress, find, isBusy } from './tasks.jsx'

// what each tab loses, and what that does to the others
const TABS = {
  '': ['project', 'Start the project afresh', 'The story is analysed again from the uploaded text. The cast, narrator, voices, pronunciations, scripts, sounds, your changes and the audio are all cleared.'],
  cast: ['cast', 'Start the cast afresh', 'Characters are found and profiled again. This also clears the narrator, voices, scripts, sounds, your line changes and the audio. Pronunciations are kept.'],
  narrator: ['narrator', 'Start the narrator afresh', 'The narrator, and who reads each letter or diary, are worked out from the story again. The narrator loses its voice, and audio already made will be out of date.'],
  voices: ['voices', 'Start the voices afresh', 'Every character loses its voice, including locked ones. Audio already made will be out of date.'],
  pronunciation: ['pronunciation', 'Start pronunciations afresh', 'Words are suggested again and your spellings and approvals are cleared. Audio that used them will be out of date.'],
  script: ['script', 'Start scripts and sounds afresh', 'Every part’s script, scenes and sounds, your line changes, moved part breaks and the audio are cleared.'],
  render: ['render', 'Start the audio afresh', 'The finished audio is cleared. Lines already spoken are kept, so making it again does not speak them again.'],
}

export default function Reset({ id, tab, tasks }) {
  const [asking, setAsking] = useState(false)
  const [error, setError] = useState('')
  const [target, label, lost] = TABS[tab]

  const go = async () => {
    setAsking(false)
    setError('')
    try {
      await api(`/projects/${id}/reset`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ tab: target }),
      })
    } catch (e) {
      setError(e.message)
    }
  }

  return (
    <div className="stack reset">
      {asking ? (
        <div className="alert" role="alertdialog" aria-label={label}>
          <strong>{label}?</strong>
          <p>{lost} A copy of what is cleared is kept in the project’s history folder.</p>
          <div className="row">
            <button className="danger" onClick={go}>Yes, start afresh</button>
            <button onClick={() => setAsking(false)}>Cancel</button>
          </div>
        </div>
      ) : <div className="row"><button disabled={isBusy(tasks)} onClick={() => setAsking(true)}>{label}</button></div>}
      {error && <p className="error" role="alert">{error}</p>}
      <Progress task={find(tasks, 'reset', { target })} />
    </div>
  )
}
