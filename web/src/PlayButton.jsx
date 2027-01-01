// One round button for a recording: make it, play it, pause it. The ring around it shows the progress of whichever
// is happening. All buttons share one player, so starting one stops another.
import { useEffect, useRef, useState } from 'react'

const player = new Audio()
const EVENTS = ['play', 'pause', 'ended', 'timeupdate', 'loadedmetadata', 'emptied']
const R = 20
const AROUND = 2 * Math.PI * R

const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`

const ICONS = {
  // sparkles, not an arrow, which would read as "download"
  make: <path d="M10 4l1.8 5.2L17 11l-5.2 1.8L10 18l-1.8-5.2L3 11l5.2-1.8zM18 14l.9 2.6 2.6.9-2.6.9L18 21l-.9-2.6-2.6-.9 2.6-.9z"
    fill="currentColor" />,
  play: <path d="M9 6.5v11l9-5.5z" fill="currentColor" />,
  pause: <path d="M8 6h3v12H8zm5 0h3v12h-3z" fill="currentColor" />,
  working: <path d="M7 12h.01M12 12h.01M17 12h.01" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />,
  none: <path d="M8 12h8" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" />,
}

// src: the recording, if there is one. make: how to make it, if that can be done. progress: 0 to 1 while working,
// or nothing when it cannot be told. seek: a slider, for long recordings.
export default function PlayButton({ src, label, make, working, progress, disabled, onPlay, seek }) {
  const [, redraw] = useState(0)
  const wanted = useRef(false)                    // pressed to make it: play as soon as it arrives
  const url = useRef(src)
  url.current = src

  useEffect(() => {
    const changed = () => redraw((n) => n + 1)
    EVENTS.forEach((e) => player.addEventListener(e, changed))
    return () => {
      EVENTS.forEach((e) => player.removeEventListener(e, changed))
      if (url.current && player.getAttribute('src') === url.current) player.pause()
    }
  }, [])

  const mine = Boolean(src) && player.getAttribute('src') === src
  const playing = mine && !player.paused
  const length = mine && Number.isFinite(player.duration) ? player.duration : 0

  const play = () => {
    if (player.getAttribute('src') !== src) player.src = src
    player.play().then(() => onPlay?.()).catch(() => {})
  }
  useEffect(() => {
    if (src && !working && wanted.current) {
      wanted.current = false
      play()
    }
  }, [src, working])

  const press = () => {
    if (playing) return player.pause()
    if (src) return play()
    wanted.current = !seek                        // a whole part takes long to make: do not start it unasked
    make()
  }

  const icon = working ? 'working' : playing ? 'pause' : src ? 'play' : make ? 'make' : 'none'
  const name = { working: `Making ${label}`, pause: `Pause ${label}`, play: `Play ${label}`, make: `Make and play ${label}`,
    none: `No recording of ${label}` }[icon]
  const known = working ? progress : length ? player.currentTime / length : 0
  const spinning = working && known == null

  return (
    <span className="player">
      <button type="button" className={`round ${icon}`} aria-label={name} title={name} onClick={press}
        disabled={working || (!src && (!make || disabled))}>
        <svg viewBox="0 0 44 44" aria-hidden="true">
          <circle className="track" cx="22" cy="22" r={R} />
          <circle className={spinning ? 'ring spin' : 'ring'} cx="22" cy="22" r={R}
            strokeDasharray={`${(spinning ? 0.25 : known || 0) * AROUND} ${AROUND}`} />
          <g transform="translate(10 10)">{ICONS[icon]}</g>
        </svg>
      </button>
      {seek && mine && length > 0 && (
        <span className="seek">
          <input type="range" min="0" max={length} step="1" value={player.currentTime} aria-label={`Position in ${label}`}
            onChange={(e) => { player.currentTime = Number(e.target.value) }} />
          <span className="note">{clock(player.currentTime)} / {clock(length)}</span>
        </span>
      )}
    </span>
  )
}
