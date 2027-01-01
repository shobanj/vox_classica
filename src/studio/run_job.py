"""
Runs one job, in its own process: `python -m src.studio.run_job <job id>`, started by the dispatcher with
STUDIO_DATA set to the project's folder.

One process per job because several pipeline settings are read when a module is imported, and because .env is read
fresh each time (a replaced API key works without restarting the server).
"""
import json
import math
import os
import re
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

from src.studio import db

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ANALYSE_STEPS = ["Clean the text", "Split into parts", "Find the characters", "Profile the characters",
                 "Choose the narrator", "Find who reads each document", "Suggest pronunciations"]


def next_utc_midnight() -> float:
    now = datetime.now(timezone.utc)
    return (now.replace(hour=0, minute=1, second=0, microsecond=0) + timedelta(days=1)).timestamp()


def plain(message) -> str:
    from rich.text import Text
    try:
        return Text.from_markup(str(message)).plain
    except Exception:
        return str(message)


class Checklist:
    """The activities of a job that has several, each with its own count, shown as a list that ticks off."""

    def __init__(self, activities: list[tuple[str, str]], overall: dict | None = None):
        """activities: [(label, pattern that its progress messages match)]. A pattern with two groups reads "item n of
        m" from the message. overall: a count kept above them."""
        self.patterns = [p for _, p in activities]
        self.items = [{"label": label, "state": "todo", "done": 0, "total": 0} for label, _ in activities]
        self.overall = overall

    def match(self, message: str) -> int | None:
        return next((i for i, p in enumerate(self.patterns) if re.search(p, message)), None)

    def at(self, index: int) -> None:
        """Work has reached this activity: the ones before it are finished."""
        for item in self.items[:index]:
            if item["state"] != "skipped":
                item["state"], item["done"] = "done", item["total"]
        if index < len(self.items) and self.items[index]["state"] != "skipped":
            self.items[index]["state"] = "running"

    def count(self, index: int, done: int, total: int) -> None:
        self.items[index]["done"], self.items[index]["total"] = int(done), int(total)

    def skip(self, index: int, why: str) -> None:
        self.items[index]["state"], self.items[index]["label"] = "skipped", f"{self.items[index]['label']}: {why}"

    def rows(self) -> list[dict]:
        return ([self.overall] if self.overall else []) + self.items


class DbBar:
    """Stands in for a rich progress bar: what the pipeline would draw is written to the job's row."""

    def __init__(self, job_id: int):
        self.job_id, self.done, self.total = job_id, 0, 0
        self.checklist: Checklist | None = None
        self.lock = threading.Lock()                # extractors report from several threads

    def add_task(self, description, total=None) -> int:
        self.done, self.total = 0, total or 0
        self.update(0, description=description)
        return 0

    def update(self, _task, description=None, completed=None, total=None, advance=None, **_):
        with self.lock:
            if total is not None:
                self.total = total
            if completed is not None:
                self.done = completed
            if advance:
                self.done += advance
            fields = {"done": int(self.done), "total": int(self.total)}
            if description is not None:
                fields["message"] = re.sub(r"^Phase [\d.& ]+:\s*", "", plain(description))
                at = self.checklist.match(fields["message"]) if self.checklist else None
                if at is not None:
                    self.checklist.at(at)
                    found = re.search(self.checklist.patterns[at], fields["message"])
                    if found.groups():                  # "Synthesizing 3/42": two are finished
                        self.checklist.count(at, int(found[1]) - 1, int(found[2]))
                    elif fields["message"].startswith(("Stitching", "Rendering audio")):
                        self.checklist.count(at, 0, 0)  # no count: it just takes a while
                    else:
                        self.checklist.count(at, self.done, self.total)
                    fields["steps"] = json.dumps(self.checklist.rows())
            db.update_job(self.job_id, **fields)

    def show(self) -> None:
        with self.lock:
            db.update_job(self.job_id, steps=json.dumps(self.checklist.rows()))


def make_reporter(job_id: int):
    from rich.console import Console
    from src.pipeline import Reporter

    class JobReporter(Reporter):
        def __init__(self):
            super().__init__(Console(force_terminal=False, width=120),
                             cancelled=lambda: db.get_job(job_id)["request"] != "")
            self.bar = DbBar(job_id)

        @contextmanager
        def task(self, description, total=None):
            self.check()
            yield self.bar, self.bar.add_task(description, total=total)

    return JobReporter()


def max_minutes_for(text: str, count: int) -> float:
    """The longest-part setting that splits this text into `count` parts, or as near as its breaks allow."""
    from src import parts
    if count <= 1:
        return 0
    total = parts.minutes_for(len(text.split()))
    low, high = total / count, total
    for _ in range(20):
        middle = (low + high) / 2
        if len(parts.plan_parts(text, middle)) > count:
            low = middle
        else:
            high = middle
    return round(high, 2)


def build_job(project: dict, job_id: int):
    from vox_classica import build_parser
    from src import config, pipeline

    loaded = config.load(f"{db.project_dir(project['id'])}/project.yaml")
    parser = build_parser()
    parser.set_defaults(**loaded.args)
    args = parser.parse_args([loaded.story_name])
    args.no_seed = True
    # In the studio, new voices are designed with ElevenLabs when there is a key; a voice already chosen is kept
    args.keep_voices = True
    if "voices" not in loaded.args and os.getenv("ELEVENLABS_API_KEY"):
        args.voices = "elevenlabs"
    return pipeline.Job(args, os.getenv("MODEL", "default-model"), make_reporter(job_id), loaded)


def analyse(job, project: dict, job_id: int) -> None:
    """Text to a reviewed-ready book: parts, cast, narrator, document readers, pronunciations."""
    from src import narrators, pipeline, pronunciation
    from src.models.schemas import ScriptNode

    def step(number: int):
        job.report.check()
        db.update_job(job_id, step=ANALYSE_STEPS[number], step_index=number, message="", done=0, total=0)
        job.report.log(f"--- {ANALYSE_STEPS[number]}")

    step(0)
    pipeline.clean(job)

    step(1)
    text = job.read(job.cleaned_path)
    wanted = int(project["settings"].get("parts") or 0)
    if wanted:
        job.args.max_minutes = max_minutes_for(text, wanted)
    pipeline.split(job)

    step(2)
    pipeline.discover(job)
    step(3)
    pipeline.profile(job)
    step(4)
    pipeline.prepare_voices(job)

    step(5)
    narrators.refresh(job.book, text, job.characters())

    step(6)
    if not pronunciation.load(job.book):
        paragraphs = [ScriptNode.model_construct(text=p, node_type="narration", speaker_tag="NARRATOR")
                      for p in text.split("\n") if p.strip()]
        try:
            with job.report.task("Finding words that need a pronunciation...") as (bar, task):
                pronunciation.propose(job.book, paragraphs, job.characters(), job.model,
                                      progress=job.report.updater(bar, task))
        except pipeline.Cancelled:
            raise
        except Exception as e:                        # the book is usable without suggestions
            job.report.log(f"Pronunciation suggestions skipped: {type(e).__name__}: {e}")
    from src.studio import tasks
    from src.studio.book import Book
    tasks.record_words(job, Book(project))


def _beat(job_id: int, stop: threading.Event) -> None:
    while not stop.wait(3):
        try:
            db.update_job(job_id, heartbeat=time.time())
        except Exception:
            pass


def main(job_id: int) -> None:
    job_row = db.get_job(job_id)
    project = db.get_project(job_row["project_id"])

    # The project's settings go in first, so they win over .env (the same order as the command line)
    from src import config
    os.environ.update(config.load(f"{db.project_dir(project['id'])}/project.yaml").env)
    load_dotenv(os.path.join(ROOT, ".env"))

    stop = threading.Event()
    threading.Thread(target=_beat, args=(job_id, stop), daemon=True).start()
    from src.llm import DailyLimitReached
    from src.pipeline import Cancelled
    try:
        job = build_job(project, job_id)
        if job_row["kind"] == "analyse":
            analyse(job, project, job_id)
            db.update_job(job_id, step_index=len(ANALYSE_STEPS))
        else:
            from src.studio import tasks
            from src.studio.book import Book
            tasks.KINDS[job_row["kind"]](job, Book(project), json.loads(job_row["payload"]), job_id)
        db.update_job(job_id, state="done", message="", request="", error="")
    except Cancelled:
        paused = db.get_job(job_id)["request"] == "pause"
        db.update_job(job_id, state="paused" if paused else "cancelled", request="")
    except DailyLimitReached as e:
        db.update_job(job_id, state="waiting", retry_at=next_utc_midnight(), error=str(e), request="")
    except KeyboardInterrupt:                          # the server is stopping: pick the job up next time
        db.update_job(job_id, state="queued")
    except BaseException as e:
        traceback.print_exc()
        db.update_job(job_id, state="failed", error=f"{type(e).__name__}: {e}"[:600], request="")
    finally:
        stop.set()


if __name__ == "__main__":
    main(int(sys.argv[1]))
