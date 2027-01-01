"""
Starting a tab, or the whole project, afresh. Runs as a job (with STUDIO_DATA set).

Nothing is destroyed: what a reset removes is moved to history/reset_<time>/ in the project's folder. Designed
voices and spoken lines stay where they are, so making them again does not have to be paid for.
"""
import glob
import json
import os
import shutil
import time

from src import stamps
from src.studio import db
from src.studio.book import Book, BookError

TABS = ("project", "cast", "narrator", "voices", "pronunciation", "script", "render")
SCRIPT_FILES = ["scripts/*", "scenes/*", "edits/*", "previews/*", "offers/*", "history/*_?????.*",
                "history/*.scripts", "output/*.wav", "output/*.mp3"]


def _put_away(book: Book, folder: str, *patterns: str) -> None:
    for pattern in patterns:
        for found in glob.glob(book.path(*pattern.split("/"))):
            relative = os.path.relpath(found, book.folder)
            target = os.path.join(folder, relative)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.move(found, target)


def _forget(*steps: str) -> None:
    """Drop the records of what these steps were built from, so they count as not done."""
    for path in glob.glob(os.path.join(stamps.DIR, "*.json")):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in data.items() if k not in steps}, f, indent=2)


def reset(job, book: Book, tab: str, project_id: str) -> None:
    from src import narrators, parts, pipeline, pronunciation
    folder = book.path("history", f"reset_{time.strftime('%Y%m%d_%H%M%S')}_{tab}")

    if tab == "project":
        _put_away(book, folder, "cleaned", "parts", "profiles", "narrators", "pronunciations", "auditions", "state",
                  "index", "voices/chosen", "voices/pending", "voices/designs", "voices/offered.json",
                  *SCRIPT_FILES, "history/cast_*")
        db.add_job(project_id, "analyse")
    elif tab == "cast":
        _put_away(book, folder, "profiles", "narrators", "voices/pending", "voices/offered.json", *SCRIPT_FILES,
                  "history/cast_*")
        _forget("cast", "script", "script_cast", "render")
        db.add_job(project_id, "analyse")
    elif tab == "narrator":
        cast = book.cast()
        narrator = next((c for c in cast if book._is_narrator(c)), None)
        if not narrator:
            raise BookError("This book has no narrator yet.")
        vp = narrator.base_voice_profile
        vp.same_voice_as, vp.reference_audio_path, vp.seed_dialogue = "", "", ""
        vp.voice_locked, vp.physical_voice_notes = False, ""
        book.save_cast(cast)
        _put_away(book, folder, "narrators")
        pipeline.prepare_voices(job)
        narrators.refresh(job.book, job.read(job.cleaned_path), job.characters())
    elif tab == "voices":
        cast = book.cast()
        for c in cast:
            vp = c.base_voice_profile
            vp.reference_audio_path, vp.seed_dialogue, vp.voice_locked = "", "", False
        book.save_cast(cast)                            # the clips stay, so the cast's Undo can bring them back
        _put_away(book, folder, "voices/pending", "voices/offered.json")
    elif tab == "pronunciation":
        from src.models.schemas import ScriptNode
        _put_away(book, folder, "pronunciations", "auditions")
        paragraphs = [ScriptNode.model_construct(text=p, node_type="narration", speaker_tag="NARRATOR")
                      for p in job.read(job.cleaned_path).split("\n") if p.strip()]
        with job.report.task("Finding words that need a pronunciation...") as (bar, task):
            pronunciation.propose(job.book, paragraphs, job.characters(), job.model,
                                  progress=job.report.updater(bar, task))
    elif tab == "script":
        _put_away(book, folder, *SCRIPT_FILES, "parts")             # part breaks go back to where they fall
        _forget("script", "script_cast", "render")
        from src.studio.run_job import max_minutes_for
        wanted = int(book.project["settings"].get("parts") or 0)
        if wanted:
            job.args.max_minutes = max_minutes_for(job.read(job.cleaned_path), wanted)
        pipeline.split(job)
    elif tab == "render":
        _put_away(book, folder, "output/*.wav", "output/*.mp3")
        _forget("render")
    else:
        raise BookError("There is no such tab.")
