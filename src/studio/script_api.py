"""The API behind the Script screen: a part's lines, sound cues and scenes, and their recordings."""
import os

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse

from src.studio import db
from src.studio.book import BookError
from src.studio.script import Part, plan
from src.studio.setup_api import _apply, _book, _env

router = APIRouter(prefix="/api/projects/{project_id}/parts")


def _part(project_id: str, number: int) -> Part:
    return _apply(Part, _book(project_id), number)


def _editable(project_id: str, number: int) -> Part:
    part = _part(project_id, number)
    if db.active_kinds(project_id) & {"script", "fill", "match", "design_all", "render", "boundary", "reset"}:
        raise HTTPException(409, "A job is changing this project. Wait for it to finish, or stop it.")
    return part


@router.get("")
def parts(project_id: str):
    book = _book(project_id)
    return [{"n": p["n"], "minutes": p["minutes"], "label": p["label"], "written": Part(book, p["n"]).exists()}
            for p in plan(book)]


@router.get("/{number}")
def show(project_id: str, number: int):
    part = _part(project_id, number)
    nodes, sheet, edits = part.nodes(), _apply(part.sheet), part.edits()
    cues: dict[str, list] = {}
    for e in sheet["effects"]:
        cues.setdefault(e.get("line", ""), []).append(
            {"id": e["id"], "sound": e["sound"], "position": e["position"], "found": _is_sound(e.get("file")),
             "offers": part.offers(f"effect-{e['id']}")})
    scenes = []
    for s in sheet["scenes"]:
        files = s.get("ambience_files") or []
        scenes.append({"id": s["id"], "start": s.get("start_line"), "place": s.get("place", ""),
                       "time": s.get("time", ""), "room": s.get("room", ""),
                       "ambience": [{"sound": a, "found": i < len(files) and _is_sound(files[i]),
                                     "offers": part.offers(f"ambience-{s['id']}-{i}")}
                                    for i, a in enumerate(s.get("ambience", []))]})
    words = {n.line_id: part.preview_file(n) for n in nodes}
    return {
        "written": part.exists(), "can_undo": part.can_undo(), "scenes": scenes,
        "cast": sorted(({"tag": c.tag, "name": c.canonical_name} for c in part.book.cast()), key=lambda c: c["name"]),
        "lines": [{"id": n.line_id, "speaker": n.speaker_tag, "narration": n.node_type == "narration",
                   "text": n.tts_text or n.text, "paragraph_end": n.is_paragraph_end, "edited": n.line_id in edits,
                   "recorded": bool(words[n.line_id]),
                   "take": int(os.path.getmtime(words[n.line_id])) if words[n.line_id] else 0,
                   "cues": cues.get(n.line_id, [])} for n in nodes],
        "lost": [{"id": k, "was": e["original"], "text": e.get("tagged", "")} for k, e in edits.items() if e.get("lost")],
        "can_find": bool(os.getenv("FREESOUND_API_KEY") or _env("FREESOUND_API_KEY")),
        "can_generate": bool(os.getenv("ELEVENLABS_API_KEY") or _env("ELEVENLABS_API_KEY")),
    }


def _is_sound(path) -> bool:
    """A sound file the server may play: only from the shared sound library."""
    return bool(path) and path.replace("\\", "/").startswith("data/sounds/") and ".." not in path and os.path.exists(path)


# ---- lines --------------------------------------------------------------- #
@router.patch("/{number}/lines/{line_id}")
def change_line(project_id: str, number: int, line_id: str, body: dict = Body(...)):
    text, speaker = body.get("text"), body.get("speaker")
    _apply(_editable(project_id, number).change_line, line_id,
           None if text is None else str(text), None if speaker is None else str(speaker))


@router.post("/{number}/undo")
def undo(project_id: str, number: int):
    _apply(_editable(project_id, number).undo)


@router.delete("/{number}/lost/{line_id}")
def discard(project_id: str, number: int, line_id: str):
    _apply(_editable(project_id, number).discard_edit, line_id)


@router.get("/{number}/lines/{line_id}/audio")
def line_audio(project_id: str, number: int, line_id: str):
    part = _part(project_id, number)
    path = part.preview_file(_apply(part._node, part.nodes(), line_id))
    if not path:
        raise HTTPException(404, "not recorded")
    return FileResponse(path, media_type="audio/wav")


# ---- cues and scenes ------------------------------------------------------ #
@router.post("/{number}/cues")
def add_cue(project_id: str, number: int, body: dict = Body(...)):
    _apply(_editable(project_id, number).add_effect, str(body.get("line_id", "")), str(body.get("sound", "")),
           str(body.get("position", "before")))


@router.patch("/{number}/cues/{effect_id}")
def change_cue(project_id: str, number: int, effect_id: str, body: dict = Body(...)):
    sound, position = body.get("sound"), body.get("position")
    _apply(_editable(project_id, number).change_effect, effect_id, None if sound is None else str(sound),
           None if position is None else str(position))


@router.delete("/{number}/cues/{effect_id}")
def remove_cue(project_id: str, number: int, effect_id: str):
    _apply(_editable(project_id, number).remove_effect, effect_id)


@router.patch("/{number}/scenes/{scene_id}")
def change_scene(project_id: str, number: int, scene_id: int, body: dict = Body(...)):
    ambience, room = body.get("ambience"), body.get("room")
    _apply(_editable(project_id, number).change_scene, scene_id,
           ambience if isinstance(ambience, list) else None, None if room is None else str(room))


# ---- sounds ----------------------------------------------------------------- #
def _current_file(part: Part, target: str) -> str:
    sheet = part.sheet()
    kind, *rest = target.split("-")
    if kind == "effect":
        return part._effect(sheet, rest[0]).get("file") or ""
    scene, index = part._scene(sheet, int(rest[0])), int(rest[1])
    files = scene.get("ambience_files") or []
    return (files[index] if index < len(files) else "") or ""


@router.get("/{number}/sounds/{target}/audio")
def sound_audio(project_id: str, number: int, target: str, offer: int = -1):
    part = _part(project_id, number)
    _apply(part.offer_dir, target)                       # validates the target
    if offer >= 0:
        offers = part.offers(target)
        path = offers[offer]["file"] if offer < len(offers) else ""
    else:
        path = _apply(_current_file, part, target)
    if not _is_sound(path):
        raise HTTPException(404, "no such sound")
    return FileResponse(path, media_type="audio/wav")


@router.post("/{number}/sounds/{target}/choose")
def choose_sound(project_id: str, number: int, target: str, body: dict = Body(...)):
    _apply(_editable(project_id, number).choose_sound, target, int(body.get("offer", -1)))


# ---- audio ------------------------------------------------------------------ #
@router.get("/{number}/audio")
def part_audio(project_id: str, number: int, download: bool = False):
    part = _part(project_id, number)
    path = part.book.path("output", f"{part.unit}.mp3")
    if not os.path.exists(path):
        raise HTTPException(404, "not made yet")
    name = None
    if download:
        title = "".join(c for c in part.book.project["title"] if c.isalnum() or c in " -_").strip() or part.unit
        name = f"{title} - part {number}.mp3" if len(part.plan) > 1 else f"{title}.mp3"
    return FileResponse(path, media_type="audio/mpeg", filename=name)


# ---- jobs ------------------------------------------------------------------- #
@router.post("/{number}/tasks/{kind}", status_code=201)
def start(project_id: str, number: int, kind: str, body: dict = Body(default={})):
    part = _editable(project_id, number)
    every = kind in ("script", "render") and bool(body.get("all"))
    payload = {"part": 0 if every else number, "all": every, "again": bool(body.get("again"))}
    if kind == "preview":
        payload["line_id"] = str(body.get("line_id", ""))
        _apply(part._node, part.nodes(), payload["line_id"])
    elif kind == "sound":
        payload["target"], payload["generate"] = str(body.get("target", "")), bool(body.get("generate"))
        _apply(part.offer_dir, payload["target"])
        _apply(_current_file, part, payload["target"])
    elif kind == "boundary":
        payload["line_id"], payload["direction"] = str(body.get("line_id", "")), str(body.get("direction", ""))
        _apply(part._node, part.nodes(), payload["line_id"])
        if payload["direction"] not in ("previous", "next"):
            raise HTTPException(400, "Move to the previous or the next part.")
    elif kind == "render":
        if not every and not part.exists():
            raise HTTPException(409, "Write this part's script first.")
    elif kind != "script":
        raise HTTPException(404, "no such task")
    if kind != "preview" and db.active_kinds(project_id) - {"hear", "preview"}:
        raise HTTPException(409, "This project already has a job. Wait for it, or stop it.")
    return {"job": db.add_job(project_id, kind, payload=payload)}
