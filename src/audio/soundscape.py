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
        start = 0 if is_first else max(0, spans[nodes[0]][0] - SCENE_OVERLAP_MS)
        end = total_ms if is_last else min(total_ms, spans[nodes[-1]][1] + SCENE_OVERLAP_MS)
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
    for idx, (node, clip) in enumerate(loaded):
        fx = effects.get(node.node_index, [])
        for pos, seg in (x for x in fx if x[0] == "before"):
            need = min(len(seg), GAP_MAX_MS)
            pad = max(0, need - 150 - trailing)             # room so the effect finishes just as the line starts
            if pad:
                master += AudioSegment.silent(duration=pad)
            events.append((len(master) - (need - 150), seg[:need].apply_gain(EFFECT_DB + 3)))
        start = len(master)
        if stereo:
            clip = clip.set_channels(1) if clip.channels > 1 else clip
            clip = clip.pan(pans.get(node.node_index, {}).get(node.speaker_tag, 0.0))
        master += clip
        end = len(master)
        spans[node.node_index] = (start, end)
        for pos, seg in fx:
            if pos == "during":
                offset = min(500, len(clip) // 4)
                events.append((start + offset, seg[:max(300, len(clip) - offset)].apply_gain(EFFECT_DB - 3)))
        pause = pause_after_ms(idx, node) if idx < len(loaded) - 1 else 0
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
