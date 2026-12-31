import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { useJobs } from './api.js'
import Project from './Project.jsx'
import Projects from './Projects.jsx'
import Upload from './Upload.jsx'
import './style.css'

function App() {
  const [route, setRoute] = useState(location.hash.slice(1))
  useEffect(() => {
    const onChange = () => setRoute(location.hash.slice(1))
    addEventListener('hashchange', onChange)
    return () => removeEventListener('hashchange', onChange)
  }, [])
  const jobs = useJobs()
  const [screen, id, tab, part] = route.split('/').filter(Boolean)

  return (
    <>
      <header>
        <a href="#/" className="brand">Vox Classica Studio</a>
      </header>
      <main>
        {screen === 'new' ? <Upload /> : screen === 'project' ? <Project key={id} id={id} tab={tab} part={part} jobs={jobs} />
          : <Projects jobs={jobs} />}
      </main>
    </>
  )
}

createRoot(document.getElementById('root')).render(<App />)
