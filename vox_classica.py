import sys
import os
import json
import time
import argparse
from dotenv import load_dotenv
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn, TimeRemainingColumn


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


def main():
    # A project file (.yaml) can stand in for the story name and carry every option; see src/config.py.
    # Its settings go into the environment before .env is read, so they win over .env; flags win over both.
    import sys
    project = None
    yaml_path = next((a for a in sys.argv[1:] if a.lower().endswith((".yaml", ".yml"))), None)
    if yaml_path:
        from src import config as _config
        try:
            project = _config.load(yaml_path)
            _config.stage_story(project)
        except _config.ConfigError as e:
            print(f"Project file error: {e}")
            return
        os.environ.update(project.env)
    load_dotenv()

    parser = argparse.ArgumentParser(description="Automated Multi-Speaker Audio Drama Engine")
    parser.add_argument("story_name", type=str, help="Name of the story to process (e.g., 'the_gift_of_the_magi'), "
                                                      "or a project .yaml file that names the story and its options")
    parser.add_argument("--title", default=None, help="title used when cleaning the text and in the MP3 tags (default: made from the name)")
    parser.add_argument("--author", default=None, help="author for the MP3 tags (default: from the text's first line)")
    parser.add_argument("--cover", default=None, help="cover image (jpg/png) embedded in the MP3")
    parser.add_argument("--tts", dest="tts_engine", default=None, help="TTS engine: 'edge-tts', 'fish-audio' or 'elevenlabs'")
    parser.add_argument("--voices", choices=["commonvoice", "parler", "elevenlabs"], default="commonvoice",
                        help="Reference voice source for Fish cloning (commonvoice falls back to parler if library missing)")
    parser.add_argument("--no-sounds", action="store_true", help="Skip the scene sheet, ambience and sound effects")
    parser.add_argument("--rescene", action="store_true", help="Rebuild the scene sheet (data/scenes/<story>.json), overwriting hand edits")
    parser.add_argument("--force", action="store_true", help="Force re-generation of all phases and ignore cache")
    parser.add_argument("--max-minutes", type=float, default=float(os.getenv("MAX_MINUTES", "20")),
                        help="longest part, in minutes of audio; a longer text must be rendered part by part (0 = no limit)")
    parser.add_argument("--part", default="0", help="part to render: a number, a range like 11-15, or 'all' (see --plan)")
    parser.add_argument("--design-voices", action="store_true",
                        help="design ElevenLabs voices for the whole cast now (no rendering); with --plan, only list who and the cost")
    parser.add_argument("--min-mentions", type=int, default=5,
                        help="with --design-voices: skip characters named fewer times than this (the narrator always gets one)")
    parser.add_argument("--plan", action="store_true", help="show how a long text splits into parts, then stop")
    if project:
        parser.set_defaults(**project.args)
    args = parser.parse_args()
    if project:
        args.story_name = project.story_name

    model = os.getenv("MODEL", "default-model")
    
    console = Console()
    console.print(f"[bold green]Starting Vox Classica[/bold green]")
    console.print(f"Story: [bold cyan]{args.story_name}[/bold cyan]")
    console.print(f"Model: [bold yellow]{model}[/bold yellow]\n")

    # ------------------------------------------------------------------ #
    #  Phase 1 — Text Scrubbing                                           #
    # ------------------------------------------------------------------ #
    with Progress(
        SpinnerColumn(spinner_name="line"),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeRemainingColumn(),
    ) as progress:
        task = progress.add_task(f"[cyan]Phase 1: Scrubbing {args.story_name}...", total=100)
        
        raw_file_path = f"data/raw/{args.story_name}.txt"
        cleaned_file_path = f"data/cleaned/{args.story_name}.txt"
        
        if not os.path.exists(raw_file_path):
            console.print(f"[red]Error: Could not find raw file at {raw_file_path}[/red]")
            return

        # Skip Phase 1 if the cleaned file is already newer than the raw file
        if (not args.force and os.path.exists(cleaned_file_path) and
                os.path.getmtime(cleaned_file_path) > os.path.getmtime(raw_file_path)):
            progress.update(task, advance=100, description="[green]Phase 1: Skipped (cleaned file is up to date)")
        else:
            raw_text = read_text_file(raw_file_path)
                
            progress.update(task, advance=20, description=f"[cyan]Initializing Scrubber...")
            from src.scrubbers.text_scrubber import TextScrubber
            scrubber = TextScrubber(model_name=model)
            
            story_title = args.title or args.story_name.replace('_', ' ').title()
            progress.update(task, advance=10, description=f"[cyan]Detecting boundaries and cleaning...")
            
            def update_progress(msg):
                progress.update(task, description=msg)
                
            cleaned_text = scrubber.phase_1_clean(raw_text, story_title=story_title, progress_callback=update_progress)
            
            progress.update(task, advance=60, description=f"[cyan]Saving cleaned text...")
            with open(cleaned_file_path, 'w', encoding='utf-8') as f:
                f.write(cleaned_text)
                
            progress.update(task, advance=10, description=f"[green]Phase 1 Complete!")

    # ------------------------------------------------------------------ #
    #  Long texts: split into numbered parts of about --max-minutes each  #
    # ------------------------------------------------------------------ #
    from src import parts as _parts
    book = args.story_name
    with open(cleaned_file_path, "r", encoding="utf-8") as f:
        book_text = f.read()
    part_plan = _parts.plan_parts(book_text, args.max_minutes)
    multi = len(part_plan) > 1
    if multi:
        _parts.write_parts(book, book_text, part_plan)
        console.print(f"\n[bold]{book} is long: about {sum(p['minutes'] for p in part_plan):.0f} minutes, "
                      f"{len(part_plan)} parts of up to {args.max_minutes:g} minutes[/bold]")
        console.print(_parts.summary(part_plan))
        from src.config import ConfigError, parse_parts
        try:
            wanted = parse_parts(args.part, len(part_plan))
        except ConfigError as e:
            console.print(f"[red]{e}[/red]")
            return
        if len(wanted) > 1 and not args.plan:
            import subprocess
            base, skip = [], False
            for a in sys.argv[1:]:                  # the same command, minus --part
                if skip:
                    skip = False
                elif a == "--part":
                    skip = True
                elif not a.startswith("--part="):
                    base.append(a)
            for i, n in enumerate(wanted, 1):
                console.print(f"\n[bold magenta]=== Part {n} of {len(part_plan)} ({i}/{len(wanted)} requested) ===[/bold magenta]")
                rc = subprocess.call([sys.executable, os.path.abspath(__file__), *base, "--part", str(n)])
                if rc != 0:
                    console.print(f"[red]Part {n} stopped (exit {rc}); later parts were not started. "
                                  f"Run the same command again to continue; finished parts are skipped.[/red]")
                    raise SystemExit(rc)
            return
        args.part = wanted[0] if wanted else 0
        if (args.plan or not args.part) and not args.design_voices:
            console.print(f"\n[yellow]Render parts with --part N, --part 11-15 or --part all "
                          f"(or part: in the project file)[/yellow]\n"
                          f"[dim](the cast is found once for the whole book and shared by every part; "
                          f"--max-minutes 0 renders it as one piece)[/dim]")
            return
    elif str(args.part).strip().lower() not in ("0", "1", "all", "1-1"):
        console.print(f"[red]{book} is a single part; --part {args.part} does not exist[/red]")
        return
    else:
        args.part = 0 if str(args.part).strip() == "0" else 1
    if args.plan and not args.design_voices:
        console.print(f"{book}: about {part_plan[0]['minutes']:.0f} minutes, one part")
        return

    # ------------------------------------------------------------------ #
    #  Phase 2.1 — Character Discovery                                    #
    # ------------------------------------------------------------------ #
    profiles_file_path = f"data/profiles/{args.story_name}.jsonl"

    with Progress(
        SpinnerColumn(spinner_name="line"),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeRemainingColumn(),
    ) as progress:
        task2 = progress.add_task(f"[cyan]Phase 2.1: Discovering characters...", total=None)

        # Skip if profiles file is newer than the cleaned file
        if (not args.force and os.path.exists(profiles_file_path) and os.path.exists(cleaned_file_path) and
                os.path.getmtime(profiles_file_path) > os.path.getmtime(cleaned_file_path)):
            progress.update(task2, description="[green]Phase 2.1: Skipped (profiles up to date)")
        else:
            if not os.path.exists(cleaned_file_path):
                console.print(f"[red]Error: Cleaned file not found at {cleaned_file_path}. Run Phase 1 first.[/red]")
                return

            with open(cleaned_file_path, "r", encoding="utf-8") as f:
                cleaned_text = f.read()

            from src.extractors.character_extractor import CharacterExtractor
            extractor = CharacterExtractor(model_name=model)

            from src.progress import updater
            update_progress2 = updater(progress, task2)

            characters = extractor.discover_characters(
                cleaned_text, progress_callback=update_progress2
            )

            # Write one DiscoveredCharacter per line as JSONL
            with open(profiles_file_path, "w", encoding="utf-8") as f:
                for char in characters:
                    f.write(char.model_dump_json() + "\n")

            progress.update(
                task2,
                description=f"[green]Phase 2.1 Complete! Found {len(characters)} character(s).",
            )

    console.print(f"\n[bold green]Phase 2.1 complete — profiles: {profiles_file_path}[/bold green]")

    # ------------------------------------------------------------------ #
    #  Phase 2.2 — Deep Profiling (VoiceProfile per character)            #
    # ------------------------------------------------------------------ #
    with Progress(
        SpinnerColumn(spinner_name="line"),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeRemainingColumn(),
    ) as progress:
        task3 = progress.add_task("[cyan]Phase 2.2: Profiling characters...", total=None)

        # Check whether profiles already have a voice_profile
        profiles_have_voice = False
        if os.path.exists(profiles_file_path):
            with open(profiles_file_path, "r", encoding="utf-8") as f:
                first_line = f.readline()
                if first_line:
                    first_char = json.loads(first_line)
                    profiles_have_voice = "base_voice_profile" in first_char

        if (not args.force and profiles_have_voice and
            os.path.getmtime(profiles_file_path) > os.path.getmtime(cleaned_file_path)
        ):
            progress.update(task3, description="[green]Phase 2.2: Skipped (voice profiles up to date)")
        else:
            from src.models.schemas import DiscoveredCharacter
            discovered = []
            with open(profiles_file_path, "r", encoding="utf-8") as f:
                for line in f:
                    discovered.append(DiscoveredCharacter(**json.loads(line)))

            with open(cleaned_file_path, "r", encoding="utf-8") as f:
                cleaned_text = f.read()

            from src.extractors.character_extractor import CharacterExtractor
            extractor = CharacterExtractor(model_name=model)

            from src.progress import updater
            update_progress3 = updater(progress, task3)

            # Question-driven retrieval over a cached index of the story; falls back to name matching if no
            # embedding model is available (e.g. Ollama not running)
            story_index = None
            try:
                from src.extractors.story_index import StoryIndex
                story_index = StoryIndex.load_or_build(
                    cleaned_text, args.story_name, log=lambda m: progress.update(task3, description=f"[cyan]Phase 2.2: {m}"))
            except Exception as e:
                console.print(f"[yellow]Story index unavailable ({e}); profiling from name matches only.[/yellow]")

            full_characters = extractor.profile_characters(
                cleaned_text, discovered, progress_callback=update_progress3, index=story_index
            )

            # Overwrite JSONL with full Character records (includes VoiceProfile)
            with open(profiles_file_path, "w", encoding="utf-8") as f:
                for char in full_characters:
                    f.write(char.model_dump_json() + "\n")

            progress.update(
                task3,
                description=f"[green]Phase 2.2 Complete! Profiled {len(full_characters)} character(s).",
            )

    # ------------------------------------------------------------------ #
    #  Phase 2.3 — Voice matching (Common Voice) / Parler seeds           #
    # ------------------------------------------------------------------ #
    tts_engine_choice = (args.tts_engine or os.getenv("TTS_ENGINE", "edge-tts")).lower()
    is_fish_audio = tts_engine_choice in ("fish", "fish-audio", "fish_audio")

    if is_fish_audio and os.path.exists(profiles_file_path):
        from src.models.schemas import Character
        from src.audio.parler_generator import ParlerVoiceGenerator

        chars_to_seed = []
        with open(profiles_file_path, "r", encoding="utf-8") as f:
            for line in f:
                chars_to_seed.append(Character(**json.loads(line)))

        # Stories whose profiling found no narrator still have NARRATOR narration: infer one from the cast
        from src.audio.voice_matcher import ensure_narrator
        narrator_added = ensure_narrator(chars_to_seed)
        if narrator_added:
            nv = chars_to_seed[0].base_voice_profile
            console.print(f"[yellow]No narrator in profiles - inferred: {nv.gender}, {nv.accent}[/yellow]")

        # Work out the narrator's voice from the story itself (person, setting, tone), once per story
        from src.extractors.narrator_profiler import analyze_narrator, apply_narrator_profile, narrator_analyzed
        narrator_updated = False
        if args.force or not narrator_analyzed(chars_to_seed):
            with open(cleaned_file_path, "r", encoding="utf-8") as f:
                story_text = f.read()
            narr = analyze_narrator(story_text, chars_to_seed, model)
            if narr:
                nc = apply_narrator_profile(chars_to_seed, narr)
                nc.base_voice_profile.reference_audio_path = ""     # force a fresh voice match in Phase 4
                narrator_updated = True
                shared = f", same voice as {narr['matches_tag']}" if narr.get("matches_tag") else ""
                console.print(f"[yellow]Narrator: {narr['person']}-person, {narr['gender']}, {narr['age_range']}, "
                              f"{narr['accent']}{shared}[/yellow]\n  [dim]{narr.get('rationale', '')}[/dim]")

        # Check if all characters already have valid seed audio files
        from src.audio.voice_matcher import clip_level_dbfs, MIN_LEVEL_DBFS
        use_commonvoice = args.voices == "elevenlabs" or (args.voices == "commonvoice" and os.path.exists("data/voices/voices.db"))
        if use_commonvoice:
            # Common Voice matching happens in Phase 4, once the script shows who actually speaks.
            needs_seeding = narrator_added or narrator_updated
        else:
            needs_seeding = args.force or narrator_added or narrator_updated or any(
                not c.base_voice_profile.reference_audio_path or
                not os.path.exists(c.base_voice_profile.reference_audio_path)
                for c in chars_to_seed
            )

        with Progress(
            SpinnerColumn(spinner_name="line"),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            TimeRemainingColumn(),
        ) as progress:
            task_seed = progress.add_task("[cyan]Phase 2.3: Matching character voices...", total=len(chars_to_seed))

            if not needs_seeding:
                progress.update(task_seed, completed=len(chars_to_seed), description="[green]Phase 2.3: Skipped (voice seeds up to date)")
            else:
                updated_chars = chars_to_seed if use_commonvoice else None
                if updated_chars is None:
                    generator = ParlerVoiceGenerator()

                    def update_progress_seed(msg, current, total):
                        progress.update(task_seed, completed=current, total=total, description=f"[cyan]Phase 2.3: {msg}")

                    updated_chars = generator.generate_cast_seeds(
                        chars_to_seed,
                        story_name=unit,
                        progress_callback=update_progress_seed,
                        force=args.force,
                    )

                # Persist updated characters with reference_audio_path back to profiles JSONL
                with open(profiles_file_path, "w", encoding="utf-8") as f:
                    for char in updated_chars:
                        f.write(char.model_dump_json() + "\n")

                progress.update(task_seed, completed=len(chars_to_seed), description="[green]Phase 2.3 Complete! Character voice seeds ready.")

    # --- Summary table ---
    from rich.table import Table
    table = Table(title=f"Characters — {args.story_name}", show_lines=True)
    table.add_column("Tag", style="bold cyan", no_wrap=True)
    table.add_column("Name", style="bold")
    table.add_column("Role", style="italic")
    table.add_column("Gender")
    table.add_column("Age Range")
    table.add_column("Accent")
    table.add_column("Voice Seed Audio", style="green")

    if os.path.exists(profiles_file_path):
        with open(profiles_file_path, "r", encoding="utf-8") as f:
            for line in f:
                c = json.loads(line)
                vp = c.get("base_voice_profile", {})
                seed_path = vp.get("reference_audio_path", "")
                seed_label = (os.path.basename(os.path.dirname(seed_path)) or os.path.basename(seed_path)) if seed_path else "None"
                table.add_row(
                    c.get("tag", ""),
                    c.get("canonical_name", ""),
                    c.get("role", ""),
                    vp.get("gender", ""),
                    (f"{vp['age_estimate']} ({vp.get('age_range', '').split(' ')[0]})" if vp.get("age_estimate")
                     else vp.get("age_range", "")),
                    vp.get("accent", ""),
                    seed_label,
                )
    console.print(table)

    if args.design_voices:
        if not (is_fish_audio and args.voices == "elevenlabs"):
            console.print("[red]--design-voices needs --tts fish-audio and --voices elevenlabs "
                          "(engine: fish-audio, voices: elevenlabs in the project file)[/red]")
            return
        from src import design_all
        design_all.run(book, profiles_file_path, open(cleaned_file_path, encoding="utf-8").read(), model, console,
                       min_mentions=args.min_mentions, preview=args.plan)
        return

    # From here on, everything is per part (script, scenes, sounds, speech, mix); the cast, voices and
    # pronunciations stay those of the whole book.
    unit = _parts.unit_name(book, args.part if multi else None)
    part_text_path = _parts.part_path(book, args.part) if multi else cleaned_file_path
    if multi:
        console.print(f"[bold cyan]Part {args.part} of {len(part_plan)}: {part_plan[args.part - 1]['label']} "
                      f"(~{part_plan[args.part - 1]['minutes']:g} min) -> {unit}[/bold cyan]")

    # ------------------------------------------------------------------ #
    #  Phase 3 — Script Parsing & Phase 3.5 Script Enrichment             #
    # ------------------------------------------------------------------ #
    script_file_path = f"data/scripts/{unit}.jsonl"

    with Progress(
        SpinnerColumn(spinner_name="line"),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeRemainingColumn(),
    ) as progress:
        task4 = progress.add_task("[cyan]Phase 3: Parsing script...", total=None)

        # Check whether script already has structural metadata and enrichment
        script_is_ready = False
        if os.path.exists(script_file_path):
            with open(script_file_path, "r", encoding="utf-8") as f:
                first_line = f.readline()
                if first_line:
                    try:
                        first_node = json.loads(first_line)
                        script_is_ready = "paragraph_index" in first_node and "tts_text" in first_node
                    except Exception:
                        pass

        # Skip only if script file is newer than profiles file AND has required fields
        if (not args.force and script_is_ready and os.path.exists(profiles_file_path) and
                os.path.getmtime(script_file_path) > os.path.getmtime(profiles_file_path)):
            progress.update(task4, description="[green]Phase 3 & 3.5: Skipped (script up to date)")
        else:
            from src.models.schemas import Character
            full_characters = []
            with open(profiles_file_path, "r", encoding="utf-8") as f:
                for line in f:
                    full_characters.append(Character(**json.loads(line)))

            with open(part_text_path, "r", encoding="utf-8") as f:
                cleaned_text = f.read()

            from src.extractors.script_parser import ScriptParser
            parser = ScriptParser(model_name=model)

            from src.progress import updater
            update_progress4 = updater(progress, task4)

            script_nodes = parser.parse(
                cleaned_text, full_characters, progress_callback=update_progress4
            )

            # Phase 3.5: Enrich dialogue nodes with emotion & acoustic voice tags
            from src.extractors.script_enricher import ScriptEnricher
            enricher = ScriptEnricher(model_name=model)

            update_progress_enrich = updater(progress, task4, "[cyan]Phase 3.5: ")

            # Narration read by a character (their letters and diary) is performed like dialogue, not told
            performed = set()
            try:
                from src import narrators
                with open(cleaned_file_path, "r", encoding="utf-8") as f:
                    whole_book = f.read()
                book_entries, _ = narrators.refresh(book, whole_book, full_characters)
                performed = narrators.performed_indices(script_nodes, book_entries, whole_book, cleaned_text,
                                                        full_characters)
                if performed:
                    console.print(f"  [dim]{len(performed)} passages are written by a character; "
                                  f"they will be directed like dialogue[/dim]")
            except Exception as e:
                console.print(f"[yellow]Narrator lookup skipped for direction ({type(e).__name__}: {e})[/yellow]")

            script_nodes = enricher.enrich_script(
                script_nodes, progress_callback=update_progress_enrich, performed=performed
            )

            with open(script_file_path, "w", encoding="utf-8") as f:
                for node in script_nodes:
                    f.write(node.model_dump_json() + "\n")

            progress.update(
                task4,
                description=f"[green]Phase 3 & 3.5 Complete! {len(script_nodes)} script nodes written & enriched.",
            )

    # Brief script summary
    if os.path.exists(script_file_path):
        from collections import Counter
        speaker_counts: Counter = Counter()
        type_counts: Counter = Counter()
        enriched_count = 0
        with open(script_file_path, "r", encoding="utf-8") as f:
            for line in f:
                node = json.loads(line)
                speaker_counts[node["speaker_name"]] += 1
                type_counts[node["node_type"]] += 1
                if node.get("voice_tags"):
                    enriched_count += 1

        console.print(f"\n[bold green]Script saved to: {script_file_path}[/bold green]")
        console.print(
            f"  Nodes: [cyan]{sum(type_counts.values())}[/cyan] total  "
            f"[yellow]{type_counts.get('narration', 0)}[/yellow] narration  "
            f"[magenta]{type_counts.get('dialogue', 0)}[/magenta] dialogue  "
            f"([bold green]{enriched_count}[/bold green] enriched with acoustic tags)"
        )
        for speaker, count in speaker_counts.most_common():
            console.print(f"  {speaker}: [dim]{count} node(s)[/dim]")

    # ------------------------------------------------------------------ #
    #  Phase 3.6 — Scene sheet (ambience per scene, one-off sound effects) #
    # ------------------------------------------------------------------ #
    scenes_file_path = f"data/scenes/{unit}.json"
    if os.path.exists(script_file_path) and not args.no_sounds:
        from src.models.schemas import ScriptNode
        with open(script_file_path, "r", encoding="utf-8") as f:
            scene_nodes = [ScriptNode(**json.loads(line)) for line in f if line.strip()]
        sheet_ok = False
        if os.path.exists(scenes_file_path) and not args.rescene:
            try:
                with open(scenes_file_path, "r", encoding="utf-8") as f:
                    sheet_ok = json.load(f).get("node_count") == len(scene_nodes)
            except Exception:
                pass
        if sheet_ok:
            console.print(f"[green]Phase 3.6: Scene sheet up to date ({scenes_file_path})[/green]")
        else:
            from src.extractors.scene_director import build_scene_sheet
            from src.progress import make_progress, updater
            with make_progress(console) as bar:
                t = bar.add_task("[cyan]Phase 3.6: Building scene sheet...", total=None)
                sheet = build_scene_sheet(scene_nodes, model, progress_callback=updater(bar, t, "[cyan]Phase 3.6: "))
            sheet = {"node_count": len(scene_nodes), **sheet}
            os.makedirs(os.path.dirname(scenes_file_path), exist_ok=True)
            with open(scenes_file_path, "w", encoding="utf-8") as f:
                json.dump(sheet, f, indent=2, ensure_ascii=False)
            console.print(f"[bold green]Phase 3.6: {len(sheet['scenes'])} scenes, "
                          f"{len(sheet['effects'])} sound effects -> {scenes_file_path}[/bold green]")

    # ------------------------------------------------------------------ #
    #  Phase 3.7 — Find the sounds named in the scene sheet (Freesound)   #
    # ------------------------------------------------------------------ #
    sound_sheet = None
    if os.path.exists(scenes_file_path) and not args.no_sounds:
        with open(scenes_file_path, "r", encoding="utf-8") as f:
            sound_sheet = json.load(f)
        from src.audio.staging import assign_positions
        from src.models.schemas import ScriptNode as _SN2
        with open(script_file_path, "r", encoding="utf-8") as f:
            stage_nodes = [_SN2(**json.loads(line)) for line in f if line.strip()]
        if assign_positions(sound_sheet, stage_nodes):      # stereo placement per scene; hand-editable in the sheet
            with open(scenes_file_path, "w", encoding="utf-8") as f:
                json.dump(sound_sheet, f, indent=2, ensure_ascii=False)
            console.print("[green]Phase 3.6: stereo positions added to the scene sheet[/green]")
        pending =(any(s.get("ambience") and (s.get("ambience_files") is None or not all(s["ambience_files"]))
                       for s in sound_sheet["scenes"]) or
                   any(not e.get("file") for e in sound_sheet["effects"]))
        if pending and os.getenv("FREESOUND_API_KEY"):
            from src.audio.sound_library import SoundLibrary, llm_judge, resolve_sheet
            console.print("[cyan]Phase 3.7: Finding sounds (cached after the first time)...[/cyan]")
            resolve_sheet(sound_sheet, SoundLibrary(judge=llm_judge(model)),
                          log=lambda m: console.print(f"[dim]{m}[/dim]"))
            with open(scenes_file_path, "w", encoding="utf-8") as f:
                json.dump(sound_sheet, f, indent=2, ensure_ascii=False)
        elif pending:
            console.print("[yellow]Phase 3.7: FREESOUND_API_KEY not set; sounds not fetched.[/yellow]")

    # ------------------------------------------------------------------ #
    #  Phase 3.8 — Pronunciation table (approved respellings are applied in Phase 4) #
    # ------------------------------------------------------------------ #
    if os.path.exists(script_file_path):
        from src import pronunciation
        from src.models.schemas import ScriptNode as _SN, Character as _Ch
        ptable = pronunciation.load(book)
        scanned_path = f"data/pronunciations/{book}.scanned.json"      # parts already searched for new terms
        scanned = json.load(open(scanned_path, encoding="utf-8")) if os.path.exists(scanned_path) else []
        if not ptable or (multi and unit not in scanned):
            with open(script_file_path, "r", encoding="utf-8") as f:
                p_nodes = [_SN(**json.loads(line)) for line in f if line.strip()]
            with open(profiles_file_path, "r", encoding="utf-8") as f:
                p_chars = [_Ch(**json.loads(line)) for line in f if line.strip()]
            try:
                from src.progress import make_progress, updater
                with make_progress(console) as bar:
                    t = bar.add_task("[cyan]Phase 3.8: Finding words that need a pronunciation...", total=None)
                    ptable = pronunciation.propose(book, p_nodes, p_chars, model,
                                                   pronunciation.region_hint(book),
                                                   progress=updater(bar, t, "[cyan]Phase 3.8: "))
                if multi:
                    os.makedirs("data/pronunciations", exist_ok=True)
                    json.dump(sorted(set(scanned) | {unit}), open(scanned_path, "w", encoding="utf-8"))
                console.print(f"[bold green]Phase 3.8: {len(ptable)} terms -> {pronunciation.path_for(book)}"
                              f" (review, then run scripts/audition_pronunciation.py)[/bold green]")
            except Exception as e:
                console.print(f"[yellow]Phase 3.8: pronunciation scan skipped ({e})[/yellow]")
        if ptable:
            console.print(f"[green]Phase 3.8: pronunciations: {pronunciation.status_line(ptable)}[/green]")

    # ------------------------------------------------------------------ #
    #  Phase 3.9 — Narrators (journals, diaries and letters read by their writers) #
    # ------------------------------------------------------------------ #
    narrator_entries = []
    if os.path.exists(script_file_path) and os.path.exists(profiles_file_path):
        from src import narrators
        from src.models.schemas import Character as _Ch2
        with open(profiles_file_path, "r", encoding="utf-8") as f:
            n_chars = [_Ch2(**json.loads(line)) for line in f if line.strip()]
        with open(cleaned_file_path, "r", encoding="utf-8") as f:
            narrator_entries, n_notes = narrators.refresh(book, f.read(), n_chars)
        if narrator_entries:
            console.print(f"[green]Phase 3.9: narrators: {narrators.status_line(narrator_entries)}[/green]")
            if n_notes:
                console.print(f"  [dim]read by the default narrator: {len(n_notes)} stretches, e.g. {n_notes[0]}[/dim]")
            console.print(f"  [dim]to change a narrator, edit {narrators.path_for(book)} and mark it approved[/dim]")

    # ------------------------------------------------------------------ #
    #  Phase 4 — Audio Rendering & Stitching                              #
    # ------------------------------------------------------------------ #
    output_dir = "data/output"
    wav_deliverable = os.path.join(output_dir, f"{unit}.wav")
    mp3_deliverable = os.path.join(output_dir, f"{unit}.mp3")

    with Progress(
        SpinnerColumn(spinner_name="line"),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeRemainingColumn(),
    ) as progress:
        task5 = progress.add_task("[cyan]Phase 4: Rendering audio drama...", total=100)

        # Skip if deliverable exists and is newer than script
        if (not args.force and os.path.exists(wav_deliverable) and os.path.exists(script_file_path) and
                os.path.getmtime(wav_deliverable) > os.path.getmtime(script_file_path) and
                not (sound_sheet and os.path.getmtime(scenes_file_path) > os.path.getmtime(wav_deliverable)) and
                not (os.path.exists(f"data/pronunciations/{book}.json") and
                     os.path.getmtime(f"data/pronunciations/{book}.json") > os.path.getmtime(wav_deliverable)) and
                not (project and os.path.getmtime(project.path) > os.path.getmtime(wav_deliverable)) and
                not (os.path.exists(f"data/narrators/{book}.json") and
                     os.path.getmtime(f"data/narrators/{book}.json") > os.path.getmtime(wav_deliverable))):
            progress.update(task5, completed=100, description="[green]Phase 4: Skipped (audio deliverables up to date)")
        else:
            from src.models.schemas import ScriptNode, Character
            from src.audio.tts_driver import EdgeTTSDriver, FishAudioTTSDriver, ElevenLabsTTSDriver
            from src.audio.stitcher import AudioStitcher

            script_nodes = []
            with open(script_file_path, "r", encoding="utf-8") as f:
                for line in f:
                    script_nodes.append(ScriptNode(**json.loads(line)))

            full_characters = []
            with open(profiles_file_path, "r", encoding="utf-8") as f:
                for line in f:
                    full_characters.append(Character(**json.loads(line)))

            if narrator_entries:
                from src import narrators
                with open(cleaned_file_path, "r", encoding="utf-8") as f:
                    whole_book = f.read()
                with open(part_text_path, "r", encoding="utf-8") as f:
                    this_part = f.read()
                moved = narrators.retag(script_nodes, narrator_entries, whole_book, this_part, full_characters)
                if moved:
                    who = {c.tag: c.canonical_name for c in full_characters}
                    console.print("  Narration read by: " + ", ".join(
                        f"{who.get(t, t)} ({n} passages)" for t, n in sorted(moved.items(), key=lambda kv: -kv[1])))

            tts_choice = (args.tts_engine or os.getenv("TTS_ENGINE", "edge-tts")).lower()

            # Only characters who actually speak in the script (plus the narrator) get a voice
            speaking_tags = {n.speaker_tag for n in script_nodes}
            all_characters = full_characters
            # (not every "is_narrator" character: a long book has several first-person writers, and only the
            # narrator actually used in this script needs a voice)
            full_characters = [c for c in all_characters if c.tag in speaking_tags or c.tag == "NARRATOR"]
            shared_with = {c.base_voice_profile.same_voice_as for c in full_characters}
            full_characters += [c for c in all_characters if c.tag in shared_with and c not in full_characters]
            silent = [c.canonical_name for c in all_characters if c not in full_characters]
            if silent:
                console.print(f"  [dim]No lines in the script, no voice assigned: {', '.join(silent)}[/dim]")

            # Gender, age or accent the text never states: infer them for the people speaking in this part
            from src.extractors import profile_filler
            if profile_filler.needs_filling(full_characters):
                with open(part_text_path, "r", encoding="utf-8") as f:
                    opening = f.read()[:1800]
                from src.progress import make_progress, updater
                with make_progress(console) as bar:
                    t = bar.add_task("[cyan]Inferring unstated gender, age and accent...", total=None)
                    filled = profile_filler.fill(full_characters, script_nodes, model, opening, title=book.replace("_", " "),
                                                 log=lambda m: console.print(f"  [cyan]profile[/cyan] {m}"),
                                                 progress=updater(bar, t, "[cyan]Inferring unstated details: "))
                if filled:
                    with open(profiles_file_path, "w", encoding="utf-8") as f:
                        for char in all_characters:
                            f.write(char.model_dump_json() + "\n")
                    os.utime(script_file_path, None)   # keep the script 'newer' than the profiles file

            if tts_choice in ("fish", "fish-audio", "fish_audio") and args.voices == "elevenlabs":
                from src.audio.voice_designer import VoiceDesigner, design_needed
                if any(design_needed(c) for c in full_characters):
                    try:
                        from src.progress import make_progress, updater
                        with make_progress(console) as bar:
                            t = bar.add_task("[cyan]Designing character voices with ElevenLabs...", total=None)
                            VoiceDesigner(book, reuse_existing=multi).design_cast(
                                full_characters, log=lambda m: console.print(f"  [cyan]voice[/cyan] {m}"),
                                story_text=open(cleaned_file_path, encoding="utf-8").read(), model_name=model,
                                progress=updater(bar, t, "[cyan]Designing voices: "))
                        with open(profiles_file_path, "w", encoding="utf-8") as f:
                            for char in all_characters:
                                f.write(char.model_dump_json() + "\n")
                        os.utime(script_file_path, None)   # keep the script 'newer' than the profiles file
                    except Exception as e:
                        console.print(f"[red]Voice design failed: {e}[/red]")
                        raise SystemExit(1)

            if (tts_choice in ("fish", "fish-audio", "fish_audio") and args.voices == "commonvoice"
                    and os.path.exists("data/voices/voices.db")):
                from src.audio.voice_matcher import VoiceMatcher, clip_level_dbfs, MIN_LEVEL_DBFS

                def _needs_voice(c):
                    p = (c.base_voice_profile.reference_audio_path or "").replace("\\", "/")
                    return (not p.startswith("data/voices/") or not os.path.exists(p)
                            or clip_level_dbfs(p) < MIN_LEVEL_DBFS)

                if args.force or any(_needs_voice(c) for c in full_characters):
                    try:
                        VoiceMatcher().match_cast(
                            full_characters, log=lambda m: console.print(f"  [cyan]voice[/cyan] {m}"))
                        with open(profiles_file_path, "w", encoding="utf-8") as f:
                            for char in all_characters:
                                f.write(char.model_dump_json() + "\n")
                        os.utime(script_file_path, None)   # keep the script 'newer' than the profiles file
                    except FileNotFoundError as e:
                        console.print(f"[yellow]Common Voice library unavailable ({e}).[/yellow]")

            if tts_choice in ("elevenlabs", "eleven", "11labs"):
                driver = ElevenLabsTTSDriver()
                need = sum(len(n.text) for n in script_nodes)
                left = driver.credits_remaining()
                console.print(f"  Engine: [bold green]ElevenLabs[/bold green] ({driver.model})")
                if left is not None:
                    colour = "yellow" if need > left else "dim"
                    console.print(f"  [{colour}]About {need:,} characters to synthesize, {left:,} credits left "
                                  f"(cached lines are not charged again)[/{colour}]")
            elif tts_choice in ("fish", "fish-audio", "fish_audio"):
                driver = FishAudioTTSDriver()
                console.print("  Engine: [bold magenta]Fish Audio[/bold magenta]")
            else:
                driver = EdgeTTSDriver()
                console.print("  Engine: [bold cyan]Edge-TTS[/bold cyan]")

            stitcher = AudioStitcher(tts_driver=driver)

            # MP3 tags: one album per book, one track per part
            first_line = next((l for l in book_text.splitlines() if l.strip()), "")
            found_title, found_author = _parts.title_and_author(first_line)
            book_title = args.title or found_title or book.replace("_", " ").title()
            tag_metadata = {
                "title": f"{book_title}, Part {args.part}" if multi else book_title,
                "album": book_title, "author": args.author or found_author,
                "part": args.part if multi else 0, "parts": len(part_plan) if multi else 0,
                "cover": args.cover or "",
                "comment": "Full-cast audio drama made with Vox Classica; voices are AI-generated.",
            }

            # Display allocated cast voices in the terminal
            if hasattr(driver, "assign_cast_voices"):
                cast_map = driver.assign_cast_voices(full_characters)
                console.print("\n[bold cyan]Cast Voice Assignments:[/bold cyan]")
                for c in full_characters:
                    vs = cast_map.get(c.tag)
                    if vs:
                        v_label = f" - {vs.description}" if vs.description else ""
                        console.print(f"  [bold green]{c.canonical_name}[/bold green] ({c.base_voice_profile.gender}): [yellow]{vs.voice_name}[/yellow]{v_label}")
                console.print()

            def update_progress5(msg, current, total):
                pct = int((current / max(1, total)) * 100)
                progress.update(task5, completed=pct, description=f"[cyan]{msg}")

            wav_path, mp3_path = stitcher.render_and_stitch(
                story_name=unit,
                pronunciation_story=book,
                script_nodes=script_nodes,
                characters=full_characters,
                output_dir=output_dir,
                progress_callback=update_progress5,
                force=args.force,
                sheet=sound_sheet,
                metadata=tag_metadata,
            )

            progress.update(task5, completed=100, description="[green]Phase 4 Complete! Audio rendered successfully.")

    if os.path.exists(wav_deliverable):
        console.print(f"\n[bold green]Final Audio Deliverables:[/bold green]")
        console.print(f"  WAV: [cyan]{wav_deliverable}[/cyan] ({os.path.getsize(wav_deliverable) // 1024} KB)")
        if os.path.exists(mp3_deliverable):
            console.print(f"  MP3: [cyan]{mp3_deliverable}[/cyan] ({os.path.getsize(mp3_deliverable) // 1024} KB)")


if __name__ == "__main__":
    from src.llm import DailyLimitReached
    try:
        main()
    except DailyLimitReached as e:
        console.print(f"\n[bold red]Stopped:[/bold red] {e}\n"
                      "Everything finished so far is saved; run the same command again to continue.")
        raise SystemExit(1)
