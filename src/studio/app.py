"""
The HTTP API, and the built React screens (web/dist). Single user, no login: it listens on 127.0.0.1 only, and
refuses requests made for another host name or from another website's page.
"""
import asyncio
import glob
import json
import math
import os
import sys
import subprocess
import re
import shutil
import time
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import yaml
from dotenv import dotenv_values
from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from src import parts
from src.pipeline import read_text_file
from src.studio import db
from src.studio.book import Book
from src.studio.reset import TABS as RESET_TABS
from src.studio.script import Part, plan as script_plan
from src.studio.tasks import MAIN_MENTIONS
from src.studio.dispatcher import Dispatcher, log_path
from src.studio.run_job import ANALYSE_STEPS, ROOT, max_minutes_for
from src.studio.script_api import router as script_routes
from src.studio.setup_api import router as setup_routes

MAX_TEXT_BYTES = 5_000_000
MAX_COVER_BYTES = 10_000_000
MAX_PART_MINUTES = 45          # the longest part offered (re-render and review time, not a technical limit)
LOCAL_HOSTS = ["127.0.0.1", "localhost"]


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    dispatcher = Dispatcher() if os.getenv("STUDIO_QUEUE", "1") != "0" else None
    if dispatcher:
        dispatcher.start()
    try:
        yield
    finally:
        if dispatcher:
            dispatcher.stop()


app = FastAPI(title="Vox Classica Studio", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)
app.include_router(setup_routes)
app.include_router(script_routes)


@app.middleware("http")
async def same_site_only(request: Request, call_next):
    """A page on another website can post a form to localhost; browsers say where such a request comes from."""
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and urlparse(origin).hostname not in LOCAL_HOSTS:
        return JSONResponse({"detail": "request from another site refused"}, status_code=403)
    return await call_next(request)


# ---- helpers ------------------------------------------------------------- #
def _project_or_404(project_id: str) -> dict:
    project = db.get_project(project_id)
    if not project:
        raise HTTPException(404, "no such project")
    return project


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:40] or "story"


async def _read_text(upload: UploadFile) -> bytes:
    if not (upload.filename or "").lower().endswith(".txt"):
        raise HTTPException(400, "The story must be a plain text (.txt) file.")
    data = await upload.read(MAX_TEXT_BYTES + 1)
    if len(data) > MAX_TEXT_BYTES:
        raise HTTPException(400, "The text is larger than 5 MB.")
    if b"\x00" in data or not data.strip():
        raise HTTPException(400, "This does not look like a text file with a story in it.")
    return data


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(encoding).replace("\r\n", "\n")
        except UnicodeDecodeError:
            continue
    return ""


def _part_limits(words: int) -> dict:
    minutes = parts.minutes_for(words)
    fewest = max(1, math.ceil(minutes / MAX_PART_MINUTES))
    return {"words": words, "minutes": round(minutes), "min_parts": fewest,
            "max_parts": max(fewest, math.ceil(minutes / 5)), "default_parts": max(fewest, math.ceil(minutes / 20))}


# ---- upload -------------------------------------------------------------- #
@app.post("/api/preview")
async def preview(file: UploadFile = File(...), count: int = Form(0)):
    """What a text would become: its length, and the parts for the number chosen."""
    text = _decode(await _read_text(file))
    info = _part_limits(len(text.split()))
    count = min(max(count or info["default_parts"], info["min_parts"]), info["max_parts"])
    plan = parts.plan_parts(text, max_minutes_for(text, count))
    lengths = [p["minutes"] for p in plan]
    first = next((line.strip() for line in text.split("\n") if line.strip()), "")
    title, author = parts.title_and_author(first) if len(first) < 120 else ("", "")
    name = os.path.splitext(os.path.basename(file.filename))[0].replace("_", " ").title()
    return {**info, "count": count, "parts": len(plan), "shortest": min(lengths), "longest": max(lengths),
            "title": title if author else name, "author": author}


@app.post("/api/projects", status_code=201)
async def create_project(file: UploadFile = File(...), cover: UploadFile | None = File(None),
                         title: str = Form(...), author: str = Form(""), narration: str = Form("expressive"),
                         scene_transition: str = Form("chime"), count: int = Form(0)):
    title, author = " ".join(title.split())[:120], " ".join(author.split())[:120]
    if not title:
        raise HTTPException(400, "Give the story a title.")
    if narration not in ("off", "selective", "expressive", "all"):
        raise HTTPException(400, "Unknown narration setting.")
    if scene_transition not in ("none", "pause", "chime"):
        raise HTTPException(400, "Unknown scene change setting.")
    data = await _read_text(file)
    info = _part_limits(len(_decode(data).split()))
    count = count or info["default_parts"]
    if not info["min_parts"] <= count <= info["max_parts"]:
        raise HTTPException(400, f"Choose between {info['min_parts']} and {info['max_parts']} parts.")
    image, extension = b"", ""
    if cover and cover.filename:
        extension = os.path.splitext(cover.filename)[1].lower()
        image = await cover.read(MAX_COVER_BYTES + 1)
        if extension not in (".jpg", ".jpeg", ".png") or len(image) > MAX_COVER_BYTES:
            raise HTTPException(400, "The cover must be a JPG or PNG of at most 10 MB.")

    project_id, slug = db.new_id(), _slug(title)
    folder = db.project_dir(project_id)
    os.makedirs(f"{folder}/raw", exist_ok=True)
    with open(f"{folder}/raw/{slug}.txt", "wb") as f:
        f.write(data)
    env = dotenv_values(os.path.join(ROOT, ".env"))
    settings = {"story": slug, "title": title, "narration": narration, "scene_transition": scene_transition,
                "engine": os.getenv("TTS_ENGINE") or env.get("TTS_ENGINE") or "fish-audio"}
    if author:
        settings["author"] = author
    if image:
        settings["cover"] = f"{folder}/cover{extension}"
        with open(settings["cover"], "wb") as f:
            f.write(image)
    with open(f"{folder}/project.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(settings, f, allow_unicode=True, sort_keys=False)
    db.add_project(project_id, title, author, slug, {**settings, "parts": count})
    db.add_job(project_id, "analyse")
    return {"id": project_id}


# ---- projects ------------------------------------------------------------ #
def _lines(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _results(project: dict) -> dict:
    """What analysis has produced so far, read from the project's files."""
    folder, slug = db.project_dir(project["id"]), project["slug"]
    cast = []
    for c in _lines(f"{folder}/profiles/{slug}.jsonl"):
        voice = c.get("base_voice_profile") or {}
        cast.append({"tag": c.get("tag"), "name": c.get("canonical_name"), "aliases": c.get("aliases", []),
                     "role": c.get("role", ""), "gender": voice.get("gender", ""),
                     "age": voice.get("age_estimate") or voice.get("age_range", ""), "accent": voice.get("accent", "")})
    plan = _json(f"{folder}/parts/{slug}/plan.json", [])
    documents = _json(f"{folder}/narrators/{slug}.json", {}).get("entries", [])
    words = _json(f"{folder}/pronunciations/{slug}.json", {})
    return {"cast": cast, "parts": [{k: p[k] for k in ("n", "minutes", "label")} for p in plan],
            "documents": len(documents), "words": len(words)}


def _summary(project: dict) -> dict:
    return {"id": project["id"], "title": project["title"], "author": project["author"],
            "updated": project["updated"], **_jobs(project["id"])}


def _jobs(project_id: str) -> dict:
    """The analysis job, which is the project's status, and the smaller jobs still to be shown."""
    return {"job": db.latest_job(project_id), "tasks": db.open_tasks(project_id)}


@app.get("/api/projects")
def projects():
    return [_summary(p) for p in db.list_projects()]


@app.get("/api/projects/{project_id}")
def project(project_id: str):
    p = _project_or_404(project_id)
    log = ""
    if os.path.exists(log_path(project_id)):
        with open(log_path(project_id), "rb") as f:
            f.seek(max(0, os.path.getsize(log_path(project_id)) - 6000))
            log = f.read().decode("utf-8", "replace")
    return {**_summary(p), "settings": p["settings"], "steps": ANALYSE_STEPS, "results": _results(p), "log": log}


def _not_busy(project_id: str) -> None:
    if any(j["project_id"] == project_id for j in db.jobs_in("running")):
        raise HTTPException(409, "Stop the running job first.")


@app.post("/api/projects/{project_id}/duplicate", status_code=201)
def duplicate(project_id: str):
    source = _project_or_404(project_id)
    _not_busy(project_id)
    copy_id = db.new_id()
    old, new = db.project_dir(project_id), db.project_dir(copy_id)
    shutil.copytree(old, new, ignore=shutil.ignore_patterns("job.log"))
    title = f"{source['title']} (copy)"
    # paths saved inside the project point at its own folder
    with open(f"{new}/project.yaml", encoding="utf-8") as f:
        settings = yaml.safe_load(f)
    if settings.get("cover"):
        settings["cover"] = settings["cover"].replace(old, new)
    with open(f"{new}/project.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(settings, f, allow_unicode=True, sort_keys=False)
    for path in glob.glob(f"{new}/profiles/*") + glob.glob(f"{new}/history/*"):
        with open(path, encoding="utf-8") as f:
            content = f.read()
        if f"{old}/" in content:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content.replace(f"{old}/", f"{new}/"))
    db.add_project(copy_id, title, source["author"], source["slug"], {**source["settings"], **settings})
    last = db.latest_job(project_id)
    if last:                                     # a finished analysis is copied too; an unfinished one is paused
        job_id = db.add_job(copy_id, "analyse", "done" if last["state"] == "done" else "paused")
        db.update_job(job_id, step=last["step"], step_index=last["step_index"])
    return {"id": copy_id}


@app.delete("/api/projects/{project_id}", status_code=204)
def delete(project_id: str):
    _project_or_404(project_id)
    _not_busy(project_id)
    db.delete_project(project_id)               # first, so the queue cannot start a job on a half-removed folder
    shutil.rmtree(db.project_dir(project_id), ignore_errors=True)


_render_seen: dict[str, tuple] = {}                  # project -> (what its files looked like, the answer)


def _signature(project_id: str) -> tuple:
    newest, count = 0.0, 0
    for root, folders, files in os.walk(db.project_dir(project_id)):
        if "history" in folders:
            folders.remove("history")
        for name in files:
            if name != "job.log":
                count += 1
                newest = max(newest, os.path.getmtime(os.path.join(root, name)))
    env = os.path.join(ROOT, ".env")
    return count, newest, os.path.getmtime(env) if os.path.exists(env) else 0


@app.get("/api/projects/{project_id}/progress")
def progress(project_id: str):
    """How far each tab has got: done, part, stale (needs doing again) or todo."""
    project = _project_or_404(project_id)
    last = db.latest_job(project_id)
    book = Book(project)
    cast = book.cast() if last and last["state"] == "done" else []
    if not cast:
        return {}

    def of(done: int, total: int) -> str:
        return "done" if total and done == total else "part" if done else "todo"

    counts = book.mentions(cast)
    main = [c for c in cast if c.tag == "NARRATOR" or c.is_narrator or counts.get(c.tag, 0) >= MAIN_MENTIONS]
    known = [c for c in main if all(str(v).lower() not in ("", "0", "unknown") for v in (
        c.base_voice_profile.gender, c.base_voice_profile.age_estimate or c.base_voice_profile.age_range,
        c.base_voice_profile.accent))]
    narrator = next((c for c in cast if book._is_narrator(c)), None)
    words = book.words().values()
    decided = [w for w in words if w.get("status") in ("approved", "rejected")]
    parts_plan = script_plan(book)
    written = [p for p in parts_plan if Part(book, p["n"]).exists()]
    try:
        audio = [s["state"] for s in render_status(project_id)] if written else []
    except HTTPException:                              # the other marks still stand
        audio = []
    made = audio.count("ready")
    return {
        "analysis": "done",
        "cast": of(len(known), len(main)),
        "narrator": "done" if narrator and narrator.base_voice_profile.gender not in ("", "unknown") else "todo",
        "voices": of(sum(1 for c in main if book.voice_file(c)), len(main)),
        "pronunciation": of(len(decided), len(words)) if words else "done",
        "script": of(len(written), len(parts_plan)),
        "render": "stale" if "out_of_date" in audio else of(made, len(parts_plan)),
    }


@app.post("/api/projects/{project_id}/reset", status_code=201)
def start_afresh(project_id: str, body: dict = Body(...)):
    _project_or_404(project_id)
    _not_busy(project_id)
    tab = body.get("tab")
    if tab not in RESET_TABS:
        raise HTTPException(400, "There is no such tab.")
    if tab != "project" and (db.latest_job(project_id) or {}).get("state") != "done":
        raise HTTPException(409, "Wait for analysis to finish.")
    return {"job": db.add_job(project_id, "reset", payload={"target": tab})}


@app.get("/api/projects/{project_id}/render")
def render_status(project_id: str):
    """What each part's audio is like, and what making it would take."""
    _project_or_404(project_id)
    signature = _signature(project_id)
    if project_id in _render_seen and _render_seen[project_id][0] == signature:
        return _render_seen[project_id][1]
    env = {**os.environ, "STUDIO_DATA": db.project_dir(project_id), "PYTHONIOENCODING": "utf-8"}
    run = subprocess.run([sys.executable, "-W", "ignore", "-m", "src.studio.status", project_id], cwd=ROOT, env=env,
                         capture_output=True, text=True, encoding="utf-8", timeout=180)
    if run.returncode:
        print(run.stderr[-3000:])
        raise HTTPException(500, "Could not work out what needs rendering: " + run.stderr.strip().split("\n")[-1][:300])
    answer = json.loads(run.stdout.strip().split("\n")[-1])
    _render_seen[project_id] = (signature, answer)
    return answer


# ---- jobs ---------------------------------------------------------------- #
@app.post("/api/projects/{project_id}/analyse", status_code=201)
def analyse_again(project_id: str):
    _project_or_404(project_id)
    last = db.latest_job(project_id)
    if last and last["state"] in db.ACTIVE:
        raise HTTPException(409, "This project already has a job.")
    return {"job": db.add_job(project_id, "analyse")}


@app.post("/api/jobs/{job_id}/{action}")
def job_action(job_id: int, action: str):
    if action not in ("pause", "resume", "cancel") or not db.get_job(job_id):
        raise HTTPException(404, "no such job or action")
    if action == "resume":
        changed = db.update_job(job_id, only_in=("paused", "waiting"), state="queued", error="", request="")
    else:
        # a running job is asked to stop between items; one not started changes state at once
        target = "paused" if action == "pause" else "cancelled"
        waiting = ("queued", "waiting") if action == "pause" else ("queued", "waiting", "paused")
        if action == "cancel" and db.get_job(job_id)["kind"] != "analyse":
            waiting += ("failed",)                              # dismisses a failed smaller job
        changed = (db.update_job(job_id, only_in=waiting, state=target, request="") or
                   db.update_job(job_id, only_in=("running",), request=action))
    if not changed:
        raise HTTPException(409, f"The job cannot {action} now.")
    return db.get_job(job_id)


@app.get("/api/events")
async def events(request: Request):
    """Server-sent events: the latest job of every project, sent whenever anything about one changes."""
    async def stream():
        last, quiet = None, time.time()
        while not await request.is_disconnected():
            jobs = {p["id"]: _jobs(p["id"]) for p in db.list_projects()}
            # a heartbeat alone is not news
            quietened = lambda j: j and {f: j[f] for f in j if f not in ("heartbeat", "updated")}
            seen = json.dumps({k: [quietened(v["job"]), [quietened(t) for t in v["tasks"]]] for k, v in jobs.items()},
                              sort_keys=True)
            if seen != last:
                last, quiet = seen, time.time()
                yield f"data: {json.dumps(jobs)}\n\n"
            elif time.time() - quiet > 15:
                quiet = time.time()
                yield ": still here\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


DIST = os.path.join(ROOT, "web", "dist")
if os.path.isdir(DIST):
    app.mount("/", StaticFiles(directory=DIST, html=True), name="web")
