"""The API behind the Cast, Narrator, Voices and Pronunciation screens."""
import os

import yaml
from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse

from src import narrators
from src.studio import db
from src.studio.book import Book, BookError
from src.studio.tasks import MAIN_MENTIONS, REWRITE_CAST

router = APIRouter(prefix="/api/projects/{project_id}")


def _book(project_id: str) -> Book:
    """The book, once analysis has finished (there is nothing to set up before that)."""
    project = db.get_project(project_id)
    if not project:
        raise HTTPException(404, "no such project")
    last = db.latest_job(project_id)
    if not last or last["state"] != "done":
        raise HTTPException(409, "Analysis has not finished yet.")
    return Book(project)


def _editable(project_id: str) -> Book:
    book = _book(project_id)
    if db.active_kinds(project_id) & set(REWRITE_CAST):
        raise HTTPException(409, "A job is changing the cast. Wait for it to finish, or stop it.")
    return book


def _apply(change, *args):
    try:
        return change(*args)
    except BookError as e:
        raise HTTPException(400, str(e))


def _character(book: Book, c, counts: dict, duplicates: dict) -> dict:
    vp = c.base_voice_profile
    missing = [name for name, value in (("gender", vp.gender), ("age", vp.age_estimate or vp.age_range),
                                        ("accent", vp.accent)) if str(value).lower() in ("", "0", "unknown")]
    return {"tag": c.tag, "name": c.canonical_name, "aliases": c.aliases, "role": c.role,
            "narrator": c.tag == "NARRATOR" or c.is_narrator, "gender": vp.gender,
            "age": vp.age_estimate or "", "age_range": vp.age_range, "accent": vp.accent, "style": vp.temperament,
            "inferred": vp.inferred, "missing": missing, "mentions": counts.get(c.tag, 0),
            "duplicate_of": duplicates.get(c.tag, ""), "shares": vp.same_voice_as,
            "has_voice": bool(book.voice_file(c)), "locked": vp.voice_locked,
            # changes when the recording does, so a player does not go on playing the old one
            "version": int(os.path.getmtime(book.voice_file(c))) if book.voice_file(c) else 0,
            "candidates": book.candidates(c.tag)}


@router.get("/book")
def book_state(project_id: str):
    book = _book(project_id)
    cast = book.cast()
    counts, duplicates = book.mentions(cast), book.duplicates(cast)
    words = []
    to_design = [c.canonical_name for c in book.wanting_design(cast, counts, MAIN_MENTIONS)]
    for term, e in book.words().items():
        heard = e.get("auditioned") == e.get("respelling")
        status = ("rejected" if e.get("status") == "rejected" else
                  "changed" if e.get("edited") and not heard else
                  "approved" if e.get("status") == "approved" else "waiting")
        recorded = os.path.exists(book.audition_path(term))
        words.append({"term": term, "respelling": e.get("respelling", ""), "ipa": e.get("ipa", ""),
                      "sample": e.get("sample", ""), "status": status,
                      "recorded": recorded, "heard": heard and recorded})
    return {"cast": [_character(book, c, counts, duplicates) for c in cast], "can_undo": book.can_undo(),
            "documents": book.documents(), "own_documents": book.own_documents(), "words": words,
            "main_mentions": MAIN_MENTIONS, "to_design": to_design, "voice_source": _voice_source(book),
            "can_design": bool(os.getenv("ELEVENLABS_API_KEY") or _env("ELEVENLABS_API_KEY")),
            "has_library": os.path.exists("data/voices/voices.db")}


def _voice_source(book: Book) -> str:
    """Where new voices come from: "design" (ElevenLabs, the default when there is a key) or "library"."""
    chosen = _settings(book).get("voices")
    if chosen:
        return "design" if chosen == "elevenlabs" else "library"
    return "design" if os.getenv("ELEVENLABS_API_KEY") or _env("ELEVENLABS_API_KEY") else "library"


def _settings(book: Book) -> dict:
    path = book.path("project.yaml")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@router.put("/voice-source")
def change_voice_source(project_id: str, body: dict = Body(...)):
    book = _editable(project_id)
    source = body.get("source")
    if source not in ("design", "library"):
        raise HTTPException(400, "Choose designed or free voices.")
    settings = _settings(book)
    settings["voices"] = "elevenlabs" if source == "design" else "commonvoice"
    with open(book.path("project.yaml"), "w", encoding="utf-8") as f:
        yaml.safe_dump(settings, f, allow_unicode=True, sort_keys=False)
    return {"source": source}


@router.get("/voice-credits")
def voice_credits(project_id: str):
    """ElevenLabs credits remaining, or null if the key cannot say."""
    from src.audio.voice_designer import credits_left
    _book(project_id)
    key = os.getenv("ELEVENLABS_API_KEY") or _env("ELEVENLABS_API_KEY")
    return {"left": credits_left(key) if key else None}


def _env(name: str) -> str:
    from dotenv import dotenv_values
    from src.studio.run_job import ROOT
    return dotenv_values(os.path.join(ROOT, ".env")).get(name) or ""


# ---- cast ---------------------------------------------------------------- #
@router.patch("/cast/{tag}")
def change_character(project_id: str, tag: str, changes: dict = Body(...)):
    _apply(_editable(project_id).set_character, tag, changes)


@router.post("/cast")
def add_character(project_id: str, body: dict = Body(...)):
    return {"tag": _apply(_editable(project_id).add, str(body.get("name", "")))}


@router.post("/cast-merge")
def merge(project_id: str, body: dict = Body(...)):
    _apply(_editable(project_id).merge, [str(t) for t in body.get("tags", [])], str(body.get("keep", "")))


@router.delete("/cast/{tag}")
def remove(project_id: str, tag: str):
    _apply(_editable(project_id).remove, tag)


@router.post("/cast-undo")
def undo(project_id: str):
    _apply(_editable(project_id).undo)


@router.patch("/narrator")
def narrator(project_id: str, body: dict = Body(...)):
    _apply(_editable(project_id).set_narrator, str(body.get("tag", "")))


# ---- documents ------------------------------------------------------------ #
@router.patch("/documents/{start_line}")
def set_reader(project_id: str, start_line: int, body: dict = Body(...)):
    _apply(_editable(project_id).set_reader, start_line, str(body.get("reader") or narrators.DEFAULT))


@router.patch("/documents")
def own_documents(project_id: str, body: dict = Body(...)):
    _apply(_editable(project_id).set_own_documents, bool(body.get("own_documents")))


# ---- words ----------------------------------------------------------------- #
@router.patch("/words/{term}")
def change_word(project_id: str, term: str, body: dict = Body(...)):
    respelling = body.get("respelling")
    _apply(_editable(project_id).set_word, term, None if respelling is None else str(respelling), body.get("status"))


@router.post("/words-approve-heard")
def approve_heard(project_id: str):
    return {"approved": _apply(_editable(project_id).approve_heard)}


@router.post("/words/{term}/heard")
def heard_word(project_id: str, term: str):
    book = _book(project_id)
    # playing is allowed at any time; while a job holds the project, the word is just not marked
    if not db.active_kinds(project_id) & set(REWRITE_CAST):
        book.mark_heard(term)


@router.get("/words/{term}/audio")
def word_audio(project_id: str, term: str):
    book = _book(project_id)
    path = book.audition_path(term)
    if term not in book.words() or not os.path.exists(path):
        raise HTTPException(404, "not recorded yet")
    return FileResponse(path, media_type="audio/wav")


# ---- voices ----------------------------------------------------------------- #
def _find(book: Book, tag: str):
    return _apply(book._find, book.cast(), tag)


@router.get("/voices/{tag}/audio")
def voice_audio(project_id: str, tag: str):
    book = _book(project_id)
    path = book.voice_file(_find(book, tag))
    if not path:
        raise HTTPException(404, "no voice yet")
    return FileResponse(path, media_type="audio/wav")


@router.get("/voices/{tag}/candidates/{number}")
def candidate_audio(project_id: str, tag: str, number: int):
    book = _book(project_id)
    path = f"{book.pending_dir(_find(book, tag).tag)}/cand_{number}.wav"
    if not os.path.exists(path):
        raise HTTPException(404, "no such voice")
    return FileResponse(path, media_type="audio/wav")


@router.get("/voices/{tag}/description")
def description(project_id: str, tag: str):
    book = _book(project_id)
    return {"description": book.description(_find(book, tag))}


@router.post("/voices/{tag}/choose")
def choose(project_id: str, tag: str, body: dict = Body(...)):
    _apply(_editable(project_id).choose_candidate, tag, int(body.get("number", -1)))


@router.post("/voices/{tag}/discard")
def discard(project_id: str, tag: str):
    _apply(_editable(project_id).discard_candidates, tag)


@router.post("/voices/{tag}/lock")
def lock(project_id: str, tag: str, body: dict = Body(...)):
    _apply(_editable(project_id).lock, tag, bool(body.get("locked")))


# ---- jobs ------------------------------------------------------------------- #
@router.post("/tasks/{kind}", status_code=201)
def start_task(project_id: str, kind: str, body: dict = Body(default={})):
    book = _editable(project_id)
    payload = {}
    if kind in ("another", "design"):
        payload["tag"] = _find(book, str(body.get("tag", ""))).tag
    if kind == "design":
        payload["description"] = " ".join(str(body.get("description", "")).split())[:900]
        if len(payload["description"]) < 20:
            raise HTTPException(400, "Describe the voice in at least a sentence.")
    if kind == "hear":
        payload["term"] = str(body.get("term", ""))
        if payload["term"] not in book.words():
            raise HTTPException(400, "No such word.")
    if kind not in ("fill", "match", "design_all", "another", "design", "hear"):
        raise HTTPException(404, "no such task")
    if kind != "hear" and db.active_kinds(project_id) - {"hear", "preview"}:
        raise HTTPException(409, "This project already has a job. Wait for it, or stop it.")
    return {"job": db.add_job(project_id, kind, payload=payload)}
