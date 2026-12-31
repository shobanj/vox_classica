# Design

How Vox Classica turns a story into an audio drama: the phases, what each produces, and why it works the way it does.
For setup and usage see [README.md](README.md).

## Overview

```
 raw .txt
    │  Phase 1     scrub boilerplate                             data/cleaned/<story>.txt
    ▼
 characters
    │  Phase 2.1   discover characters                           data/profiles/<story>.jsonl
    │  Phase 2.2   profile each voice (gender, age, accent...)
    │  Phase 2.3   work out the narrator
    ▼
 script
    │  Phase 3     tag every line with its speaker               data/scripts/<story>.jsonl
    │  Phase 3.5   direct the emotion of each line
    ▼
 soundscape
    │  Phase 3.6   split into scenes; plan ambience and effects  data/scenes/<story>.json
    │  Phase 3.7   find the sounds                               data/sounds/
    ▼
 performance
    │  Phase 4     assign voices ► synthesize each line ► level ► mix    data/output/<story>.wav, .mp3
```

Each phase reads the previous phase's file and writes its own. All intermediate data is plain JSON/JSONL, so any step
can be inspected or edited by hand. A phase is skipped when its inputs are unchanged (content hashes in `data/state/`); `--force` redoes
everything. Analysis phases call an LLM through LiteLLM (any provider); audio phases call the speech and sound services.

## Phases

### Phase 1 - Scrub (`src/scrubbers/text_scrubber.py`)
Removes what is not story: page numbers, headers and footers (regex), odd characters (normalised), and, with the LLM,
the front and back matter around the story itself (licence text, tables of contents, notes). The LLM looks for the
start and end of the story in overlapping batches of lines. Finally the first line is made `Title, by Author`: an
existing heading and byline are merged into that form, and a missing author is taken from the source's `Author:`
metadata (Project Gutenberg style); with no author known, the line is the title alone.

### Parts (`src/parts.py`)
After scrubbing, the cleaned text's length is estimated (words / `WORDS_PER_MIN`, 130 by default, measured on this tool's
output: narration-heavy text runs near 160 words a minute, dialogue-heavy near 115). A text over `--max-minutes` is
split into numbered parts of about equal length, cutting at the best boundary near each target: chapter start, then a
section break or dated diary entry, then a paragraph break that is not inside a spoken exchange. Without `--part N` the
plan is printed and nothing is rendered, which guards against starting a very long run by accident. Phases 2.1 to 2.3
(cast, profiles, narrator, voice assignment) and the pronunciation table work on the whole book and are shared;
phases 3 to 4 (script, emotion, scenes, sounds, speech, mix) work on one part, named `<book>_part_NN`.

### Phase 2.1 - Character discovery (`src/extractors/character_extractor.py`)
The text is read in overlapping windows. Each window yields *sightings* (name, aliases, role hints, notes) given the
characters already known; the sightings are merged into one entry per character and given a stable tag (`CHARACTER_1`,
`NARRATOR`, ...).

Windows are independent, so up to `DISCOVERY_WORKERS` (6) run at once; a failed window is retried once. Sightings are then
clustered before the LLM merge: two sightings are linked only through their primary names (equal, or one a whole-word
part of the other, as "Dracula" in "Count Dracula"), never through aliases, because generic aliases ("the Herr", "the
driver") are shared by different people. The merge sees how many windows each candidate appeared in, and on a long book
runs in batches (`MERGE_BATCH`) followed by one final merge. Simple extraction calls (windows, scrub boundaries,
pronunciation scan) ask OpenRouter models not to reason (`DISABLE_REASONING=0` turns that off), which is about 2-4x faster.

### Phase 2.2 - Profiling
For each character the LLM builds a `VoiceProfile` (`src/models/schemas.py`): gender, age in years (with the basis
for the estimate), age range, accent, social class, speech style, temperament, relationships, and notes on how the
voice sounds. This profile drives every later voice decision.

The evidence comes from a **story index** (`src/extractors/story_index.py`), cached in `data/index/<story>/`: the
text is split into passages and embedded (`src/embeddings.py`; local Ollama by default). For each character five
questions (age, gender, origin and accent, voice, relationships) retrieve the closest passages, and passages that
mention the character by name are added from a full-text index. Both are needed: embeddings alone are weak at exact
facts such as "seventy-nine years". The LLM then sees the evidence together with the whole cast list, so relative
ages follow from relationships (a mother-in-law is older than her son's wife). The age label is derived from the age
in years. If no embedding model is available, profiling falls back to name matching.

### Phase 2.3 - Narrator (`src/extractors/narrator_profiler.py`)
Many stories have no narrator among the characters. The pipeline always ensures one, then decides *who* it is with one
LLM call over the opening, any first-person passages and the cast:
- **First-person narrator:** the narrator is that character (or an unnamed "I"). If it is a cast member, they share
  that character's voice (`same_voice_as`).
- **Third-person narrator:** a storyteller outside the story. Accent follows the setting and community; age defaults
  to mature (forties to fifties); gender is chosen to contrast with most main characters so the narrator is easy to
  tell apart.

The analysis is stored in the narrator's profile so it runs once per story.

### Phase 3 - Script (`src/extractors/script_parser.py`)
The text is cut into paragraphs and sent to the LLM in batches (with a few preceding paragraphs as context only) to
split narration from dialogue and tag each segment with its speaker. Chapter headings are detected by pattern. The
result is a list of `ScriptNode`s (`node_index`, speaker, `narration` or `dialogue`, verbatim text, and paragraph and
chapter flags used later for pauses). Original wording is never changed.

### Phase 3.5 - Emotion direction (`src/extractors/script_enricher.py`)
Each dialogue line is given an emotion label and a directed version, `tts_text`, with inline tags (for example
`[sobbing][heartbroken]`, `[pause]`, `[emphasis]`, intensity words) chosen from the line and its neighbours. A guard
rejects any rewrite whose *words* differ from the original, falling back to the plain text. Narration is directed
selectively: the LLM sees each passage with its neighbours and the emotion of nearby dialogue and tags only passages
that carry feeling (at most `NARRATION_TAG_FRACTION`, default 30%, strongest first); everything else is read plain.
`ENRICH_NARRATION=all|off` overrides.

### Phase 3.6 - Scenes (`src/extractors/scene_director.py`)
The script is processed in windows of about 90 nodes (each told how the previous one ended). The output is a scene
sheet, `data/scenes/<story>.json`:
- **scenes:** runs of consecutive nodes in one place and time, each with a place, time, interior/exterior and one or
  two *steady ambience* phrases. Adjacent scenes in the same place are merged.
- **effects:** one-off sounds anchored to a node with a position: `before` the line, `during` it, or `after` it. The
  director is told to be sparing: single sounds only, nothing for thoughts, memories or metaphors, at most about one
  effect per eight lines.

The sheet is the contract between analysis and mixing: the mixer never calls an LLM, and you can edit the sheet freely.

### Phase 3.7 - Finding sounds (`src/audio/sound_library.py`)
Each phrase becomes a local wav file:
1. Search Freesound (CC0 by default, filtered by length: long beds for ambience, short clips for effects). If a
   full phrase finds nothing, progressively shorter queries are tried.
2. An LLM judge reads the top few results and picks the one that really is the wanted sound, or none. This stops
   keyword matches such as a bathroom for "quiet room tone".
3. If nothing suitable is found and `ELEVENLABS_API_KEY` is set, ElevenLabs generates it (25-second loopable beds,
   3-second effects; capped per run).
4. The chosen file is converted to 24 kHz mono and loudness-normalised. Results, including misses, are cached in
   `data/sounds/index.json`, and author and licence of each sound in `data/sounds/credits.json`.

### Project file and scene changes
`src/config.py` reads a YAML project file (`story`, `title`, `engine`, `voices`, `narration`, `scene_transition`,
`max_minutes`, `part`, `sounds`, plus an `env:` map for any `.env` setting) and turns it into argparse defaults and
environment variables before `.env` is loaded; precedence is flags > file > `.env` > defaults. A story given as a path
is copied to `data/raw/<name>.txt`. Unknown keys and bad values stop the run before any work. In Phase 4,
`soundscape.assemble` lengthens the pause after the last line of each scene (taken from the scene sheet's `end`) to
`SCENE_PAUSE_MS`, widens the ambience overlap to span it, and for `SCENE_TRANSITION=chime` overlays a synthesized soft
two-note chime (decaying sine partials, no asset needed). Chapter pauses stay if longer.

### Mastering, metadata and room sound (`src/audio/mastering.py`, `soundscape.py`)
After the stereo mix, `mastering.master` runs ffmpeg `loudnorm` twice (measure, then apply with `linear=true`, explicit
`-ar` so ffmpeg does not upsample) to `MASTER_LUFS`/`MASTER_TP`/`MASTER_LRA`; failure falls back to the headroom-trimmed
mix. `encode_mp3` writes ID3 tags (`tags_for`), one chapter per scene from an ffmetadata file (`chapters_for`, built from
the scene spans `assemble` returns via `spans_out`) and an optional cover as an attached picture. Room sound: each scene's
place maps to a room class (`_room_for`: small, hall, outdoor, corridor); a synthetic impulse response per class is
convolved (`scipy fftconvolve`) with dialogue only, and the tail is overlaid into the following pause so timing is
unchanged. All knobs are env/yaml settings (`master*`, `room_sound`, `room_level_db`, `mp3_bitrate`, `author`, `cover`).

### Phase 3.9 - Narrators (`src/narrators.py`)
Books made of journals, diaries and letters have more than one voice reading the narration. Detection is plain pattern
matching on headings in the cleaned book ("DR. SEWARD'S DIARY", "Letter, Lucy Westenra to Mina Murray", "Memorandum
left by ..."); sentences that merely begin with "letter" or "note" are rejected (writer must look like a name). Writers
are matched to the cast by distinctive name tokens (titles ignored, "Mrs." narrows to women); a tie, no match, or a
document kind in `NARRATOR_DEFAULT_KINDS` (default `clipping`) falls back to the default `NARRATOR`. Entries go to
`data/narrators/<book>.json` with `narrator` (cast name, tag or `default`) and `status`; approved entries are never
overwritten. Text with no recognised headings produces no file. The script is unchanged: in Phase 4 narration nodes are
retagged in memory from their position in the book (parts are located inside the book text), so the writer's own voice
reads their entries and the speech cache is keyed by tag. A diary continues until the next heading, so a document pasted
into one without a heading of its own is read by the diary's writer. Writers who never speak in dialogue still need a
voice designed. The heading line itself ("Letter, X to Y") stays with the default narrator as an announcement.

Narration read by a character other than the default narrator is *performed*: Phase 3.5 directs it with the dialogue
prompt (a mood with intensity per sentence, pauses, sounds) instead of the restrained one-tag-per-passage narrator
treatment. `scripts/tag_narration.py <book>_part_NN` does the same for a script that already exists. The voice design
prompt uses the storyteller wording only for the book's own `NARRATOR`, not for characters who also write.

### Phase 3.8 - Pronunciation (`src/pronunciation.py`)
The LLM scans the script in chunks for words an English engine would mispronounce; character names are always
included. For each new term Wiktionary is asked for an IPA reference (best effort), and the LLM proposes a plain-letter
respelling, using the IPA and a sample sentence taken from the story. Entries go to `data/pronunciations/<story>.json`
with status `proposed`. A person edits respellings, listens with `scripts/audition_pronunciation.py` (which renders only
new or changed terms), and marks entries `approved`. In Phase 4 only approved respellings are substituted, whole-word and
outside `[tags]`, into the text sent to the engine, before the line-cache key is computed, so changing a respelling
re-renders only the lines that contain it. The scan never overwrites existing entries.

### Phase 4 - Voices, speech and mix
**Voice assignment.** Only characters who actually speak (plus the narrator) get a voice. Depending on `--voices`:

- *Common Voice* (`src/audio/voice_matcher.py`). A SQLite index of labelled clips (built once from the corpus metadata)
  is searched for a speaker matching gender, accent and age. Fallbacks, in order: exact accent and age; British and the
  right age; British and middle age; any accent and middle age; anything of that gender. A speaker is never reused
  within a cast. Only the chosen clip is downloaded, loudness-normalised and cached. Because Common Voice labels are
  self-declared, a pitch check rejects a clip whose pitch contradicts its gender, and rejected speakers are remembered.
- *ElevenLabs Voice Design* (`src/audio/voice_designer.py`). A text description is built from the profile, in the form
  ElevenLabs recommends for accents: "Native Tamil speaker from Chennai, speaking English with a slight South Indian
  accent. A young woman in her twenties. Manner: ...". The region and language are inferred once per story. **Accent
  strength** (slight, moderate, thick) is set per character: elders and working-class speakers carry accents more
  heavily, young and educated speakers and the narrator more lightly. The `guidance_scale` rises with strength (15, 20, 25), so
  lighter accents are not exaggerated. Of the three candidate voices returned, the first that fits the gender is levelled
  and saved with its transcript. Designed clips are cached per story.
- *Parler* (`src/audio/parler_generator.py`). A local text-to-speech model generates a reference from a description.

**Synthesis** (`src/audio/tts_driver.py`). Each node is rendered by the chosen engine. Fish Audio clones the reference
clip and honours inline tags and a per-line speed. Narration uses plain text at a steady pace; dialogue uses the directed
text.

**Pacing** (`src/audio/pacing.py`). A line's speed follows its emotion, within a narrow band (0.94 to 1.04 by default).
Subdued emotions (grief, tenderness, whispering) are slowest, agitated ones (fury, panic, elation) the fastest, and
neutral lines sit in the middle. The band is narrow because very slow speech sounds drugged and fast speech rushed.

**Levelling** (`src/audio/stitcher.py`). Reference clips are normalised on import. After synthesis each speaker gets one
gain to a common level (about -20 dBFS RMS), so a character's own whispers and shouts keep their relative dynamics, then
lines still far from the target are trimmed by a few dB.

**Stitching and mix** (`src/audio/stitcher.py`, `src/audio/soundscape.py`). Lines are joined with pauses that depend on
structure (short within a paragraph, longer between paragraphs, longest between chapters). Then:
- *Effects* are placed by position: `before` and `after` effects get a short silence so they finish before, or follow,
  the line; `during` effects overlay it at a lower level.
- *Ambience* beds loop with crossfades under each scene and blend into the next scene's bed; a short run-in and tail are
  added around the story.
- *Ducking:* the ambience passes through ffmpeg's sidechain compressor keyed on the speech, so it dips while anyone talks
  and rises in the pauses.
- *Stereo staging* (`src/audio/staging.py`): each scene in the sheet gets `positions`, a pan per speaker limited to
  ±`PAN_MAX` (0.3) so nobody is hard left or right; the narrator is 0. The most talkative speakers in a scene (up to
  five) are spread evenly in first-appearance order and any others share the outer places. Hand edits are kept, and the
  field can later be filled from a comic's panel layout.
- A final 1 dB of headroom prevents clipping; WAV and MP3 are written.

## Data layout

```
data/
  raw/          input stories
  cleaned/      scrubbed text
  profiles/     characters and voice profiles (JSONL)
  scripts/      speaker-tagged, emotion-directed nodes (JSONL)
  scenes/       scene sheet: scenes, ambience phrases, effects, chosen files (JSON)
  sounds/       downloaded and generated ambience and effects; index.json; credits.json
  voices/       voices.db (Common Voice index), cached reference clips, designed voices
  output/       final audio, and one clip per spoken line under cache/clips/<engine>/
  auditions/    samples from the audition and preview scripts
```

## Key design decisions

- **Files between phases.** Plain, inspectable data lets you correct a character profile, a script line or a scene and
  rerun only what depends on it.
- **Reference clips, not fixed voices.** Cloning from a reference clip gives each character a distinct, matchable voice;
  the quality of the reference (clarity, expressiveness, accent) largely sets the quality of the result.
- **Never bulk-download.** The Common Voice corpus is huge; a small index and on-demand fetching of the few chosen
  clips make it practical.
- **Narration is directed sparingly.** Fully neutral narration sounds like a documentary, but tagging every sentence
  sounds mannered; tagging only the moments of feeling lets them stand out.
- **Variable pace, small range.** Pace tracks emotion, but is kept within a narrow band so nothing sounds off.
- **Scene sheet separates analysis from mixing.** The expensive, fallible LLM step is separate from the deterministic
  mix, and the sheet is human-editable.
- **An LLM judges sound matches.** Keyword search alone returns plausible but wrong sounds; a judge that can reply
  "none of these" is better than a bad match.
- **Credits are guarded.** Designed voices and generated sounds are cached, generation is capped per run, and a rerun
  never repeats a paid call that is already cached.
- **Skip on unchanged inputs.** Each step records a hash of what it was built from (`src/stamps.py`). Output made
  before those records existed is trusted by the old file-date rule once, then recorded.
- **Steps are callable.** `src/pipeline.py` holds the steps, with progress and cancellation through a `Reporter`;
  `vox_classica.py` is only the command line.
- **Lines have permanent ids.** `line_id` anchors scene boundaries and sound effects, so inserting or moving lines
  does not shift them (`src/lines.py`).

## Extending

- **A new speech engine:** subclass `BaseTTSDriver` in `src/audio/tts_driver.py` (`assign_cast_voices`/`resolve_voice`
  and `synthesize`), then add it to the engine selection in `src/pipeline.py`. If it should honour pacing, give the
  driver a `speed` attribute.
- **A new voice source:** produce a reference clip and transcript per character, set `reference_audio_path` and
  `seed_dialogue` on its `VoiceProfile` (see `VoiceDesigner.design_cast` for the pattern), and add a `--voices` choice.
- **A new sound source:** implement the lookup in `SoundLibrary` (`get`, then a download or generate step).

## Known limits

- Quality depends on the LLM for analysis and on the reference clip for voice; expect to audition voices before a full
  render.
- Emotion comes from reference style and inline tags, and the effect of tags varies by model; pacing is keyword-based
  and may miss unusual tags.
- Common Voice gender, age and accent are self-declared and occasionally wrong; the pitch check catches only gross cases.
- Designed accents are controlled by wording only (the API has no accent switch), so strength and authenticity vary.
- Free LLM endpoints and free speech plans can be rate-limited or too small for a full story.
- `src/audio/ducking_engine.py` is an early, unused module (it was meant for music ducking); the mixer in
  `soundscape.py` replaced it. `architecture.md` is the original specification and is out of date; this file supersedes it.
