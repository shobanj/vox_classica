import { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import Status from './Status.jsx'

export default function Projects({ jobs }) {
  const [projects, setProjects] = useState(null)
  const [error, setError] = useState('')
  const [confirming, setConfirming] = useState('')

  const load = useCallback(() => api('/projects').then(setProjects).catch((e) => setError(e.message)), [])
  useEffect(() => { load() }, [load])

  const act = async (path, method) => {
    setError('')
    try {
      await api(path, { method })
      await load()
    } catch (e) {
      setError(e.message)
    }
    setConfirming('')
  }

  return (
    <>
      <div className="head">
        <div>
          <h1>Projects</h1>
          <p>Each project keeps its own text, cast and suggestions.</p>
        </div>
        <a className="button primary" href="#/new">New project</a>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {projects && !projects.length && <p>No projects yet. Start one with a story in a .txt file.</p>}
      <div className="cards">
        {(projects || []).map((p) => {
          const job = jobs?.[p.id]?.job ?? p.job
          return (
            <section className="card" key={p.id}>
              <div className="between">
                <h2>{p.title}</h2>
                <Status job={job} />
              </div>
              <p>{p.author || 'Unknown author'}. Last changed {new Date(p.updated * 1000).toLocaleDateString()}.</p>
              <div className="row">
                <a className="button primary" href={`#/project/${p.id}`}>Open</a>
                <button onClick={() => act(`/projects/${p.id}/duplicate`, 'POST')}>Duplicate</button>
                {confirming === p.id ? (
                  <>
                    <button className="danger" onClick={() => act(`/projects/${p.id}`, 'DELETE')}>Delete for good</button>
                    <button onClick={() => setConfirming('')}>Keep</button>
                  </>
                ) : (
                  <button onClick={() => setConfirming(p.id)}>Delete</button>
                )}
              </div>
            </section>
          )
        })}
      </div>
    </>
  )
}
