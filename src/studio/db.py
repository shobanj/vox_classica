"""
SQLite store for projects and jobs. Audio, text and the pipeline's own records stay as files in each project's folder.

Every call opens its own connection, so the server, the dispatcher thread and the job processes can all use it.
"""
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager

STUDIO = os.getenv("STUDIO_DIR", "data/studio").replace("\\", "/").rstrip("/")

# Job states. ACTIVE ones block a second job on the same project.
ACTIVE = ("queued", "running", "paused", "waiting")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, author TEXT NOT NULL DEFAULT '', slug TEXT NOT NULL,
    settings TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL,
    step TEXT NOT NULL DEFAULT '', step_index INTEGER NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT '',
    done INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
    retry_at REAL NOT NULL DEFAULT 0, request TEXT NOT NULL DEFAULT '', heartbeat REAL NOT NULL DEFAULT 0,
    created REAL NOT NULL, updated REAL NOT NULL);
"""


def project_dir(project_id: str) -> str:
    return f"{STUDIO}/{project_id}"


@contextmanager
def connect():
    os.makedirs(STUDIO, exist_ok=True)
    con = sqlite3.connect(f"{STUDIO}/studio.db", timeout=30)
    con.row_factory = sqlite3.Row
    try:
        with con:                               # commits, or rolls back on an error
            yield con
    finally:
        con.close()


def init() -> None:
    with connect() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(_SCHEMA)
        if "payload" not in [r["name"] for r in con.execute("PRAGMA table_info(jobs)")]:
            con.execute("ALTER TABLE jobs ADD COLUMN payload TEXT NOT NULL DEFAULT '{}'")
        if "steps" not in [r["name"] for r in con.execute("PRAGMA table_info(jobs)")]:
            con.execute("ALTER TABLE jobs ADD COLUMN steps TEXT NOT NULL DEFAULT '[]'")


# ---- projects ----------------------------------------------------------- #
def new_id() -> str:
    return uuid.uuid4().hex[:8]


def _project(row) -> dict:
    return {**dict(row), "settings": json.loads(row["settings"])}


def add_project(project_id: str, title: str, author: str, slug: str, settings: dict) -> None:
    now = time.time()
    with connect() as con:
        con.execute("INSERT INTO projects VALUES (?,?,?,?,?,?,?)",
                    (project_id, title, author, slug, json.dumps(settings), now, now))


def get_project(project_id: str) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    return _project(row) if row else None


def list_projects() -> list[dict]:
    with connect() as con:
        rows = con.execute("SELECT * FROM projects ORDER BY updated DESC").fetchall()
    return [_project(r) for r in rows]


def delete_project(project_id: str) -> None:
    with connect() as con:
        con.execute("DELETE FROM jobs WHERE project_id=?", (project_id,))
        con.execute("DELETE FROM projects WHERE id=?", (project_id,))


# ---- jobs --------------------------------------------------------------- #
def add_job(project_id: str, kind: str, state: str = "queued", payload: dict | None = None) -> int:
    now = time.time()
    with connect() as con:
        cur = con.execute("INSERT INTO jobs (project_id, kind, state, payload, created, updated) VALUES (?,?,?,?,?,?)",
                          (project_id, kind, state, json.dumps(payload or {}), now, now))
        con.execute("UPDATE projects SET updated=? WHERE id=?", (now, project_id))
        return cur.lastrowid


def get_job(job_id: int) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row else None


def latest_job(project_id: str, analysis: bool = True) -> dict | None:
    """The newest analysis job; with analysis=False, the newest of the smaller setup jobs."""
    with connect() as con:
        row = con.execute(f"SELECT * FROM jobs WHERE project_id=? AND kind {'=' if analysis else '!='} 'analyse' "
                          "ORDER BY id DESC LIMIT 1", (project_id,)).fetchone()
    return dict(row) if row else None


def open_tasks(project_id: str) -> list[dict]:
    """The smaller jobs still to be shown, oldest first: for each thing worked on, its newest job if that is still
    going or has failed."""
    with connect() as con:
        rows = con.execute("SELECT * FROM jobs WHERE project_id=? AND kind != 'analyse' ORDER BY id DESC LIMIT 100",
                           (project_id,)).fetchall()
    seen, out = set(), []
    for row in rows:
        job = {**dict(row), "payload": json.loads(row["payload"]), "steps": json.loads(row["steps"])}
        thing = (job["kind"], *(job["payload"].get(k) for k in ("tag", "term", "line_id", "target", "part")))
        if thing not in seen and job["state"] in (*ACTIVE, "failed"):
            out.append(job)
        seen.add(thing)
    return out[::-1]


def active_kinds(project_id: str) -> set[str]:
    marks = ",".join("?" * len(ACTIVE))
    with connect() as con:
        rows = con.execute(f"SELECT kind FROM jobs WHERE project_id=? AND state IN ({marks})",
                           (project_id, *ACTIVE)).fetchall()
    return {r["kind"] for r in rows}


def jobs_in(*states: str) -> list[dict]:
    marks = ",".join("?" * len(states))
    with connect() as con:
        rows = con.execute(f"SELECT * FROM jobs WHERE state IN ({marks}) ORDER BY id", states).fetchall()
    return [dict(r) for r in rows]


def update_job(job_id: int, only_in: tuple = (), **fields) -> bool:
    """Set columns on a job. With only_in, only if it is in one of those states (so two writers cannot collide)."""
    fields["updated"] = time.time()
    sql = f"UPDATE jobs SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?"      # column names come from our code
    args = [*fields.values(), job_id]
    if only_in:
        sql += f" AND state IN ({','.join('?' * len(only_in))})"
        args += only_in
    with connect() as con:
        return con.execute(sql, args).rowcount > 0
