"""Command line: which story, which options. The work itself is in src/pipeline.py."""
import argparse
import os
import subprocess
import sys

from dotenv import load_dotenv
from rich.console import Console

# Modules under src/ read some settings as they are imported, so they are imported only after the project file
# and .env have been loaded.


def build_parser() -> argparse.ArgumentParser:
    """Every option and its default. The web interface's jobs use the same ones."""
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
    parser.add_argument("--rescript", action="store_true",
                        help="write the script again for this part, replacing hand edits to it")
    parser.add_argument("--plan", action="store_true", help="show how a long text splits into parts, then stop")
    return parser


def main():
    # A project file (.yaml) can stand in for the story name and carry every option; see src/config.py.
    # Its settings go into the environment before .env is read, so they win over .env; flags win over both.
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
    from src import pipeline
    from src.llm import DailyLimitReached

    parser = build_parser()
    if project:
        parser.set_defaults(**project.args)
    args = parser.parse_args()
    if project:
        args.story_name = project.story_name

    model = os.getenv("MODEL", "default-model")

    console = Console()
    console.print("[bold green]Starting Vox Classica[/bold green]")
    console.print(f"Story: [bold cyan]{args.story_name}[/bold cyan]")
    console.print(f"Model: [bold yellow]{model}[/bold yellow]\n")

    job = pipeline.Job(args, model, pipeline.Reporter(console), project)
    try:
        run(pipeline, job, console)
    except pipeline.StepError as e:
        console.print(f"[red]{e}[/red]")
        raise SystemExit(1)
    except DailyLimitReached as e:
        console.print(f"\n[bold red]Stopped:[/bold red] {e}\n"
                      "Everything finished so far is saved; run the same command again to continue.")
        raise SystemExit(1)


def run(pipeline, job, console):
    """Which steps to run, and for which part(s)."""
    from src.config import ConfigError, parse_parts
    args = job.args
    pipeline.clean(job)
    plan = pipeline.split(job)

    # Long texts are split into numbered parts of about --max-minutes each
    if job.multi:
        try:
            wanted = parse_parts(args.part, len(plan))
        except ConfigError as e:
            console.print(f"[red]{e}[/red]")
            return
        if len(wanted) > 1 and not args.plan:
            render_each(wanted, len(plan), console)
            return
        job.part = wanted[0] if wanted else 0
        if (args.plan or not job.part) and not args.design_voices:
            console.print("\n[yellow]Render parts with --part N, --part 11-15 or --part all "
                          "(or part: in the project file)[/yellow]\n"
                          "[dim](the cast is found once for the whole book and shared by every part; "
                          "--max-minutes 0 renders it as one piece)[/dim]")
            return
    elif str(args.part).strip().lower() not in ("0", "1", "all", "1-1"):
        console.print(f"[red]{job.book} is a single part; --part {args.part} does not exist[/red]")
        return
    if args.plan and not args.design_voices:
        console.print(f"{job.book}: about {plan[0]['minutes']:.0f} minutes, one part")
        return

    pipeline.run(job, pipeline.BOOK_STEPS)
    if args.design_voices:
        pipeline.design_voices(job)
        return

    # From here on everything is per part (script, scenes, sounds, speech, mix); the cast, voices and
    # pronunciations stay those of the whole book.
    if job.multi:
        info = plan[job.part - 1]
        console.print(f"[bold cyan]Part {job.part} of {len(plan)}: {info['label']} "
                      f"(~{info['minutes']:g} min) -> {job.unit}[/bold cyan]")
    pipeline.run(job, pipeline.PART_STEPS)


def render_each(wanted, total, console):
    """Several parts: the same command once per part, so one failure stops cleanly."""
    base, skip = [], False
    for a in sys.argv[1:]:                  # the same command, minus --part
        if skip:
            skip = False
        elif a == "--part":
            skip = True
        elif not a.startswith("--part="):
            base.append(a)
    for i, n in enumerate(wanted, 1):
        console.print(f"\n[bold magenta]=== Part {n} of {total} ({i}/{len(wanted)} requested) ===[/bold magenta]")
        rc = subprocess.call([sys.executable, os.path.abspath(__file__), *base, "--part", str(n)])
        if rc != 0:
            console.print(f"[red]Part {n} stopped (exit {rc}); later parts were not started. "
                          f"Run the same command again to continue; finished parts are skipped.[/red]")
            raise SystemExit(rc)


if __name__ == "__main__":
    main()
