import { ACCENTS, Gender, Saved } from './fields.jsx'

export default function Narrator({ book, send, busy }) {
  const narrator = book.cast.find((c) => c.tag === 'NARRATOR') || book.cast.find((c) => c.narrator)
  const readers = [...new Set(book.cast.filter((c) => !c.narrator).map((c) => c.name))].sort()
  const others = book.cast.filter((c) => !c.narrator).sort((a, b) => a.name.localeCompare(b.name))
  const teller = others.find((c) => c.tag === narrator?.shares)
  const set = (field) => (value) => send(`/cast/${narrator.tag}`, 'PATCH', { [field]: value })

  return (
    <>
      {narrator && (
        <section className="card">
          <h2>Who tells the story?</h2>
          <p>The narrator reads everything that is not spoken dialogue. In a story told by one of its characters, choose
            that character. Otherwise keep the separate narrator.</p>
          <label>Narrator
            <select value={teller?.tag || narrator.tag} disabled={busy}
              onChange={(e) => send('/narrator', 'PATCH', { tag: e.target.value })}>
              <option value={narrator.tag}>{narrator.name} (a separate storyteller)</option>
              {others.map((c) => <option key={c.tag} value={c.tag}>{c.name}</option>)}
            </select>
          </label>
          {teller ? (
            <p>Narration is read in {teller.name}’s voice. Pick or change that voice on the Voices tab.</p>
          ) : (
            <>
              <p>How the separate narrator sounds, suggested from the story:</p>
              <datalist id="accents">{ACCENTS.map((a) => <option key={a} value={a} />)}</datalist>
              <div className="fields">
                <label>Gender<Gender value={narrator.gender} onChange={set('gender')} /></label>
                <label>Age<Saved value={narrator.age} onSave={set('age')} inputMode="numeric"
                  placeholder={narrator.age_range} /></label>
                <label>Accent<Saved value={narrator.accent} onSave={set('accent')} list="accents" /></label>
                <label>Style<Saved value={narrator.style} onSave={set('style')} /></label>
              </div>
            </>
          )}
        </section>
      )}

      {book.documents.length === 0 ? (
        <section className="card"><p>This story has no letters or diaries, so the narrator reads all narration.</p></section>
      ) : (
        <section className="card">
          <h2>{book.documents.length} letters, diaries and other documents</h2>
          <label className="switch">
            <input type="checkbox" checked={book.own_documents} disabled={busy}
              onChange={(e) => send('/documents', 'PATCH', { own_documents: e.target.checked })} />
            Characters read their own letters and diaries
          </label>
          {book.own_documents && (
            <div className="scroll">
              <table>
                <thead><tr><th>Heading</th><th>Starts</th><th>Read by</th></tr></thead>
                <tbody>
                  {book.documents.map((d) => (
                    <tr key={d.start_line}>
                      <td>{d.heading}</td>
                      <td className="note">{d.snippet}</td>
                      <td>
                        <select aria-label={`Reader of ${d.heading}`} value={d.narrator} disabled={busy}
                          onChange={(e) => send(`/documents/${d.start_line}`, 'PATCH', { reader: e.target.value })}>
                          <option value="default">The narrator</option>
                          {readers.map((r) => <option key={r} value={r}>{r}</option>)}
                        </select>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </>
  )
}
