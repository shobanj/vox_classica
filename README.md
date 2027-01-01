# Vox Classica

Turn a short story (plain text) into a full-cast audio drama.

Give it a `.txt` story. It finds the characters, works out who each one is (gender, age, accent, temperament), picks or
designs a distinct voice for each, has a narrator read the rest, adds emotion to the delivery, and mixes in ambience and
sound effects scene by scene. The result is one WAV and one MP3.

```
story.txt ──► characters ──► voices ──► script with emotion ──► scenes & sounds ──► story.wav / story.mp3
```

See [DESIGN.md](DESIGN.md) for how each phase works.

## Quick start

**Requirements:** [uv](https://docs.astral.sh/uv/), Python 3.12 (uv installs it), an LLM API key, and a speech engine
(see below). ffmpeg is bundled through `imageio-ffmpeg`, so nothing else is needed.

```bash
git clone https://github.com/shobanj/vox_classica.git
cd vox_classica
uv sync                      # note: pulls in torch and parler-tts, so the first install is large
cp .env.example .env         # then add your keys
```

Put your story in `data/raw/<name>.txt` and run it:

```bash
uv run vox_classica.py <name> --tts fish-audio
```

The audio is written to `data/output/<name>.wav` and `data/output/<name>.mp3`.

A story needs no special formatting. Project Gutenberg texts work; the headers, footers and page numbers are removed.
Short stories (a few thousand words) are the intended size.

## Web interface

It covers setting up a book and checking its scripts: upload and analysis (with progress, pause and stop), then tabs to edit the cast, the
narrator and who reads each document, to choose or design voices, to check pronunciations, to edit each part's
script and sounds, and to make the audio.

- **Voices** are designed with ElevenLabs when `.env` has a key (uses credits), both from the Voices tab and for any
  speaker still without one at render time. A warning lists who will get one before anything is spent. The Voices
  tab can switch a project to looking up free library voices instead.
- Each tab shows how far it has got: ✓ done, ◐ partly done, ! out of date.
- **Start afresh**, at the foot of each tab, clears that step's work and whatever was built on it. The Analysis tab
  does it for the whole project. What is cleared moves to the project's `history/reset_…` folder. Designed voices and
  spoken lines are kept, so they are not paid for twice.
- **Render** shows each part as not made, ready or out of date, with how many lines would have to be spoken. Nothing
  is rebuilt until you ask. The earlier audio stays playable, and each part can be downloaded as MP3.
- On a book with several parts, a selected line can move its paragraph, with everything above or below it, into the
  neighbouring part. No line has to be spoken again.
- **Script and sounds** writes one part at a time. Select a line to change its words, mood tags or speaker, record
  just that line, or add a sound before, during or after it. Select a scene heading to change its room or background
  sound. **Find others** searches Freesound; **Generate** uses ElevenLabs credits. Writing the script again keeps your
  line changes, and lists any whose line is gone.
- On the **Narrator** tab, keep the separate storyteller or pick the character who tells the story; narration then
  uses that character's voice.
- **Write all parts** writes every part's script in turn and leaves finished ones alone. A checklist shows each step
  of the part being written, with its own progress bar.
- Progress of a smaller job shows beside the item you started it from, and in a bar at the bottom of the window.
- Cast edits can be undone. A character's voice is kept with the project; choosing one from the offered voices locks
  it, so nothing replaces it later.
- **Find others** and **Choose voices** use the free Common Voice library (see the one-off setup below). **Design**
  uses ElevenLabs credits. **Record**, on the pronunciation tab, uses Fish Audio.

```powershell
npm --prefix web install
```

```powershell
npm --prefix web run build
```

```powershell
uv run studio.py
```

Then open http://127.0.0.1:8765. The first two are needed once, and the build again after the screens change.

- It listens on this machine only and has no login. Do not expose it to a network.
- One job runs at a time. A job that hits the daily free-model limit waits and carries on after the reset.
- Each project lives in `data/studio/<id>/`, separate from the command line's files in `data/`. Existing books are
  not imported.
- `job.log` in the project's folder has the full output of its jobs.

## Choosing engines

Pick one **speech engine** (`--tts`) and one **voice source** (`--voices`).

| `--tts` | What it does | Needs |
|---|---|---|
| `edge-tts` | Fixed Microsoft neural voices, free, quick to try. No cloning, no per-line emotion. | nothing |
| `fish-audio` | Clones each character from a reference clip; supports emotion tags and per-line speed. **Recommended.** | `FISH_AUDIO_API_KEY` |
| `elevenlabs` | ElevenLabs voices from your account. | `ELEVENLABS_API_KEY` |

For `fish-audio`, the reference clip for each character comes from `--voices`:

| `--voices` | Where the reference comes from | Needs |
|---|---|---|
| `commonvoice` (default) | A real speaker from the Mozilla Common Voice corpus matched to the character's gender, age and accent. | A hosted copy of the corpus and a one-off index build (below) |
| `elevenlabs` | A voice **designed** from the character's profile with ElevenLabs Voice Design, including accent and age. Clear and expressive. | `ELEVENLABS_API_KEY` on a paid plan |
| `parler` | A local Parler-TTS model generates the reference. | A GPU is helpful |

```bash
uv run vox_classica.py my_story --tts fish-audio --voices elevenlabs   # designed voices
uv run vox_classica.py my_story --tts fish-audio                       # Common Voice voices
uv run vox_classica.py my_story --tts edge-tts                         # no keys beyond the LLM
```

### One-off setup for Common Voice

Download the English corpus from [Mozilla Data Collective](https://mozilladatacollective.com/), unpack it, and serve
the `en` folder over HTTP (any static web server). Set `VOICE_SOURCE` in `.env` to its URL, then build the local index:

```bash
uv run --with pandas python scripts/build_voice_library.py
```

This downloads the metadata files, loads the labelled clips into a small SQLite database (`data/voices/voices.db`) and
removes the downloads. Audio is never bulk-downloaded: only the few clips chosen for a story are fetched, converted and
cached under `data/voices/`.

## Long texts: numbered parts

A text longer than `--max-minutes` (default 20 minutes of audio, estimated at 130 words a minute; `MAX_MINUTES` and
`WORDS_PER_MIN` in `.env`) is not rendered in one go. Running it prints a plan and stops:

```bash
uv run vox_classica.py dracula_ch1               # shows the parts (same as --plan), renders nothing
uv run vox_classica.py dracula_ch1 --part 1 --tts fish-audio --voices elevenlabs
uv run vox_classica.py dracula_ch1 --part 2 --tts fish-audio --voices elevenlabs
```

Parts are numbered by position and end at a chapter end when one fits, else a section break, else a paragraph break
outside a spoken exchange; parts come out about equal in length. The cast is found, profiled and given voices **once for
the whole book**, so every part sounds like the same people; script, emotion, scenes, sounds, speech and mix are per
part, and the output is `data/output/<name>_part_NN.wav` and `.mp3`. Each part opens with "Title, Part N, by Author".
Part texts are in `data/parts/<name>/`. `--max-minutes 0` renders a long text as one piece.

## Ambience and sound effects

On by default. The pipeline reads the script, splits it into scenes, and for each scene decides on a quiet background
bed (birdsong, room tone, wind) and any one-off effects the text calls for (a doorbell, footsteps, a creaking chest).

- Sounds come from [Freesound](https://freesound.org) (CC0 by default); set `FREESOUND_API_KEY`. An LLM checks each
  search result against the wanted sound and rejects poor matches.
- When Freesound has nothing suitable, ElevenLabs can generate the sound (needs `ELEVENLABS_API_KEY`; costs credits).
  Set `SFX_GENERATE=0` to turn that off.
- Turn all of it off with `--no-sounds`.

### Project file

Instead of a story name plus flags, a YAML file can name the story and every option for it:

```yaml
story: data/raw/dracula.txt     # the text, or just a name that lives in data/raw/<name>.txt
title: Dracula
engine: fish-audio
voices: elevenlabs
narration: expressive           # off | selective | expressive | all
scene_transition: chime         # none | pause | chime
max_minutes: 20
part: 10                        # 10 | 11-15 | all; leave out to see the plan for a long text
```

```
uv run vox_classica.py projects/dracula.yaml            # flags still win: add --part 11
```

Command-line flags win over the file, the file over `.env`, `.env` over the defaults. Any other setting from
`.env.example` can go under an `env:` heading by name. A mistyped key or value is reported before anything runs.
`projects/sample.yaml` lists every option with its allowed values (copy it and keep what you need);
`projects/dracula.yaml` is a short working example.

### Scene changes

Where the scene sheet says the scene changes, the drama leaves a longer silence (`SCENE_PAUSE_MS`, default 1.4 s) and
the two ambience beds meet across it. `SCENE_TRANSITION=chime` also rings a soft two-note chime in that silence
(quiet: `SCENE_CHIME_DB`, default -24 dBFS); `none` treats a scene change like any other paragraph break. Scene changes
come from the scene sheet, so `--no-sounds` turns them off too.

### Designing every voice up front

`uv run vox_classica.py projects/dracula.yaml --design-voices --plan` lists who would get an ElevenLabs voice and the
credits needed; without `--plan` it designs them all and renders nothing (`design_voices: true` in the project file does
the same). The narrator and everyone named at least `--min-mentions` times (default 5) get a voice; voices that already
exist are kept. The reference clips are saved under `data/voices/designed/<book>/` and every later part reuses them, with
no ElevenLabs subscription needed afterwards. Works for any story, run once per story.

### Mastering, tags and room sound

- **Mastering.** The finished audio is loudness-normalised (ffmpeg `loudnorm`, two passes) so every part plays at the
  same level: `MASTER_LUFS` (default -16), `MASTER_TP` (-1.5 dBTP), `MASTER_LRA` (11). `MASTER=0` skips it.
- **MP3 tags and chapters.** Title, album, author, track (part/parts) and a comment are written; each scene becomes a
  chapter named after its place. `--author` / `--cover FILE` (or `author:` / `cover:` in the project file) set the
  author and an embedded cover. `MP3_BITRATE` (default 192k).
- **Room sound.** Dialogue gets a little reverb matching the scene's place (small room, hall, outdoors, corridor).
  Narration and diary readings stay dry. `ROOM_SOUND=0` turns it off; `ROOM_LEVEL_DB` makes it stronger or weaker.

### Journals, diaries and letters (several narrators)

When the text has headings such as "DR. SEWARD'S DIARY" or "Letter, Lucy Westenra to Mina Murray", the narration of
each stretch is read by its writer's voice. Nothing to do: the first run writes `data/narrators/<book>.json`, listing
each stretch with the narrator chosen (a cast name, or `default` for the book's narrator; newspaper clippings stay
with the default). If you hear the wrong voice, edit `narrator` in that file (a cast name or tag) and set
`"status": "approved"`; the next run re-renders only the affected lines. Books with no such headings are unaffected.

### Stereo placement

When a scene sheet exists, each speaker is placed slightly left or right of centre in their scene: the narrator at
0, the (up to five) most talkative characters spread across at most ±0.3 (`PAN_MAX`), so nobody is hard left or right.
The positions are written into the sheet as `"positions": {"CHARACTER_1": -0.3, ...}` per scene; edit them freely (an
edited scene is never overwritten) and run again. The output becomes stereo. `STEREO=0` turns it off. `--no-sounds`
skips the sheet and so also the placement.

### Reviewing and editing what was chosen

Everything is recorded in `data/scenes/<name>.json`: each scene's place, time and ambience phrases, and each effect's
line, position (`before`, `during`, `after`) and phrase, plus the file chosen. Edit a phrase, or set a `file` to
`null`, and run again; only missing sounds are searched for, and the mix is rebuilt. Downloaded sounds and their licences
are in `data/sounds/` (`credits.json`).

```bash
uv run python scripts/make_scene_sheet.py my_story      # rebuild the sheet and print it, without rendering audio
uv run python scripts/resolve_sounds.py my_story        # (re)find sounds for the sheet
uv run python scripts/preview_soundscape.py my_story --nodes 0-30   # mix a slice from cached speech, no TTS cost
```

## Command-line options

```
uv run vox_classica.py STORY [--tts {edge-tts,fish-audio,elevenlabs}]
                             [--voices {commonvoice,parler,elevenlabs}]
                             [--no-sounds] [--rescene] [--rescript] [--force]
```

| Option | Meaning |
|---|---|
| `--no-sounds` | Skip scenes, ambience and effects |
| `--rescene` | Rebuild the scene sheet, overwriting hand edits |
| `--rescript` | Write the part's script again, replacing hand edits to it |
| `--force` | Redo every phase and ignore caches (repeats LLM calls and re-matches voices) |

Every phase writes its output to `data/` and is skipped next time if its inputs are unchanged. Inputs are compared by
content (recorded in `data/state/`), not by file date. A script is written again only when the story text changes, or
with `--rescript`; changing the cast or a voice keeps it. Each spoken line is cached in `data/output/cache/clips/`,
named by its words, voice and settings, so editing or inserting a line voices only that line.

## Character ages and profiles

Profiling finds, for each character, the passages that answer questions about them (how old, what gender, where
from, how they speak, who they are related to). It searches a cached index of the story, so an age stated in the
text or implied by family relationships is used. The index needs an embedding model; by default a local
[Ollama](https://ollama.com) server (`ollama pull nomic-embed-text`). Without one, profiling falls back to
matching character names. To re-estimate ages for a story you have already processed, without redoing anything
else:

```bash
uv run python scripts/reprofile_ages.py my_story           # dry run: shows old and new ages
uv run python scripts/reprofile_ages.py my_story --write   # save them
```

Changed ages change the voice descriptions, so designed voices for those characters are redesigned (and cost
credits) on the next run.

## Pronunciation of names and foreign words

The first run lists the words an English speech engine would likely mispronounce (names, kinship terms, foods,
places) in `data/pronunciations/<name>.json`, each with a proposed respelling, an IPA reference from Wiktionary when
one exists, and a sample sentence from the story. The list is not used until you approve entries:

1. Edit `respelling` (plain letters, e.g. `"Paa-tee"`) for anything that sounds wrong.
2. `uv run python scripts/audition_pronunciation.py <name>` renders each new or changed sample sentence in the
   speaking character's voice into `data/auditions/<name>_pronunciation/`. Listen, edit, repeat.
3. Set `"status": "approved"` on the ones that sound right.

On a full render only approved respellings are substituted, in the text sent to the speech engine; the script is not
changed. An empty `respelling` keeps the original spelling. Entries you have edited are never overwritten, and the run
reports how many are still waiting for review.

## Narrator performance

The narrator follows the story's mood without tagging every sentence: only the passages that carry feeling (about a
quarter at most) get a short direction such as `[tender]` or `[tense, hushed]`, chosen from the passage, its
neighbours and the emotion of nearby dialogue; scene-setting stays plain. Directed passages also use the
emotion-based pace. `ENRICH_NARRATION` selects `selective` (default), `all` or `off`. For a story you have already
scripted:

```bash
uv run python scripts/tag_narration.py my_story --write     # tag narration only (dry run without --write; keeps a .bak)
uv run python scripts/audition_narration.py my_story        # plain vs directed, side by side, in the narrator's voice
```

## Trying things cheaply

```bash
# One real line per character through the real voices, written to data/auditions/<name>/
uv run python scripts/audition_voices.py my_story
uv run python scripts/audition_voices.py my_story --voices elevenlabs   # designed voices
```

Audition before a full render: a full render makes one speech request per line.

## Tuning

All optional, in `.env` (see [.env.example](.env.example)): speaking speed range (`SPEED_MIN`, `SPEED_MAX`),
ambience level (`AMBIENCE_DBFS`), effect level (`EFFECT_DB`), how far ambience dips under speech (`DUCK_RATIO`), and
the accent-strength guidance for designed voices.

## Costs and limits

- Each full render makes many LLM calls (analysis) and one speech request per line. Check your plans' limits first;
  free tiers may not cover a whole story.
- ElevenLabs charges credits for designing voices (a few hundred each, once per character, then cached) and for
  generated sounds. Voice design through the API needs a paid plan.
- Free LLM endpoints can be slow or flaky. Failed calls are retried with backoff.

## Licences and attribution

- Common Voice clips are CC0. Freesound sounds are CC0 by default; if you enable `FREESOUND_LICENSES=cc0,by`, credit
  the authors listed in `data/sounds/credits.json`.
- Check the terms of your speech and sound-generation providers before publishing generated audio, especially on
  free plans.
- Story texts are your responsibility: use public-domain or licensed works.

## Project layout

```
vox_classica.py            pipeline entry point
src/scrubbers/             Phase 1: text cleaning
src/extractors/            Phases 2-3.6: characters, narrator, script, emotion, scenes
src/audio/                 voices, speech drivers, pacing, sound library, mixing
src/models/schemas.py      data models
scripts/                   one-off tools (voice library, auditions, scene sheet, sounds)
data/                      working files (git-ignored): raw, cleaned, profiles, scripts, scenes, voices, sounds, output
```
