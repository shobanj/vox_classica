import { useEffect, useState } from 'react'

export const ACCENTS = ['american_neutral', 'british_rp', 'irish', 'scottish', 'welsh', 'australian', 'canadian',
  'indian_english', 'south_indian_english', 'german', 'dutch', 'french', 'romanian', 'russian']

// A text field that saves when you leave it or press Enter, and only if it changed
export function Saved({ value, onSave, label, ...rest }) {
  const [text, setText] = useState(value ?? '')
  useEffect(() => { setText(value ?? '') }, [value])
  const save = async () => {
    if (String(text) !== String(value ?? '') && !(await onSave(text))) setText(value ?? '')
  }
  return (
    <input aria-label={label} value={text} onChange={(e) => setText(e.target.value)} onBlur={save}
      onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()} {...rest} />
  )
}

export function Gender({ value, onChange, label }) {
  return (
    <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="female">Female</option>
      <option value="male">Male</option>
      <option value="unknown">Unknown</option>
    </select>
  )
}
