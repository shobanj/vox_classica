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
    parser = argparse.ArgumentParser(description="Automated Multi-Speaker Audio Drama Engine")
    parser.add_argument("story_name", type=str, help="Name of the story to process (e.g., 'the_gift_of_the_magi')")
    parser.add_argument("--tts", dest="tts_engine", default=None, help="TTS engine: 'edge-tts', 'fish-audio' or 'elevenlabs'")
    parser.add_argument("--voices", choices=["commonvoice", "parler", "elevenlabs"], default="commonvoice",
                        help="Reference voice source for Fish cloning (commonvoice falls back to parler if library missing)")
    parser.add_argument("--no-sounds", action="store_true", help="Skip the scene sheet, ambience and sound effects")
    parser.add_argument("--rescene", action="store_true", help="Rebuild the scene sheet (data/scenes/<story>.json), overwriting hand edits")
    parser.add_argument("--force", action="store_true", help="Force re-generation of all phases and ignore cache")
    args = parser.parse_args()

    load_dotenv()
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
            
            story_title = args.story_name.replace('_', ' ').title()
            progress.update(task, advance=10, description=f"[cyan]Detecting boundaries and cleaning...")
            
            def update_progress(msg):
                progress.update(task, description=msg)
                
            cleaned_text = scrubber.phase_1_clean(raw_text, story_title=story_title, progress_callback=update_progress)
            
            progress.update(task, advance=60, description=f"[cyan]Saving cleaned text...")
            with open(cleaned_file_path, 'w', encoding='utf-8') as f:
                f.write(cleaned_text)
                
            progress.update(task, advance=10, description=f"[green]Phase 1 Complete!")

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

            def update_progress2(msg):
                progress.update(task2, description=msg)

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

            def update_progress3(msg):
                progress.update(task3, description=msg)

            full_characters = extractor.profile_characters(
                cleaned_text, discovered, progress_callback=update_progress3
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
                        story_name=args.story_name,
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
                    vp.get("age_range", ""),
                    vp.get("accent", ""),
                    seed_label,
                )
    console.print(table)

    # ------------------------------------------------------------------ #
    #  Phase 3 — Script Parsing & Phase 3.5 Script Enrichment             #
    # ------------------------------------------------------------------ #
    script_file_path = f"data/scripts/{args.story_name}.jsonl"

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

            with open(cleaned_file_path, "r", encoding="utf-8") as f:
                cleaned_text = f.read()

            from src.extractors.script_parser import ScriptParser
            parser = ScriptParser(model_name=model)

            def update_progress4(msg):
                progress.update(task4, description=msg)

            script_nodes = parser.parse(
                cleaned_text, full_characters, progress_callback=update_progress4
            )

            # Phase 3.5: Enrich dialogue nodes with emotion & acoustic voice tags
            from src.extractors.script_enricher import ScriptEnricher
            enricher = ScriptEnricher(model_name=model)

            def update_progress_enrich(msg, current, total):
                progress.update(task4, description=f"[cyan]Phase 3.5: {msg}")

            script_nodes = enricher.enrich_script(
                script_nodes, progress_callback=update_progress_enrich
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
    scenes_file_path = f"data/scenes/{args.story_name}.json"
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
            with console.status("[cyan]Phase 3.6: Building scene sheet...[/cyan]") as status:
                sheet = build_scene_sheet(
                    scene_nodes, model,
                    progress_callback=lambda m: status.update(f"[cyan]Phase 3.6: {m}[/cyan]"),
                )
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
        pending = (any(s.get("ambience") and (s.get("ambience_files") is None or not all(s["ambience_files"]))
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
    #  Phase 4 — Audio Rendering & Stitching                              #
    # ------------------------------------------------------------------ #
    output_dir = "data/output"
    wav_deliverable = os.path.join(output_dir, f"{args.story_name}.wav")
    mp3_deliverable = os.path.join(output_dir, f"{args.story_name}.mp3")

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
                not (sound_sheet and os.path.getmtime(scenes_file_path) > os.path.getmtime(wav_deliverable))):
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

            tts_choice = (args.tts_engine or os.getenv("TTS_ENGINE", "edge-tts")).lower()

            # Only characters who actually speak in the script (plus the narrator) get a voice
            speaking_tags = {n.speaker_tag for n in script_nodes}
            all_characters = full_characters
            full_characters = [c for c in all_characters
                               if c.tag in speaking_tags or c.is_narrator or c.tag == "NARRATOR"]
            silent = [c.canonical_name for c in all_characters if c not in full_characters]
            if silent:
                console.print(f"  [dim]No lines in the script, no voice assigned: {', '.join(silent)}[/dim]")

            if tts_choice in ("fish", "fish-audio", "fish_audio") and args.voices == "elevenlabs":
                from src.audio.voice_designer import VoiceDesigner, design_needed
                if any(design_needed(c) for c in full_characters):
                    try:
                        with console.status("[cyan]Designing character voices with ElevenLabs...[/cyan]"):
                            VoiceDesigner(args.story_name).design_cast(
                                full_characters, log=lambda m: console.print(f"  [cyan]voice[/cyan] {m}"),
                                story_text=open(cleaned_file_path, encoding="utf-8").read(), model_name=model)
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
                story_name=args.story_name,
                script_nodes=script_nodes,
                characters=full_characters,
                output_dir=output_dir,
                progress_callback=update_progress5,
                force=args.force,
                sheet=sound_sheet,
            )

            progress.update(task5, completed=100, description="[green]Phase 4 Complete! Audio rendered successfully.")

    if os.path.exists(wav_deliverable):
        console.print(f"\n[bold green]Final Audio Deliverables:[/bold green]")
        console.print(f"  WAV: [cyan]{wav_deliverable}[/cyan] ({os.path.getsize(wav_deliverable) // 1024} KB)")
        if os.path.exists(mp3_deliverable):
            console.print(f"  MP3: [cyan]{mp3_deliverable}[/cyan] ({os.path.getsize(mp3_deliverable) // 1024} KB)")


if __name__ == "__main__":
    main()
