"""
The steps that turn a story into audio, each callable on its own. The command line (vox_classica.py) runs them in
order; a web app can run them one at a time, watching progress and cancelling.

Every step takes the same Job. A step reads what earlier steps saved, does nothing if its inputs are unchanged
(src/stamps.py), and saves its own result. Failures raise StepError; a cancelled job raises Cancelled.
"""
import json
import os
from collections import Counter
from contextlib import contextmanager
from typing import Callable, Optional

from rich.console import Console
from rich.markup import escape

from src.paths import DATA
from src import lines, parts, stamps
from src.models.schemas import Character, DiscoveredCharacter

FISH = ("fish", "fish-audio", "fish_audio")
ELEVENLABS = ("elevenlabs", "eleven", "11labs")

# Settings that change how a mix sounds: a new value means the mix is out of date.
AUDIO_SETTINGS = (
    "TTS_ENGINE", "FISH_AUDIO_MODEL", "FISH_SPEED", "FISH_TEMPERATURE", "FISH_TOP_P", "ELEVENLABS_MODEL",
    "ENRICH_NARRATION", "SOUNDS", "STEREO", "PAN_MAX", "AMBIENCE_DBFS", "EFFECT_DB", "DUCK_RATIO",
    "SCENE_TRANSITION", "SCENE_PAUSE_MS", "SCENE_CHIME_DB", "ROOM_SOUND", "ROOM_LEVEL_DB",
    "MASTER", "MASTER_LUFS", "MASTER_TP", "MASTER_LRA", "MP3_BITRATE",
)


class StepError(Exception):
    """A step cannot go on; the message says why."""


class Cancelled(Exception):
    """The caller asked the job to stop."""


class Reporter:
    """Where a job's messages and progress go. Subclass to send them somewhere other than the terminal."""

    def __init__(self, console: Optional[Console] = None, cancelled: Optional[Callable[[], bool]] = None):
        self.console = console or Console()
        self.cancelled = cancelled or (lambda: False)

    def log(self, message) -> None:
        self.console.print(message)

    def check(self) -> None:
        if self.cancelled():
            raise Cancelled("stopped on request; everything finished so far is saved")

    @contextmanager
    def task(self, description: str, total: Optional[int] = None):
        """A progress bar. Yields (bar, task id); use update() or updater() on it."""
        from src.progress import make_progress
        self.check()
        with make_progress(self.console) as bar:
            yield bar, bar.add_task(f"[cyan]{description}", total=total)

    def updater(self, bar, task_id, prefix: str = "[cyan]"):
        """A progress callback for the extractors that also honours cancellation."""
        from src.progress import updater
        inner = updater(bar, task_id, prefix)

        def update(*args, **kwargs):
            self.check()
            return inner(*args, **kwargs)
        return update


class Job:
    """One story and its options. `args` carries the command line's options (see vox_classica.py)."""

    def __init__(self, args, model: str, report: Optional[Reporter] = None, project=None):
        self.args = args
        self.model = model
        self.report = report or Reporter()
        self.project = project
        self.book = args.story_name
        self.raw_path = f"{DATA}/raw/{self.book}.txt"
        self.cleaned_path = f"{DATA}/cleaned/{self.book}.txt"
        self.profiles_path = f"{DATA}/profiles/{self.book}.jsonl"
        self.plan: list[dict] = []
        self.part = 0                       # 0 = the whole book in one piece
        self.sheet: Optional[dict] = None
        self.narrator_entries: list = []

    # ---- names that depend on the part --------------------------------- #
    @property
    def multi(self) -> bool:
        return len(self.plan) > 1

    @property
    def unit(self) -> str:
        return parts.unit_name(self.book, self.part if self.multi else None)

    @property
    def part_text_path(self) -> str:
        return parts.part_path(self.book, self.part) if self.multi else self.cleaned_path

    @property
    def script_path(self) -> str:
        return f"{DATA}/scripts/{self.unit}.jsonl"

    @property
    def scenes_path(self) -> str:
        return f"{DATA}/scenes/{self.unit}.json"

    @property
    def wav_path(self) -> str:
        return os.path.join(f"{DATA}/output", f"{self.unit}.wav")

    @property
    def mp3_path(self) -> str:
        return os.path.join(f"{DATA}/output", f"{self.unit}.mp3")

    @property
    def engine(self) -> str:
        return (self.args.tts_engine or os.getenv("TTS_ENGINE", "edge-tts")).lower()

    # ---- shared reading and writing ------------------------------------ #
    def read(self, path: str) -> str:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    def characters(self) -> list[Character]:
        with open(self.profiles_path, "r", encoding="utf-8") as f:
            return [Character(**json.loads(line)) for line in f if line.strip()]

    def save_characters(self, characters: list) -> None:
        os.makedirs(os.path.dirname(self.profiles_path), exist_ok=True)
        with open(self.profiles_path, "w", encoding="utf-8") as f:
            for c in characters:
                f.write(c.model_dump_json() + "\n")


def read_text_file(path: str) -> str:
    """Try common encodings in order; always succeeds via latin-1 fallback."""
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            with open(path, "r", encoding=encoding) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    with open(path, "r", encoding="latin-1") as f:
        return f.read()


# ====================================================================== #
#  1. Clean the text                                                     #
# ====================================================================== #
def clean(job: Job) -> None:
    args = job.args
    if not os.path.exists(job.raw_path):
        raise StepError(f"Could not find raw file at {job.raw_path}")
    wanted = stamps.digest(stamps.file_digest(job.raw_path), args.title or "")
    with job.report.task(f"Phase 1: Scrubbing {job.book}...", total=100) as (bar, task):
        if not args.force and stamps.is_current(job.book, "clean", wanted, job.cleaned_path, (job.raw_path,)):
            bar.update(task, advance=100, description="[green]Phase 1: Skipped (cleaned file is up to date)")
            return
        raw_text = read_text_file(job.raw_path)
        bar.update(task, advance=20, description="[cyan]Initializing Scrubber...")
        from src.scrubbers.text_scrubber import TextScrubber
        scrubber = TextScrubber(model_name=job.model)
        story_title = args.title or job.book.replace('_', ' ').title()
        bar.update(task, advance=10, description="[cyan]Detecting boundaries and cleaning...")

        def on_message(message):
            job.report.check()
            bar.update(task, description=message)

        cleaned_text = scrubber.phase_1_clean(raw_text, story_title=story_title, progress_callback=on_message)
        bar.update(task, advance=60, description="[cyan]Saving cleaned text...")
        os.makedirs(os.path.dirname(job.cleaned_path), exist_ok=True)
        with open(job.cleaned_path, 'w', encoding='utf-8') as f:
            f.write(cleaned_text)
        stamps.put(job.book, "clean", wanted)
        bar.update(task, advance=10, description="[green]Phase 1 Complete!")


# ====================================================================== #
#  Split a long text into parts                                          #
# ====================================================================== #
def _moved_plan(job: Job, text: str) -> list[dict]:
    """A plan whose part breaks were moved by hand is kept, as long as it still covers the text."""
    path = f"{DATA}/parts/{job.book}/plan.json"
    if not os.path.exists(path):
        return []
    plan = json.loads(job.read(path))
    if any(p.get("moved") for p in plan) and plan[-1]["end"] == len(text.split("\n")):
        return plan
    return []


def split(job: Job) -> list[dict]:
    """Plan the parts and, if there is more than one, write their texts. Sets job.plan."""
    text = job.read(job.cleaned_path)
    job.plan = _moved_plan(job, text) or parts.plan_parts(text, job.args.max_minutes)
    if job.multi:
        parts.write_parts(job.book, text, job.plan)
        job.report.log(f"\n[bold]{job.book} is long: about {sum(p['minutes'] for p in job.plan):.0f} minutes, "
                       f"{len(job.plan)} parts of up to {job.args.max_minutes:g} minutes[/bold]")
        job.report.log(parts.summary(job.plan))
    return job.plan


# ====================================================================== #
#  2. Cast: find the characters, profile them, work out the narrator     #
# ====================================================================== #
def discover(job: Job) -> None:
    wanted = stamps.digest(job.read(job.cleaned_path))
    with job.report.task("Phase 2.1: Discovering characters...") as (bar, task):
        if not job.args.force and stamps.is_current(job.book, "cast", wanted, job.profiles_path, (job.cleaned_path,)):
            bar.update(task, description="[green]Phase 2.1: Skipped (profiles up to date)")
        else:
            from src.extractors.character_extractor import CharacterExtractor
            characters = CharacterExtractor(model_name=job.model).discover_characters(
                job.read(job.cleaned_path), progress_callback=job.report.updater(bar, task))
            job.save_characters(characters)          # one DiscoveredCharacter per line
            stamps.put(job.book, "cast", wanted)
            bar.update(task, description=f"[green]Phase 2.1 Complete! Found {len(characters)} character(s).")
    job.report.log(f"\n[bold green]Phase 2.1 complete — profiles: {job.profiles_path}[/bold green]")


def profile(job: Job) -> None:
    with open(job.profiles_path, "r", encoding="utf-8") as f:
        first_line = f.readline()
    profiled = bool(first_line) and "base_voice_profile" in json.loads(first_line)
    with job.report.task("Phase 2.2: Profiling characters...") as (bar, task):
        if not job.args.force and profiled:
            bar.update(task, description="[green]Phase 2.2: Skipped (voice profiles up to date)")
            return
        with open(job.profiles_path, "r", encoding="utf-8") as f:
            discovered = [DiscoveredCharacter(**json.loads(line)) for line in f if line.strip()]
        cleaned_text = job.read(job.cleaned_path)
        from src.extractors.character_extractor import CharacterExtractor
        extractor = CharacterExtractor(model_name=job.model)

        # Question-driven retrieval over a cached index of the story; falls back to name matching if no
        # embedding model is available (e.g. Ollama not running)
        story_index = None
        try:
            from src.extractors.story_index import StoryIndex
            story_index = StoryIndex.load_or_build(
                cleaned_text, job.book, log=lambda m: bar.update(task, description=f"[cyan]Phase 2.2: {m}"))
        except Exception as e:
            job.report.log(f"[yellow]Story index unavailable ({e}); profiling from name matches only.[/yellow]")

        full = extractor.profile_characters(cleaned_text, discovered,
                                            progress_callback=job.report.updater(bar, task), index=story_index)
        job.save_characters(full)
        bar.update(task, description=f"[green]Phase 2.2 Complete! Profiled {len(full)} character(s).")


def prepare_voices(job: Job) -> None:
    """Fish only: make sure there is a narrator, and seed Parler voices if that is the voice source."""
    args = job.args
    if job.engine not in FISH or not os.path.exists(job.profiles_path):
        return
    cast = job.characters()

    # Stories whose profiling found no narrator still have NARRATOR narration: infer one from the cast
    from src.audio.voice_matcher import ensure_narrator
    narrator_added = ensure_narrator(cast)
    if narrator_added:
        nv = cast[0].base_voice_profile
        job.report.log(f"[yellow]No narrator in profiles - inferred: {nv.gender}, {nv.accent}[/yellow]")

    # Work out the narrator's voice from the story itself (person, setting, tone), once per story
    from src.extractors.narrator_profiler import analyze_narrator, apply_narrator_profile, narrator_analyzed
    narrator_updated = False
    if args.force or not narrator_analyzed(cast):
        narr = analyze_narrator(job.read(job.cleaned_path), cast, job.model)
        if narr:
            nc = apply_narrator_profile(cast, narr)
            nc.base_voice_profile.reference_audio_path = ""     # force a fresh voice match when rendering
            narrator_updated = True
            shared = f", same voice as {narr['matches_tag']}" if narr.get("matches_tag") else ""
            job.report.log(f"[yellow]Narrator: {narr['person']}-person, {narr['gender']}, {narr['age_range']}, "
                           f"{narr['accent']}{shared}[/yellow]\n  [dim]{narr.get('rationale', '')}[/dim]")

    if getattr(args, "no_seed", False):                     # the web interface chooses voices in a later step
        if narrator_added or narrator_updated:
            job.save_characters(cast)
        return

    use_commonvoice = args.voices == "elevenlabs" or (
        args.voices == "commonvoice" and os.path.exists("data/voices/voices.db"))
    if use_commonvoice:
        # Common Voice matching happens when rendering, once the script shows who actually speaks
        needs_seeding = narrator_added or narrator_updated
    else:
        needs_seeding = args.force or narrator_added or narrator_updated or any(
            not c.base_voice_profile.reference_audio_path or
            not os.path.exists(c.base_voice_profile.reference_audio_path)
            for c in cast)

    with job.report.task("Phase 2.3: Matching character voices...", total=len(cast)) as (bar, task):
        if not needs_seeding:
            bar.update(task, completed=len(cast), description="[green]Phase 2.3: Skipped (voice seeds up to date)")
            return
        if not use_commonvoice:
            from src.audio.parler_generator import ParlerVoiceGenerator

            def on_seed(message, current, total):
                job.report.check()
                bar.update(task, completed=current, total=total, description=f"[cyan]Phase 2.3: {message}")

            cast = ParlerVoiceGenerator().generate_cast_seeds(cast, story_name=job.book, progress_callback=on_seed,
                                                              force=args.force)
        job.save_characters(cast)
        bar.update(task, completed=len(cast), description="[green]Phase 2.3 Complete! Character voice seeds ready.")


def show_cast(job: Job) -> None:
    from rich.table import Table
    table = Table(title=f"Characters — {job.book}", show_lines=True)
    table.add_column("Tag", style="bold cyan", no_wrap=True)
    table.add_column("Name", style="bold")
    table.add_column("Role", style="italic")
    table.add_column("Gender")
    table.add_column("Age Range")
    table.add_column("Accent")
    table.add_column("Voice Seed Audio", style="green")
    if os.path.exists(job.profiles_path):
        with open(job.profiles_path, "r", encoding="utf-8") as f:
            for line in f:
                c = json.loads(line)
                vp = c.get("base_voice_profile", {})
                seed = vp.get("reference_audio_path", "")
                seed_label = (os.path.basename(os.path.dirname(seed)) or os.path.basename(seed)) if seed else "None"
                table.add_row(
                    c.get("tag", ""), c.get("canonical_name", ""), c.get("role", ""), vp.get("gender", ""),
                    (f"{vp['age_estimate']} ({vp.get('age_range', '').split(' ')[0]})" if vp.get("age_estimate")
                     else vp.get("age_range", "")),
                    vp.get("accent", ""), seed_label)
    job.report.log(table)


def design_voices(job: Job) -> None:
    """Design voices for the whole cast up front; with args.plan, only list who and what it costs."""
    if not (job.engine in FISH and job.args.voices == "elevenlabs"):
        raise StepError("--design-voices needs --tts fish-audio and --voices elevenlabs "
                        "(engine: fish-audio, voices: elevenlabs in the project file)")
    from src import design_all
    design_all.run(job.book, job.profiles_path, job.read(job.cleaned_path), job.model, job.report.console,
                   min_mentions=job.args.min_mentions, preview=job.args.plan)


# ====================================================================== #
#  3. Script: split into lines and direct each one                       #
# ====================================================================== #
def _cast_identity(characters: list) -> str:
    """What a script depends on in the cast: who there is and what they are called, not how they sound."""
    return stamps.digest(sorted((c.tag, c.canonical_name, sorted(c.aliases)) for c in characters))


def script(job: Job) -> None:
    path = job.script_path
    wanted = stamps.digest(job.read(job.part_text_path))
    cast = _cast_identity(job.characters())
    rebuild = job.args.force or getattr(job.args, "rescript", False)

    # A script is usable only if it has the structural metadata and directed text
    ready = False
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            try:
                first = json.loads(f.readline())
                ready = "paragraph_index" in first and "tts_text" in first
            except ValueError:
                pass

    with job.report.task("Phase 3: Parsing script...") as (bar, task):
        recorded = stamps.get(job.unit, "script")
        if not rebuild and ready and recorded in ("", wanted):
            if not recorded:                     # written before records existed: trust it and record it
                stamps.put(job.unit, "script", wanted)
                stamps.put(job.unit, "script_cast", cast)
            bar.update(task, description="[green]Phase 3 & 3.5: Skipped (script up to date)")
            changed_cast = stamps.get(job.unit, "script_cast") != cast
        else:
            changed_cast = False
            old = lines.read_script(path) if ready else []
            text = job.read(job.part_text_path)
            characters = job.characters()

            from src.extractors.script_parser import ScriptParser
            nodes = ScriptParser(model_name=job.model).parse(
                text, characters, progress_callback=job.report.updater(bar, task))

            # A second reading for who speaks, before anything is built on the tags
            from src.extractors import tag_checker
            corrected = tag_checker.check(nodes, characters, job.model,
                                          progress_callback=job.report.updater(bar, task, "[cyan]Phase 3: "))
            if corrected:
                job.report.log(f"  [dim]The second reading changed the speaker of {len(corrected)} line(s):[/dim]")
                for node, before in corrected:
                    job.report.log(f"    [dim]{before} -> {node.speaker_name}: {escape(node.text[:60])}[/dim]")

            from src.extractors.script_enricher import ScriptEnricher
            enricher = ScriptEnricher(model_name=job.model)

            # Narration read by a character (their letters and diary) is performed like dialogue, not told
            performed = set()
            try:
                from src import narrators
                whole_book = job.read(job.cleaned_path)
                entries, _ = narrators.refresh(job.book, whole_book, characters)
                performed = narrators.performed_indices(nodes, entries, whole_book, text, characters)
                if performed:
                    job.report.log(f"  [dim]{len(performed)} passages are written by a character; "
                                   f"they will be directed like dialogue[/dim]")
            except Exception as e:
                job.report.log(f"[yellow]Narrator lookup skipped for direction ({type(e).__name__}: {e})[/yellow]")

            nodes = enricher.enrich_script(
                nodes, progress_callback=job.report.updater(bar, task, "[cyan]Phase 3.5: "), performed=performed)

            kept = lines.carry_ids(old, nodes)          # unchanged lines keep their id, and so their sounds
            lines.save_script(path, nodes)
            stamps.put(job.unit, "script", wanted)
            stamps.put(job.unit, "script_cast", cast)
            bar.update(task, description=f"[green]Phase 3 & 3.5 Complete! {len(nodes)} script nodes written & enriched.")
            if old:
                job.report.log(f"  [dim]{kept} of {len(nodes)} lines unchanged from the previous script[/dim]")

    if changed_cast:
        job.report.log("[yellow]Character names have changed since this script was written. The script is kept; "
                       "run with --rescript to write it again (hand edits to it are lost).[/yellow]")
    _summarise_script(job)


def _summarise_script(job: Job) -> None:
    speakers: Counter = Counter()
    types: Counter = Counter()
    enriched = 0
    for node in lines.load_script(job.script_path):
        speakers[node.speaker_name] += 1
        types[node.node_type] += 1
        enriched += bool(node.voice_tags)
    log = job.report.log
    log(f"\n[bold green]Script saved to: {job.script_path}[/bold green]")
    log(f"  Nodes: [cyan]{sum(types.values())}[/cyan] total  "
        f"[yellow]{types.get('narration', 0)}[/yellow] narration  "
        f"[magenta]{types.get('dialogue', 0)}[/magenta] dialogue  "
        f"([bold green]{enriched}[/bold green] enriched with acoustic tags)")
    for speaker, count in speakers.most_common():
        log(f"  {speaker}: [dim]{count} node(s)[/dim]")


# ====================================================================== #
#  3.6 / 3.7  Scene sheet and sounds                                     #
# ====================================================================== #
def scenes(job: Job) -> None:
    if job.args.no_sounds or not os.path.exists(job.script_path):
        return
    nodes = lines.load_script(job.script_path)
    path = job.scenes_path
    if os.path.exists(path) and not job.args.rescene:
        try:
            with open(path, "r", encoding="utf-8") as f:
                if lines.sheet_matches(json.load(f), nodes):
                    job.report.log(f"[green]Phase 3.6: Scene sheet up to date ({path})[/green]")
                    return
        except (OSError, ValueError):
            pass
    from src.extractors.scene_director import build_scene_sheet
    with job.report.task("Phase 3.6: Building scene sheet...") as (bar, task):
        sheet = build_scene_sheet(nodes, job.model,
                                  progress_callback=job.report.updater(bar, task, "[cyan]Phase 3.6: "))
    sheet = {"node_count": len(nodes), **sheet}
    lines.align_sheet(sheet, nodes)
    lines.save_sheet(path, sheet)
    job.report.log(f"[bold green]Phase 3.6: {len(sheet['scenes'])} scenes, "
                   f"{len(sheet['effects'])} sound effects -> {path}[/bold green]")


def sounds(job: Job) -> None:
    """Stereo positions, and the sounds named in the scene sheet. Sets job.sheet."""
    job.sheet = None
    path = job.scenes_path
    if job.args.no_sounds or not os.path.exists(path) or not os.path.exists(job.script_path):
        return
    nodes = lines.load_script(job.script_path)
    sheet = lines.load_sheet(path, nodes)
    from src.audio.staging import assign_positions
    if assign_positions(sheet, nodes):          # stereo placement per scene; hand-editable in the sheet
        lines.save_sheet(path, sheet)
        job.report.log("[green]Phase 3.6: stereo positions added to the scene sheet[/green]")
    pending = (any(s.get("ambience") and (s.get("ambience_files") is None or not all(s["ambience_files"]))
                   for s in sheet["scenes"]) or
               any(not e.get("file") for e in sheet["effects"]))
    if pending and os.getenv("FREESOUND_API_KEY"):
        job.report.check()
        from src.audio.sound_library import SoundLibrary, llm_judge, resolve_sheet
        job.report.log("[cyan]Phase 3.7: Finding sounds (cached after the first time)...[/cyan]")
        with job.report.task("Finding sounds...") as (bar, task):
            resolve_sheet(sheet, SoundLibrary(judge=llm_judge(job.model)),
                          log=lambda m: job.report.log(f"[dim]{m}[/dim]"),
                          progress=job.report.updater(bar, task))
        lines.save_sheet(path, sheet)
    elif pending:
        job.report.log("[yellow]Phase 3.7: FREESOUND_API_KEY not set; sounds not fetched.[/yellow]")
    job.sheet = sheet


# ====================================================================== #
#  3.8 / 3.9  Pronunciations and narrators                               #
# ====================================================================== #
def pronunciations(job: Job) -> None:
    """Propose respellings; only approved ones are applied when rendering."""
    if not os.path.exists(job.script_path):
        return
    from src import pronunciation
    book, unit = job.book, job.unit
    table = pronunciation.load(book)
    scanned_path = f"{DATA}/pronunciations/{book}.scanned.json"      # parts already searched for new terms
    scanned = json.loads(job.read(scanned_path)) if os.path.exists(scanned_path) else []
    if not table or (job.multi and unit not in scanned):
        nodes = lines.load_script(job.script_path)
        characters = job.characters()
        try:
            with job.report.task("Phase 3.8: Finding words that need a pronunciation...") as (bar, task):
                table = pronunciation.propose(book, nodes, characters, job.model, pronunciation.region_hint(book),
                                              progress=job.report.updater(bar, task, "[cyan]Phase 3.8: "))
            if job.multi:
                os.makedirs(f"{DATA}/pronunciations", exist_ok=True)
                with open(scanned_path, "w", encoding="utf-8") as f:
                    json.dump(sorted(set(scanned) | {unit}), f)
            job.report.log(f"[bold green]Phase 3.8: {len(table)} terms -> {pronunciation.path_for(book)}"
                           f" (review, then run scripts/audition_pronunciation.py)[/bold green]")
        except Cancelled:
            raise
        except Exception as e:
            job.report.log(f"[yellow]Phase 3.8: pronunciation scan skipped ({e})[/yellow]")
    if table:
        job.report.log(f"[green]Phase 3.8: pronunciations: {pronunciation.status_line(table)}[/green]")


def narrators_step(job: Job) -> None:
    """Journals, diaries and letters are read by their writers. Sets job.narrator_entries."""
    job.narrator_entries = []
    if not (os.path.exists(job.script_path) and os.path.exists(job.profiles_path)):
        return
    from src import narrators
    entries, notes = narrators.refresh(job.book, job.read(job.cleaned_path), job.characters())
    job.narrator_entries = entries
    if entries:
        job.report.log(f"[green]Phase 3.9: narrators: {narrators.status_line(entries)}[/green]")
        if notes:
            job.report.log(f"  [dim]read by the default narrator: {len(notes)} stretches, e.g. {notes[0]}[/dim]")
        job.report.log(f"  [dim]to change a narrator, edit {narrators.path_for(job.book)} and mark it approved[/dim]")


# ====================================================================== #
#  4. Render: voices, speech, mix                                        #
# ====================================================================== #
def _speaking_cast(job: Job, nodes: list, everyone: list) -> list:
    """Characters who actually speak in these lines, the narrator, and anyone whose voice they share."""
    tags = {n.speaker_tag for n in nodes}
    cast = [c for c in everyone if c.tag in tags or c.tag == "NARRATOR"]
    shared = {c.base_voice_profile.same_voice_as for c in cast}
    return cast + [c for c in everyone if c.tag in shared and c not in cast]


def _narrated(job: Job, nodes: list, characters: list) -> dict:
    """Give diary and letter narration its writer's voice (in memory only). Returns {tag: passages}."""
    if not job.narrator_entries:
        return {}
    from src import narrators
    return narrators.retag(nodes, job.narrator_entries, job.read(job.cleaned_path),
                           job.read(job.part_text_path), characters)


def _metadata(job: Job) -> dict:
    """MP3 tags: one album per book, one track per part."""
    args = job.args
    first_line = next((l for l in job.read(job.cleaned_path).splitlines() if l.strip()), "")
    found_title, found_author = parts.title_and_author(first_line)
    title = args.title or found_title or job.book.replace("_", " ").title()
    return {
        "title": f"{title}, Part {job.part}" if job.multi else title,
        "album": title, "author": args.author or found_author,
        "part": job.part if job.multi else 0, "parts": len(job.plan) if job.multi else 0,
        "cover": args.cover or "",
        "comment": "Full-cast audio drama made with Vox Classica; voices are AI-generated.",
    }


def render_inputs(job: Job) -> str:
    """A hash of everything the part's audio is made from. Call sounds() and narrators_step() first."""
    from src import pronunciation
    nodes = lines.load_script(job.script_path)
    everyone = job.characters()
    _narrated(job, nodes, everyone)
    cast = _speaking_cast(job, nodes, everyone)
    voices = sorted((c.tag, c.base_voice_profile.gender, c.base_voice_profile.accent,
                     c.base_voice_profile.age_estimate, c.base_voice_profile.same_voice_as,
                     stamps.file_digest(c.base_voice_profile.reference_audio_path)) for c in cast)
    sound_files = []
    if job.sheet:
        sound_files = [f for s in job.sheet.get("scenes", []) for f in (s.get("ambience_files") or [])]
        sound_files += [e.get("file") for e in job.sheet.get("effects", [])]
    metadata = _metadata(job)
    return stamps.digest(
        [n.model_dump(exclude={"node_index", "line_id"}) for n in nodes],
        job.sheet, [bool(f) and os.path.exists(f) for f in sound_files],
        pronunciation.active(pronunciation.load(job.book)),
        voices, job.engine,
        # in the studio this only says where a missing voice comes from; the voices themselves are listed above
        "commonvoice" if getattr(job.args, "keep_voices", False) else job.args.voices,
        {k: os.environ[k] for k in AUDIO_SETTINGS if k in os.environ},
        metadata, stamps.file_digest(metadata["cover"]))


def _render_is_current(job: Job) -> bool:
    if not os.path.exists(job.script_path):
        return False
    book = job.book
    older = (job.script_path, f"{DATA}/pronunciations/{book}.json", f"{DATA}/narrators/{book}.json",
             job.scenes_path if job.sheet else "", job.project.path if job.project else "")
    return stamps.is_current(job.unit, "render", render_inputs(job), job.wav_path, older)


def _without_voice(cast: list, everyone: list) -> list:
    """The speakers with no voice. One who shares another's voice takes it, or has that character designed too."""
    def voiced(c):
        return os.path.exists(c.base_voice_profile.reference_audio_path or "")

    by_tag = {c.tag: c for c in everyone}
    wanted = []
    for c in cast:
        if voiced(c):
            continue
        source = by_tag.get(c.base_voice_profile.same_voice_as)
        if source is not None and source is not c and voiced(source):
            c.base_voice_profile.reference_audio_path = source.base_voice_profile.reference_audio_path
            c.base_voice_profile.seed_dialogue = source.base_voice_profile.seed_dialogue
            continue
        for x in (c, source):
            if x is not None and x not in wanted:
                wanted.append(x)
    return wanted


def _assign_voices(job: Job, nodes: list, everyone: list, cast: list) -> None:
    """Fill in missing profile facts, then design or match a voice for each speaker. Saves the cast."""
    args, log = job.args, job.report.log

    # Gender, age or accent the text never states: infer them for the people speaking in this part
    from src.extractors import profile_filler
    if profile_filler.needs_filling(cast):
        opening = job.read(job.part_text_path)[:1800]
        with job.report.task("Inferring unstated gender, age and accent...") as (bar, task):
            filled = profile_filler.fill(cast, nodes, job.model, opening, title=job.book.replace("_", " "),
                                         log=lambda m: log(f"  [cyan]profile[/cyan] {m}"),
                                         progress=job.report.updater(bar, task, "[cyan]Inferring unstated details: "))
        if filled:
            job.save_characters(everyone)

    if job.engine in FISH and args.voices == "elevenlabs":
        from src.audio.voice_designer import VoiceDesigner, design_needed
        keep = getattr(args, "keep_voices", False)      # studio: only speakers who have no voice at all
        wanted = _without_voice(cast, everyone) if keep else cast
        if wanted if keep else any(design_needed(c) for c in cast):
            try:
                with job.report.task("Designing character voices with ElevenLabs...") as (bar, task):
                    VoiceDesigner(job.book, reuse_existing=job.multi or keep).design_cast(
                        wanted, log=lambda m: log(f"  [cyan]voice[/cyan] {m}"),
                        story_text=job.read(job.cleaned_path), model_name=job.model,
                        progress=job.report.updater(bar, task, "[cyan]Designing voices: "))
                job.save_characters(everyone)
            except Cancelled:
                raise
            except Exception as e:
                raise StepError(f"Voice design failed: {e}") from e

    if job.engine in FISH and args.voices == "commonvoice" and os.path.exists("data/voices/voices.db"):
        from src.audio.voice_matcher import VoiceMatcher, clip_level_dbfs, MIN_LEVEL_DBFS

        def needs_voice(c):
            p = (c.base_voice_profile.reference_audio_path or "").replace("\\", "/")
            if c.base_voice_profile.voice_locked and os.path.exists(p):
                return False
            return not p.startswith(("data/voices/", f"{DATA}/voices/")) or not os.path.exists(p) or clip_level_dbfs(p) < MIN_LEVEL_DBFS

        keep = getattr(args, "keep_voices", False)
        wanted = _without_voice(cast, everyone) if keep else cast
        if wanted if keep else (args.force or any(needs_voice(c) for c in cast)):
            try:
                matcher = VoiceMatcher()
                if keep:                                    # not someone who is already in this cast
                    taken = {os.path.basename(os.path.dirname(c.base_voice_profile.reference_audio_path or ""))
                             .rsplit("_", 1)[-1] for c in everyone}
                    matcher.speakers = [s for s in matcher.speakers if s["id"] not in taken]
                matcher.match_cast(wanted, log=lambda m: log(f"  [cyan]voice[/cyan] {m}"))
                job.save_characters(everyone)
            except FileNotFoundError as e:
                log(f"[yellow]Common Voice library unavailable ({e}).[/yellow]")


def _driver(job: Job, nodes: list):
    from src.audio.tts_driver import EdgeTTSDriver, FishAudioTTSDriver, ElevenLabsTTSDriver
    log = job.report.log
    if job.engine in ELEVENLABS:
        driver = ElevenLabsTTSDriver()
        need = sum(len(n.text) for n in nodes)
        left = driver.credits_remaining()
        log(f"  Engine: [bold green]ElevenLabs[/bold green] ({driver.model})")
        if left is not None:
            colour = "yellow" if need > left else "dim"
            log(f"  [{colour}]About {need:,} characters to synthesize, {left:,} credits left "
                f"(cached lines are not charged again)[/{colour}]")
    elif job.engine in FISH:
        driver = FishAudioTTSDriver()
        log("  Engine: [bold magenta]Fish Audio[/bold magenta]")
    else:
        driver = EdgeTTSDriver()
        log("  Engine: [bold cyan]Edge-TTS[/bold cyan]")
    return driver


def render(job: Job) -> None:
    log = job.report.log
    with job.report.task("Phase 4: Rendering audio drama...", total=100) as (bar, task):
        if not job.args.force and _render_is_current(job):
            bar.update(task, completed=100, description="[green]Phase 4: Skipped (audio deliverables up to date)")
        else:
            from src.audio.stitcher import AudioStitcher
            nodes = lines.load_script(job.script_path)
            everyone = job.characters()

            moved = _narrated(job, nodes, everyone)
            if moved:
                who = {c.tag: c.canonical_name for c in everyone}
                log("  Narration read by: " + ", ".join(
                    f"{who.get(t, t)} ({n} passages)" for t, n in sorted(moved.items(), key=lambda kv: -kv[1])))

            # Only characters who speak get a voice (a long book has several first-person writers; only the
            # narrator actually used in this script needs one)
            cast = _speaking_cast(job, nodes, everyone)
            silent = [c.canonical_name for c in everyone if c not in cast]
            if silent:
                log(f"  [dim]No lines in the script, no voice assigned: {', '.join(silent)}[/dim]")
            _assign_voices(job, nodes, everyone, cast)
            driver = _driver(job, nodes)

            if hasattr(driver, "assign_cast_voices"):
                voice_map = driver.assign_cast_voices(cast)
                log("\n[bold cyan]Cast Voice Assignments:[/bold cyan]")
                for c in cast:
                    vs = voice_map.get(c.tag)
                    if vs:
                        label = f" - {vs.description}" if vs.description else ""
                        log(f"  [bold green]{c.canonical_name}[/bold green] ({c.base_voice_profile.gender}): "
                            f"[yellow]{vs.voice_name}[/yellow]{label}")
                log("")

            def on_line(message, current, total):
                bar.update(task, completed=int(current / max(1, total) * 100), description=f"[cyan]{message}")

            AudioStitcher(tts_driver=driver).render_and_stitch(
                story_name=job.unit, pronunciation_story=job.book, script_nodes=nodes, characters=cast,
                output_dir=f"{DATA}/output", progress_callback=on_line, force=job.args.force, sheet=job.sheet,
                metadata=_metadata(job), check_cancel=job.report.check)
            stamps.put(job.unit, "render", render_inputs(job))      # as built, with the voices just assigned
            bar.update(task, completed=100, description="[green]Phase 4 Complete! Audio rendered successfully.")

    if os.path.exists(job.wav_path):
        log("\n[bold green]Final Audio Deliverables:[/bold green]")
        log(f"  WAV: [cyan]{job.wav_path}[/cyan] ({os.path.getsize(job.wav_path) // 1024} KB)")
        if os.path.exists(job.mp3_path):
            log(f"  MP3: [cyan]{job.mp3_path}[/cyan] ({os.path.getsize(job.mp3_path) // 1024} KB)")


# ====================================================================== #
#  Groups                                                                #
# ====================================================================== #
BOOK_STEPS = (discover, profile, prepare_voices, show_cast)          # once per book, after clean() and split()
PART_STEPS = (script, scenes, sounds, pronunciations, narrators_step, render)


def run(job: Job, steps) -> None:
    for step in steps:
        job.report.check()
        step(job)
