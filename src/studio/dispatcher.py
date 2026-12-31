"""
The queue: a thread in the server that runs one job at a time, each in its own process (run_job.py).

Job state lives in SQLite, so the queue survives a restart. A running job writes a heartbeat; one whose heartbeat has
stopped was cut off and goes back in the queue (finished work is kept, so it carries on where it stopped).
"""
import os
import subprocess
import sys
import threading
import time

from src.studio import db
from src.studio.run_job import ROOT

STALE_S = 20


def log_path(project_id: str) -> str:
    return f"{db.project_dir(project_id)}/job.log"


class Dispatcher:
    def __init__(self, command=None):
        self.command = command or [sys.executable, "-m", "src.studio.run_job"]
        self.child: subprocess.Popen | None = None
        self.job: dict | None = None
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stopping.set()
        self.thread.join(timeout=5)
        if self.child and self.child.poll() is None:
            self.child.terminate()
            db.update_job(self.job["id"], only_in=("running",), state="queued")

    def _loop(self) -> None:
        while not self.stopping.wait(0.5):
            try:
                self.tick()
            except Exception as e:                      # one bad job must not stop the queue
                print(f"[queue] {type(e).__name__}: {e}")

    def tick(self) -> None:
        now = time.time()
        if self.child:
            if self.child.poll() is None:
                return
            # The process ended. If it did not record how, it crashed.
            db.update_job(self.job["id"], only_in=("running",), state="failed",
                          error=f"The job stopped unexpectedly (exit {self.child.returncode}). See the log.")
            self.child = self.job = None

        for job in db.jobs_in("waiting"):
            if job["retry_at"] <= now:
                db.update_job(job["id"], only_in=("waiting",), state="queued", error="")

        running = db.jobs_in("running")
        for job in running:
            if now - job["heartbeat"] > STALE_S:
                db.update_job(job["id"], only_in=("running",), state="queued", request="")
        if any(now - j["heartbeat"] <= STALE_S for j in running):
            return                                      # a job from before a restart is still at work

        queued = sorted(db.jobs_in("queued"), key=lambda j: j["kind"] not in ("hear", "preview"))     # someone is waiting to listen
        if queued:
            self.launch(queued[0])

    def launch(self, job: dict) -> None:
        if not db.update_job(job["id"], only_in=("queued",), state="running", heartbeat=time.time(), request=""):
            return
        project_id = job["project_id"]
        env = {**os.environ, "STUDIO_DATA": db.project_dir(project_id), "STUDIO_DIR": db.STUDIO,
               "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        with open(log_path(project_id), "a", encoding="utf-8") as log:
            self.child = subprocess.Popen([*self.command, str(job["id"])], cwd=ROOT, env=env,
                                          stdout=log, stderr=subprocess.STDOUT)
        self.job = job
