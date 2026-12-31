"""
Assemble the final drama: speech clips with pauses, one-off sound effects at their lines, and a looping ambience
bed under each scene that ducks while someone is speaking.

Inputs are the loudness-levelled speech clips and the scene sheet (data/scenes/<story>.json) after
scripts/resolve_sounds.py has filled in the sound files. With no sheet this is plain concatenation.

Knobs (.env): AMBIENCE_DBFS (bed level, default -35), EFFECT_DB (effect level relative to speech, default -6),
DUCK_RATIO (default 4), SOUNDS=0 turns the soundscape off.
"""
import os
import subprocess
import tempfile
from typing import Callable, Optional

import imageio_ffmpeg
from pydub import AudioSegment

from src.audio.staging import pan_by_node

AMBIENCE_DBFS = float(os.getenv("AMBIENCE_DBFS", "-35"))
EFFECT_DB = float(os.getenv("EFFECT_DB", "-6"))
DUCK_RATIO = float(os.getenv("DUCK_RATIO", "4"))
LEAD_MS = 1800            # ambience alone before the first line
TAIL_MS = 2500            # and after the last
SCENE_OVERLAP_MS = 700    # beds of neighbouring scenes overlap by about this much, as a crossfade
BED_FADE_MS = 1400
LOOP_CROSSFADE_MS = 2000
MAX_EFFECT_MS = 4500
GAP_MAX_MS = 1600         # longest silence added to make room for a "before" / "after" effect

# Scene changes (the scene sheet says where): "pause" leaves a longer silence, "chime" adds a soft two-note chime in
# that silence, "none" treats a scene change like any other paragraph break (.env: SCENE_TRANSITION, SCENE_PAUSE_MS,
# SCENE_CHIME_DB).
SCENE_TRANSITION = os.getenv("SCENE_TRANSITION", "pause").strip().lower()
SCENE_PAUSE_MS = int(os.getenv("SCENE_PAUSE_MS", "1400"))
SCENE_CHIME_DB = float(os.getenv("SCENE_CHIME_DB", "-24"))      # chime peak, in dBFS (speech sits around -20 to -16)


# Room sound: characters' lines (not the narrator, who stands outside the story) get a light reverb that matches the
# scene's place, so voices sit in the space instead of floating over the ambience. ROOM_SOUND=0 turns it off.
# name -> (reverb time in s, wet level in dB relative to the dry voice, pre-delay in ms)
ROOM_SOUND = os.getenv("ROOM_SOUND", "1") != "0"
ROOM_LEVEL_DB = float(os.getenv("ROOM_LEVEL_DB", "0"))       # raises (+) or lowers (-) the room sound of every scene
ROOMS = {
    "small":    (0.25, -17.0, 5),        # bedroom, cabin, carriage, study
    "room":     (0.40, -16.0, 8),        # an ordinary interior
    "corridor": (0.80, -13.0, 12),       # passages, stairs, cellars
    "hall":     (1.60, -11.0, 20),       # church, crypt, great hall, station
    "outdoor":  (0.18, -26.0, 40),       # open air: almost dry, a faint slap from the surroundings
}
_ROOM_WORDS = (
    ("hall", ("church", "cathedral", "chapel", "crypt", "vault", "tomb", "great hall", "ballroom", "station",
              "theatre", "theater", "courtroom", "warehouse", "abbey", "dungeon")),
    ("corridor", ("corridor", "passage", "stair", "cellar", "tunnel", "hallway", "landing", "lobby")),
    ("small", ("bedroom", "cabin", "carriage", "coach", "study", "closet", "bathroom", "kitchen", "cell", "lift",
               "office", "dressing", "nursery", "chamber")),
)
_OUTDOOR_WORDS = ("street", "road", "garden", "heath", "churchyard", "graveyard", "cliff", "shore", "quay", "harbour",
                  "harbor", "deck", "courtyard", "field", "wood", "forest", "moor", "beach", "park", "lane", "yard",
                  "hill", "bridge", "pier", "outside", "open air", "square", "path", "river", "sea")
_irs: dict[tuple[str, int], "object"] = {}


def _room_for(scene: Optional[dict]) -> Optional[str]:
    if not scene:
        return None
    if scene.get("room"):                                    # chosen by hand
        return scene["room"] if scene["room"] in ROOMS else None
    place = f"{scene.get('place', '')} {scene.get('setting', '')}".lower()
    if (scene.get("setting") or "").lower().startswith("ext") or any(w in place for w in _OUTDOOR_WORDS):
        if not any(w in place for w in ("church", "cathedral", "chapel", "crypt")) or "yard" in place:
            return "outdoor"
    for room, words in _ROOM_WORDS:
        if any(w in place for w in words):
            return room
    return "room"


def _impulse(room: str, rate: int):
    """A synthetic room impulse response: pre-delay, a few early reflections, then a smooth exponential decay of
    low-passed noise. Deterministic, scaled to unit energy."""
    import numpy as np
    key = (room, rate)
    if key in _irs:
        return _irs[key]
    rt60, _, pre_ms = ROOMS[room]
    rng = np.random.default_rng(7)
    n = int(rate * (rt60 + 0.1))
    t = np.arange(n) / rate
    tail = rng.standard_normal(n) * np.exp(-6.91 * t / rt60)
    lp = 0.55                                               # one-pole low-pass: rooms soften the highs
    for i in range(1, n):
        tail[i] = lp * tail[i] + (1 - lp) * tail[i - 1]
    ir = np.zeros(n + int(rate * pre_ms / 1000) + 1)
    p = int(rate * pre_ms / 1000)
    ir[p:p + n] += tail
    for k, (d_ms, g) in enumerate(((7, 0.5), (13, 0.4), (21, 0.3), (33, 0.22))):          # early reflections
        j = p + int(rate * d_ms / 1000 * (0.6 + rt60))
        if j < len(ir):
            ir[j] += g * (-1) ** k
    ir /= np.sqrt(np.sum(ir ** 2)) or 1.0
    _irs[key] = ir
    return ir


def _reverb(clip: AudioSegment, room: str) -> tuple[AudioSegment, AudioSegment]:
    """(the clip with its room added, the reverb tail that rings on after the clip ends)."""
    import numpy as np
    from scipy.signal import fftconvolve
    mono = clip.set_channels(1)
    x = np.array(mono.get_array_of_samples(), dtype=np.float64)
    ir = _impulse(room, mono.frame_rate)
    wet = fftconvolve(x, ir)
    gain = 10 ** ((ROOMS[room][1] + ROOM_LEVEL_DB) / 20)
    out = np.zeros(len(wet))
    out[:len(x)] += x
    out += gain * wet
    body, tail = out[:len(x)], out[len(x):len(x) + int(mono.frame_rate * min(1.2, ROOMS[room][0] * 0.8))]
    if len(tail):
        tail = tail * np.linspace(1.0, 0.0, len(tail)) ** 1.5           # let it die away smoothly

    def seg(a) -> AudioSegment:
        a = np.clip(a, -32768, 32767).astype(np.int16)
        return AudioSegment(a.tobytes(), frame_rate=mono.frame_rate, sample_width=2, channels=1)
    return seg(body), (seg(tail) if len(tail) else AudioSegment.silent(duration=1, frame_rate=mono.frame_rate))


def _transition_ms() -> int:
    """Silence at a scene change, 0 when transitions are off. A chime needs room to ring."""
    if SCENE_TRANSITION in ("none", "off", "0"):
        return 0
    return max(SCENE_PAUSE_MS, 2400) if SCENE_TRANSITION == "chime" else SCENE_PAUSE_MS


def _chime(rate: int = 24000) -> AudioSegment:
    """A soft two-note bell (E5 then A5) made from a few decaying sine partials; about 1.6 s."""
    import numpy as np
    out = np.zeros(int(rate * 1.7))
    for start_s, hz in ((0.0, 659.25), (0.38, 880.0)):
        t = np.arange(int(rate * 1.3)) / rate
        note = sum(a * np.sin(2 * np.pi * hz * m * t) * np.exp(-d * t)
                   for m, a, d in ((1, 1.0, 3.2), (2.01, 0.35, 4.5), (3.0, 0.12, 6.5)))
        note *= np.minimum(1.0, t / 0.01)                         # no click at the start
        i = int(start_s * rate)
        out[i:i + len(note)] += note
    out = out / max(1e-9, np.abs(out).max()) * 0.8
    seg = AudioSegment((out * 32767).astype(np.int16).tobytes(), frame_rate=rate, sample_width=2, channels=1)
    return seg.apply_gain(SCENE_CHIME_DB - seg.max_dBFS)


def _load(path: str) -> Optional[AudioSegment]:
    try:
        return AudioSegment.from_file(path)
    except Exception as e:
        print(f"  [soundscape] could not load {path}: {type(e).__name__}: {e}")
        return None


def _effects_by_node(sheet: dict) -> dict[int, list[tuple[str, AudioSegment]]]:
    out: dict[int, list[tuple[str, AudioSegment]]] = {}
    for e in sheet.get("effects", []):
        if not e.get("file") or not os.path.exists(e["file"]):
            continue
        seg = _load(e["file"])
        if seg is None or len(seg) < 50:
            continue
        if len(seg) > MAX_EFFECT_MS:
            seg = seg[:MAX_EFFECT_MS]
        seg = seg.fade_out(min(400, len(seg) // 3)).fade_in(min(10, len(seg) // 10))
        out.setdefault(int(e["node"]), []).append((e.get("position", "before"), seg))
    return out


def _loop_to(seg: AudioSegment, target_ms: int) -> AudioSegment:
    """Repeat the bed with a crossfade at each join, then trim to the wanted length."""
    if len(seg) >= target_ms:
        return seg[:target_ms]
    xf = min(LOOP_CROSSFADE_MS, len(seg) // 4)
    out = seg
    while len(out) < target_ms + xf:
        out = out.append(seg, crossfade=xf)
    return out[:target_ms]


def _ambience_track(sheet: dict, spans: dict[int, tuple[int, int]], total_ms: int, rate: int, channels: int):
    track = AudioSegment.silent(duration=total_ms, frame_rate=rate).set_channels(channels)
    placed = 0
    for i, s in enumerate(sheet.get("scenes", [])):
        files = [f for f in (s.get("ambience_files") or []) if f and os.path.exists(f)]
        if not files:
            continue
        nodes = [n for n in range(s["start"], s["end"] + 1) if n in spans]
        if not nodes:
            continue
        is_first, is_last = i == 0, i == len(sheet["scenes"]) - 1
        overlap = max(SCENE_OVERLAP_MS, _transition_ms() // 2 + 100)       # beds meet across the scene-change pause
        start = 0 if is_first else max(0, spans[nodes[0]][0] - overlap)
        end = total_ms if is_last else min(total_ms, spans[nodes[-1]][1] + overlap)
        for layer, f in enumerate(files[:2]):
            bed = _load(f)
            if bed is None or bed.dBFS == float("-inf"):
                continue
            bed = _loop_to(bed.set_frame_rate(rate).set_channels(channels), end - start)
            level = AMBIENCE_DBFS - (0 if layer == 0 else 4)        # a second layer sits a little lower
            bed = bed.apply_gain(level - bed.dBFS)
            if not is_first:
                bed = bed.fade_in(BED_FADE_MS)
            if not is_last:
                bed = bed.fade_out(BED_FADE_MS)
            track = track.overlay(bed, position=start)
            placed += 1
    return track, placed


def _duck_and_mix(speech: AudioSegment, ambience: AudioSegment) -> AudioSegment:
    """Mix the bed under the speech, lowering the bed while the speech is loud (sidechain compression)."""
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    with tempfile.TemporaryDirectory() as d:
        sp, am, out = (os.path.join(d, n) for n in ("speech.wav", "amb.wav", "mix.wav"))
        speech.export(sp, format="wav")
        ambience.export(am, format="wav")
        graph = (f"[0:a]asplit=2[sc][sp];"
                 f"[1:a][sc]sidechaincompress=threshold=0.03:ratio={DUCK_RATIO}:attack=30:release=600[d];"
                 f"[d][sp]amix=inputs=2:duration=first:normalize=0[o]")
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", sp, "-i", am, "-filter_complex", graph,
                        "-map", "[o]", out], check=True)
        return AudioSegment.from_file(out)


def assemble(
    loaded: list,                                  # [(ScriptNode, AudioSegment)] levelled speech clips
    pause_after_ms: Callable[[int, object], int],  # (position, node) -> pause after that line
    sheet: Optional[dict] = None,
    log: Callable[[str], None] = print,
    spans_out: Optional[dict] = None,              # filled with node_index -> (start_ms, end_ms) in the final mix
) -> AudioSegment:
    effects = _effects_by_node(sheet) if sheet and os.getenv("SOUNDS", "1") != "0" else {}
    has_beds = bool(sheet) and os.getenv("SOUNDS", "1") != "0" and any(
        f and os.path.exists(f) for s in sheet.get("scenes", []) for f in (s.get("ambience_files") or []))
    ref = loaded[0][1] if loaded else None

    # stereo staging: each speaker sits a little left or right of centre in their scene (narrator at 0)
    pans = pan_by_node(sheet) if sheet and os.getenv("STEREO", "1") != "0" else {}
    stereo = any(pans.values())

    master = AudioSegment.silent(duration=LEAD_MS if has_beds else 0,
                                 frame_rate=ref.frame_rate if ref else 24000).set_channels(
        2 if stereo else (ref.channels if ref else 1))
    spans: dict[int, tuple[int, int]] = {}
    events: list[tuple[int, AudioSegment]] = []
    trailing = 0
    scenes = sheet.get("scenes", []) if sheet else []
    scene_ends = {s["end"] for s in scenes[:-1]} if _transition_ms() else set()
    chime = _chime(master.frame_rate) if SCENE_TRANSITION == "chime" and scene_ends else None
    scene_of = {n: sc for sc in scenes for n in range(sc["start"], sc["end"] + 1)} if scenes else {}
    rooms_used: dict[str, int] = {}
    for idx, (node, clip) in enumerate(loaded):
        fx = effects.get(node.node_index, [])
        for pos, seg in (x for x in fx if x[0] == "before"):
            need = min(len(seg), GAP_MAX_MS)
            pad = max(0, need - 150 - trailing)             # room so the effect finishes just as the line starts
            if pad:
                master += AudioSegment.silent(duration=pad)
            events.append((len(master) - (need - 150), seg[:need].apply_gain(EFFECT_DB + 3)))
        start = len(master)
        place_pan = pans.get(node.node_index, {}).get(node.speaker_tag, 0.0)
        room = _room_for(scene_of.get(node.node_index)) if (ROOM_SOUND and node.node_type == "dialogue") else None
        tail = None
        if room:
            clip, tail = _reverb(clip, room)               # characters speak in the scene's room; the narrator stays dry
            rooms_used[room] = rooms_used.get(room, 0) + 1
        if stereo:
            clip = clip.set_channels(1) if clip.channels > 1 else clip
            clip = clip.pan(place_pan)
            if tail is not None and len(tail) > 1:
                tail = tail.pan(place_pan)
        master += clip
        if tail is not None and len(tail) > 1:
            events.append((len(master), tail))             # the reverb rings on over the pause that follows
        end = len(master)
        spans[node.node_index] = (start, end)
        for pos, seg in fx:
            if pos == "during":
                offset = min(500, len(clip) // 4)
                events.append((start + offset, seg[:max(300, len(clip) - offset)].apply_gain(EFFECT_DB - 3)))
        pause = pause_after_ms(idx, node) if idx < len(loaded) - 1 else 0
        if pause and node.node_index in scene_ends:                      # the scene changes after this line
            pause = max(pause, _transition_ms())
            if SCENE_TRANSITION == "chime":
                events.append((end + 450, chime))
        trailing = pause
        if pause:
            master += AudioSegment.silent(duration=pause)
        for pos, seg in (x for x in fx if x[0] == "after"):
            need = min(len(seg), GAP_MAX_MS)
            extra = max(0, need + 120 - pause)
            if extra:
                master += AudioSegment.silent(duration=extra)
                trailing += extra
            events.append((end + 120, seg[:need].apply_gain(EFFECT_DB + 3)))

    if spans_out is not None:
        spans_out.update(spans)
    if rooms_used:
        log(f"  room sound: {', '.join(f'{k} x{v}' for k, v in sorted(rooms_used.items()))}")
    if scene_ends:
        log(f"  scene changes: {len(scene_ends)} ({SCENE_TRANSITION}, {_transition_ms() / 1000:g} s)")
    if has_beds:
        master += AudioSegment.silent(duration=TAIL_MS)

    for pos, seg in events:
        master = master.overlay(seg.set_frame_rate(master.frame_rate).set_channels(master.channels),
                                position=max(0, pos))

    if has_beds:
        amb, n = _ambience_track(sheet, spans, len(master), master.frame_rate, master.channels)
        log(f"  soundscape: {n} ambience layer(s), {sum(len(v) for v in effects.values())} effect(s)")
        master = _duck_and_mix(master, amb)
    elif effects:
        log(f"  soundscape: {sum(len(v) for v in effects.values())} effect(s), no ambience")
    return master
