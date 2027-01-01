# Vox Classica Studio: web interface design

Status: 2026-12-31. Stages 1 to 5 (section 9) are built.
Mockup: https://claude.ai/artifact/Rdjzz6M3Lzi91KXPtAmXHC (private; sample data, most buttons do nothing)

## 1. Goal and scope

Take a story from a text file to a finished audio drama in a browser, reviewing and correcting each step, and
return to any step later without redoing unaffected work.

- Single user, running on this machine, using the models configured in `.env`.
- The command line keeps working on the same pipeline code.
- Not in scope: accounts, hosting, billing, several people editing at once.

The server listens on `127.0.0.1` only. It has no login, so it must not be exposed to the network.

## 2. Workflow

| Screen | Scope | Main actions |
|---|---|---|
| Projects | all | New, resume, duplicate, delete |
| 1. Upload | book | Text file, title, author, cover, narration, scene change, number of parts |
| 2. Cast | book | Tick and merge, edit gender / age / accent, remove, add, fill missing, undo |
| 3. Narrator | book | Default narrator; optionally let characters read their own documents |
| 4. Voices | book | Play, change, design, lock |
| 5. Pronunciation | book | Hear, correct, approve or reject |
| 6. Scenes and sounds | part | Ambience, room, effects and when each plays; find another or generate |
| 7. Script | part | Edit text and tags, change speaker, add a sound, re-voice, move the part break |
| 8. Render | book | Render, pause, resume, stop, re-render; play and download each part |

Script and scene sheet are generated in one job, because the scene sheet is built from the script. Sounds are
reviewed first, then appear inline in the script.

Each step has **Approve and continue**. **Run all** carries on with defaults and stops only when a step cannot
proceed. Approval is not a lock: any step can be reopened.

### 2.1 Upload and parts

- The user chooses the number of parts; the screen shows the resulting length of each.
- Minimum parts = `ceil(total minutes / 45)`. A story under 45 minutes can be one part. 45 is a judgement about
  re-render and review time, not a technical limit.
- Breaks follow chapter ends, section breaks, dated entries, then paragraphs (`src/parts.py`), so the count is
  approximate.

### 2.2 Cast

Merging asks which name to keep; the others become its aliases. The screen flags missing age or accent,
probable duplicates and probable false matches. Inferred values are marked as inferred.

### 2.3 Narrator

One default narrator with suggested gender, age, accent and style. A switch, **characters read their own letters
and diaries**, shows the per-document reader list only when the story has such documents.

### 2.4 Voices

Credits are not shown. A message appears only when a design cannot run.

**Redesign** generates a new reference voice from an editable description (prefilled from the cast profile).
The designer already receives three candidates and picks one by pitch; the screen lets the user listen and pick,
with the pitch check as a warning. The old voice is kept until the new one is accepted.

### 2.5 Pronunciation

Status per word: **Waiting**, **Approved**, **Changed, not heard**, **Rejected** (leave as written). Only approved
words change the audio. Filters by status; approve all heard.

### 2.6 Script

A continuous manuscript with sound cues inline. Selecting a line shows its controls. Part selector with previous
and next.

Moving a part break: "this line and all above go to the previous part" or "this line and all below go to the next
part". Moving a middle block is not offered, since it would reorder the story.

### 2.7 Sounds

Cues are stored apart from the text and attached to a line as `before`, `during` or `after`. The voice model
never sees them.

### 2.8 Render

A row per part: progress, state (queued, voicing, mixing, ready, out of date, waiting for quota, failed) and
actions. The old audio stays playable while a part is out of date. Flagging a line opens it in the script.

## 3. Architecture

```
Browser (React)  <-- HTTP + server-sent events -->  FastAPI  --  SQLite
                                                       |           |
                                                    job queue  ----+
                                                       |
                                                 one worker process
                                                       |
                                          pipeline phases in src/ (as used by the CLI)
```

One worker process is enough for one user and keeps calls within free-tier rate limits. No Redis or Celery.

## 4. Data

### 4.1 Storage

SQLite holds projects, records, edits, dependency hashes and jobs. Audio and other large files stay on disk:

```
data/studio/<project_id>/
    source.txt  cover.*
    voices/<character_id>/      reference clip, transcript, description
    clips/<hash>.wav            one spoken line, named by its inputs
    sounds/                     files chosen for this project
    output/part_NN.wav|mp3
```

Copying a voice into the project means one project can never change another's.

### 4.2 Records

| Record | Key fields |
|---|---|
| Project | id, title, author, settings, step reached |
| Part | id, number, first and last line |
| Character | id, name, aliases, `VoiceProfile`, voice id, locked |
| Document | heading, writer, reader |
| Line | **stable id**, order, speaker, type, text, tagged text, emotion |
| Scene | first and last line id, ambience, room, positions |
| Cue | line id, before / during / after, sound, file |
| Word | term, respelling, status, last respelling heard |
| Job | kind, target, state, progress, error, retry time |

Lines need a stable id. Today `node_index` is a position, and it is part of the clip cache key and the anchor for
sound effects, so inserting or moving a line would re-voice later lines and shift cues.

### 4.3 Generated values and edits

Every editable field stores two values: what the pipeline generated and what the user set. The effective value is
the user's if present. Regeneration replaces only the generated value. If the underlying line no longer exists,
the edit is listed for the user to re-apply or discard, never silently dropped.

## 5. Dependencies and rebuilding

The same idea as a makefile, with two differences: it compares **content hashes, not file dates**, and works on
**single lines and cues, not whole files**. Each built item stores the hash of its inputs; a different hash means
out of date.

A clip's hash covers: the text sent to the voice model (after tag clean-up and approved respellings), voice
reference audio, model, sampling settings and speed.

A part mix's hash covers: its ordered clip hashes, cues, scenes, pauses, mastering settings and metadata.

| Change | Rebuild |
|---|---|
| A character's voice | that character's clips, then affected mixes |
| An approved pronunciation | lines containing the word, then mixes |
| A line's text, tags or emotion | that clip, then the mix |
| Speaker of a line | that clip, then the mix |
| Sound, room, pause or mastering setting | mix only |
| A part break | both mixes; clips are reused |
| Cast merge | speaker labels, then clips whose voice changed |
| Narrator or document reader | that reader's clips, then mixes |
| TTS model | all clips; ask before doing it |
| Source text | affected parts' scripts; edits re-matched by text |

Marking out of date is automatic. **Rebuilding is not**: the user starts it, having seen how many lines and parts
it covers. Script generation is never re-run just because the cast file changed.

## 6. Jobs

Kinds: analyse (split, cast, narrators, pronunciation), script (with scenes), voice design, find sounds, render
part, preview line.

- States: queued, running, paused, waiting for quota, done, failed, cancelled.
- Line preview goes to the front of the queue.
- Pause and stop take effect between items; a line already being voiced finishes. Finished clips are kept, so
  resume continues where it stopped.
- A daily-limit error sets **waiting for quota** with a retry time. It is not a failure.
- Progress is sent over server-sent events. Job state is in SQLite, so it survives a restart.

## 7. API outline

```
GET/POST        /projects                      GET/DELETE /projects/{id}
POST            /projects/{id}/duplicate
GET/PATCH       /projects/{id}/cast            POST /projects/{id}/cast/merge
GET/PATCH       /projects/{id}/narrator
POST            /projects/{id}/voices/{cid}/design      POST .../voices/{cid}/choose
GET/PATCH       /projects/{id}/words
GET/PATCH       /projects/{id}/parts/{n}/lines|scenes|cues
POST            /projects/{id}/parts/{n}/boundary
POST            /projects/{id}/render          GET /projects/{id}/stale
GET             /jobs     POST /jobs/{id}/pause|resume|cancel     GET /events
```

## 8. Changes needed in the existing pipeline

1. Break `vox_classica.py` into callable steps that take inputs and return results, with progress and
   cancellation callbacks instead of console output. The CLI becomes a caller of those steps.
2. Give lines stable ids; key clips by content hash; anchor cues to ids.
3. Replace the file-date checks with the input hashes of section 5.
4. Make "voice one line" callable on its own for previews.
5. Return the three design candidates to the caller instead of always choosing.
6. Add a **rejected** pronunciation status.

Already present and reusable: part splitting, cast discovery and profiling, narrator detection, pronunciation
proposals, scene sheet and sound library, stitcher, mastering, project settings (`src/config.py`).

Stage 1 did items 1 to 4. One limit remains for stage 2: several settings are read when a module is imported, so
the worker must run each project's job in its own process.

## 9. Build order

| Stage | Contents | Done when |
|---|---|---|
| 1 | Steps callable from code; stable ids; content hashes | CLI output unchanged; editing one line re-voices only that line |
| 2 | SQLite store, job queue, Projects, Upload, progress | A story can be uploaded and analysed from the browser |
| 3 | Cast, Narrator, Voices, Pronunciation | A book can be set up without editing files |
| 4 | Scenes and sounds, Script, line preview | A line can be fixed and heard in the browser |
| 5 | Render screen, rebuild of out-of-date items, part breaks | A change shows what is stale and rebuilds only that |

Stage 2 notes: the queue is a thread in the server that starts one process per job (`src/studio/`); each project's
files are under `data/studio/<id>/`, chosen with `STUDIO_DATA` (`src/paths.py`). Analysis does not choose voices;
that is stage 3, which must also keep voice file paths valid when a project is duplicated. Analysis suggests
pronunciations from the whole text, before any script exists.

Stage 3 notes: the screens edit the project's own files (`src/studio/book.py`); slower actions are jobs
(`src/studio/tasks.py`). A voice the user chooses is marked `voice_locked`. Cast history gives undo. Not built from
section 2: flagging probable false matches, and showing which values the user changed
(the cast as analysed is kept beside the edited one, for that).

Stage 4 notes: line changes are written into the part's script and also recorded against the words the line had when
written, so they survive writing it again (`src/studio/script.py`). Sounds are edited on the script screen; there is
no separate sounds screen. A line preview is made the way a render makes it, so a render can reuse the clip. The
progress of smaller jobs appears beside the item and in a bar pinned to the bottom. Moving a part break is stage 5.

Stage 5 notes: what is out of date is worked out by a short process with the project's settings
(`src/studio/status.py`). Moving a part break (`src/studio/boundary.py`) needs both parts written, and clears the
undo history. A moved break is marked in the parts plan so that the command line keeps it. Not built from section
2.8: flagging a line while listening.

Added after first use: the narrator tab chooses between a separate storyteller and a character; all parts can be
written in one job; a job with several activities lists them, each with its own progress.

Stage 1 carries the most risk and pays off for the command line too.

## 10. Open questions

1. Should existing books (Dracula's cast, scripts, designed voices and clips) be imported? Importing avoids
   spending again on voices and speech; it needs a one-off converter.
2. Should voices be reusable across projects through a voice library? Not planned for the first version.
3. Is 45 minutes the right maximum part length?
4. Decided in stage 2: React, built with Vite (`web/`).
