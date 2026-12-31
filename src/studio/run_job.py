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


class DbBar:
    """Stands in for a rich progress bar: what the pipeline would draw is written to the job's row."""

    def __init__(self, job_id: int):
        self.job_id, self.done, self.total = job_id, 0, 0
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
            db.update_job(self.job_id, **fields)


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
