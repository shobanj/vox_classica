"""
Phase 3.6: build a scene sheet for the story, from the finished script.

The sheet has two parts:
  scenes  - runs of consecutive nodes in one place and time, each with ambience cues (a background bed)
  effects - one-off sound effects, each anchored to a single script node with a position
            (before / during / after the line)

The sheet is written to data/scenes/<story>.json so it can be reviewed and edited by hand; the mixer reads it
and never calls the LLM. Long scripts are processed in windows of nodes, each told how the previous window ended
so that a scene running across a window boundary stays one scene.
"""
import json
import re
from typing import Callable, Optional

from src.llm import completion
from src.models.schemas import ScriptNode

WINDOW = 90               # nodes per LLM call
LINE_CHARS = 240          # characters of each line shown to the model
POSITIONS = ("before", "during", "after")
MIN_EFFECT_GAP = 3        # effects at least this many nodes apart
MAX_EFFECT_RATE = 8       # at most one effect per this many nodes overall


def _fmt_node(n: ScriptNode) -> str:
    text = n.text if len(n.text) <= LINE_CHARS else n.text[:LINE_CHARS] + "..."
    who = "NARRATION" if n.node_type == "narration" else n.speaker_name
    return f"[{n.node_index}] {who}: {text}"


def _parse_json(raw: str):
    raw = raw.strip()
    raw = re.sub(r"^```[a-z]*\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    return json.loads(raw)


def _window_prompt(window: list[ScriptNode], previous: Optional[dict]) -> str:
    first, last = window[0].node_index, window[-1].node_index
    carry = (
        "The previous part of the story ended in this scene (continue it if the story is still there, otherwise "
        f"start a new one): place={previous['place']!r}, time={previous['time']!r}, setting={previous['setting']!r}.\n\n"
        if previous else ""
    )
    return (
        "You are the sound designer for an audio drama. From the script lines below, produce a SCENE SHEET.\n\n"
        f"{carry}"
        "1. SCENES: split the lines into scenes: runs of consecutive lines in the same place and time. A new scene "
        "starts when the location changes, when time jumps (\"that evening\", \"the next morning\"), or when the story "
        "moves between inside and outside. Do not over-split: a conversation in one room is one scene. For each scene give:\n"
        '   - "start", "end": the first and last node index (inclusive). Scenes must cover every line from '
        f"{first} to {last} with no gaps.\n"
        '   - "place": short, e.g. "ashram courtyard", "kitchen".\n'
        '   - "time": e.g. "dawn", "afternoon", "night", or "unknown".\n'
        '   - "setting": "interior" or "exterior".\n'
        '   - "continues_previous": true only if the first scene continues the scene described above.\n'
        '   - "ambience": 1 or 2 short descriptions of the STEADY, continuous background sound of the place, phrased '
        'as a sound-library search, e.g. "morning birdsong", "quiet room tone", "light rain on a roof", "busy market '
        'crowd". It is a quiet bed that runs under the whole scene: no discrete events (a bell, a door, stirring, '
        'chopping, a phone ringing belong in EFFECTS, not here) and nothing loud or busy that would compete with speech. '
        'Keep it simple and common, so it can actually be found in a sound library. Use an empty list when the place '
        "would be silent or its sound would only distract.\n"
        "   - Keep a scene going when only the time of day drifts a little in the same room; start a new scene only for "
        "a real change of place or an explicit jump in time.\n\n"
        "2. EFFECTS: one-off sounds that the text states or clearly implies at a specific moment (a door creaking, "
        "a cup set down, footsteps on gravel, a car pulling up, thunder). Be conservative: an effect is only worth "
        "adding if a listener would miss it; no effects for emotions, thoughts, memories, dreams, metaphors or "
        "imagery (a seagull soaring in a daydream is not a sound in the scene), nor for sounds merely mentioned in "
        "passing; aim for roughly one effect per ten lines at most. Do NOT add a sound for speech itself, or for "
        "the ambience already given for the scene. Each effect is ONE single sound, never a combination "
        '("footsteps approaching, door creaking open" must be one or the other). For each effect give:\n'
        '   - "node": the node index of the line that mentions or causes it (narration lines count).\n'
        '   - "position": "before" if the sound should play first and then the line, "during" if it happens while the '
        'line is spoken, "after" if it follows the line.\n'
        '   - "sound": a short sound-library search phrase of at most 8 words, e.g. "wooden gate creaking open".\n\n'
        'Reply with one JSON object only, no markdown: {"scenes": [...], "effects": [...]}\n\n'
        "SCRIPT:\n" + "\n".join(_fmt_node(n) for n in window)
    )


def _clean_scene(s: dict) -> Optional[dict]:
    try:
        start, end = int(s["start"]), int(s["end"])
    except (KeyError, TypeError, ValueError):
        return None
    if end < start:
        return None
    amb = s.get("ambience") or []
    if isinstance(amb, str):
        amb = [amb]
    return {
        "start": start, "end": end,
        "place": str(s.get("place") or "unknown").strip(),
        "time": str(s.get("time") or "unknown").strip(),
        "setting": "interior" if str(s.get("setting", "")).lower().startswith("int") else "exterior",
        "continues_previous": bool(s.get("continues_previous")),
        "ambience": [str(a).strip() for a in amb if str(a).strip()][:2],
    }


def _direct_window(window: list[ScriptNode], previous: Optional[dict], model_name: str):
    prompt = _window_prompt(window, previous)
    try:
        resp = completion(model=model_name, messages=[{"role": "user", "content": prompt}], temperature=0.0)
        data = _parse_json(resp.choices[0].message.content)
    except Exception as e:
        print(f"  [scenes] window {window[0].node_index}-{window[-1].node_index} failed: "
              f"{type(e).__name__}: {str(e)[:120]}")
        return None
    scenes = [c for c in (_clean_scene(s) for s in data.get("scenes", [])) if c]
    return scenes, data.get("effects", [])


def _fit_scenes(scenes: list[dict], first: int, last: int, previous: Optional[dict]) -> list[dict]:
    """Clip to the window, sort, and close any gaps or overlaps so every node belongs to exactly one scene."""
    scenes = sorted((s for s in scenes if s["end"] >= first and s["start"] <= last), key=lambda s: s["start"])
    if not scenes:
        base = previous or {"place": "unknown", "time": "unknown", "setting": "interior", "ambience": []}
        return [{**base, "start": first, "end": last, "continues_previous": bool(previous)}]
    scenes[0]["start"] = first
    scenes[-1]["end"] = last
    for prev, cur in zip(scenes, scenes[1:]):
        cur["start"] = prev["end"] + 1
        if cur["start"] > cur["end"]:      # fully swallowed by the previous scene
            cur["end"] = cur["start"]
    scenes[-1]["end"] = max(scenes[-1]["end"], last)
    return [s for s in scenes if s["start"] <= s["end"]]


def _clean_effects(raw: list, valid: set[int]) -> list[dict]:
    out = []
    for e in raw or []:
        try:
            node = int(e["node"])
        except (KeyError, TypeError, ValueError):
            continue
        sound = re.sub(r"\s+", " ", str(e.get("sound", ""))).strip().strip(".")
        pos = str(e.get("position", "")).lower()
        if node not in valid or not sound or len(sound.split()) > 10:
            continue
        out.append({"node": node, "position": pos if pos in POSITIONS else "before", "sound": sound})
    return out


def _thin_effects(effects: list[dict], total_nodes: int) -> list[dict]:
    """Keep the sheet sparse: drop effects too close to the previous one, and cap the overall rate."""
    effects = sorted(effects, key=lambda e: e["node"])
    kept: list[dict] = []
    for e in effects:
        if kept and e["node"] - kept[-1]["node"] < MIN_EFFECT_GAP:
            continue
        kept.append(e)
    cap = max(1, total_nodes // MAX_EFFECT_RATE)
    return kept[:cap] if len(kept) > cap else kept


def build_scene_sheet(
    nodes: list[ScriptNode],
    model_name: str,
    progress_callback: Optional[Callable[..., None]] = None,       # (message, finished, total)
) -> dict:
    scenes: list[dict] = []
    effects: list[dict] = []
    valid = {n.node_index for n in nodes}
    windows = [nodes[i:i + WINDOW] for i in range(0, len(nodes), WINDOW)]
    for w, window in enumerate(windows, 1):
        if progress_callback:
            progress_callback(f"Scene sheet ({w}/{len(windows)})...", w - 1, len(windows))
        first, last = window[0].node_index, window[-1].node_index
        previous = scenes[-1] if scenes else None
        result = _direct_window(window, previous, model_name)
        if result is None:
            new_scenes = _fit_scenes([], first, last, previous)
            new_effects: list = []
        else:
            new_scenes = _fit_scenes(result[0], first, last, previous)
            new_effects = result[1]
        # a scene continuing across the window boundary extends the previous one instead of starting a new one
        if previous and new_scenes[0].get("continues_previous"):
            previous["end"] = new_scenes[0]["end"]
            new_scenes = new_scenes[1:]
        scenes.extend(new_scenes)
        effects.extend(_clean_effects(new_effects, {n.node_index for n in window} & valid))

    # adjacent scenes in the same place and setting are one scene (the model tends to split on a drifting "time")
    merged: list[dict] = []
    for s in scenes:
        p = merged[-1] if merged else None
        same_time = p and (p["time"].lower() == s["time"].lower()
                           or min(p["end"] - p["start"], s["end"] - s["start"]) < 9)
        if p and same_time and p["place"].lower() == s["place"].lower() and p["setting"] == s["setting"]:
            p["end"] = s["end"]
            p["ambience"] = p["ambience"] or s["ambience"]
        else:
            merged.append(s)
    scenes = merged

    for i, s in enumerate(scenes, 1):
        s.pop("continues_previous", None)
        s["id"] = i
    return {"scenes": scenes, "effects": _thin_effects(effects, len(nodes))}
