import { useEffect, useState } from 'react'

export async function api(path, options = {}) {
  const res = await fetch('/api' + path, options)
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    throw new Error(typeof body.detail === 'string' ? body.detail : `The server answered ${res.status}.`)
  }
  if (options.method && options.method !== 'GET') window.dispatchEvent(new Event('studio-changed'))
  return res.status === 204 ? null : res.json()
}

// The latest job of every project, pushed by the server. null until the first message arrives.
export function useJobs() {
  const [jobs, setJobs] = useState(null)
  useEffect(() => {
    const events = new EventSource('/api/events')
    events.onmessage = (e) => setJobs(JSON.parse(e.data))
    return () => events.close()
  }, [])
  return jobs
}
