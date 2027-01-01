import { useEffect, useState } from 'react'
import { api } from './api.js'

// Shown before voices are designed in bulk: who gets one, and that it costs money
export default function CreditsAlert({ base, names, onConfirm, onCancel }) {
  const [left, setLeft] = useState(null)
  useEffect(() => { api(`${base}/voice-credits`).then((r) => setLeft(r.left)).catch(() => {}) }, [base])

  return (
    <div className="alert" role="alertdialog" aria-label="Designing voices uses credits">
      <strong>This uses ElevenLabs credits</strong>
      <p>{names.length === 1 ? 'A voice' : `${names.length} voices`} will be designed, for {names.join(', ')}.
        {left !== null && ` You have ${left.toLocaleString()} credits left.`} Credits spent cannot be recovered.</p>
      <div className="row">
        <button className="primary" onClick={onConfirm}>Design and use credits</button>
        <button onClick={onCancel}>Cancel</button>
      </div>
    </div>
  )
}
