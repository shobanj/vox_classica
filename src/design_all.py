"""
Design voices for a whole story's cast in one go (`--design-voices`), without rendering any audio.

Voices are normally designed part by part, only for who speaks in that part. This does the whole cast up front, so the
ElevenLabs credits can be spent once and every later part (and run) just reuses the saved reference clips, which live
on this machine and keep working after the ElevenLabs subscription ends.

Who gets a voice: the narrator, and every character named at least --min-mentions times in the text (default 5) who has
no designed voice yet. `--plan` with it lists them and the credits needed without spending any.
"""
import json
import os
import re

from src.models.schemas import Character

CREDITS_PER_VOICE = 300          # what one voice design costs, as measured on earlier runs


def mentions(c: Character, text: str) -> int:
    """How often the character's name (or a distinctive alias) appears in the text; a rough stand-in for 'how much do
    they matter', since the whole-book script does not exist before parts are rendered."""
    names = {c.canonical_name, *c.aliases}
    names = {n.strip() for n in names if len(n.strip()) >= 4 and n.strip().lower() not in {"narrator", "i (in journal)"}}
    if not names:
        return 0
    pat = re.compile(r"\b(?:" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")\b")
    return len(pat.findall(text))


def run(book: str, profiles_path: str, cleaned_text: str, model: str, console, min_mentions: int = 5,
        preview: bool = False) -> None:
    from rich.table import Table
    from src.audio.voice_designer import VoiceDesigner, design_needed, credits_left
    from src.extractors import profile_filler
    from src.progress import make_progress, updater

    with open(profiles_path, encoding="utf-8") as f:
        chars = [Character(**json.loads(l)) for l in f if l.strip()]
    by_tag = {c.tag: c for c in chars}

    def shared(c):
        return c.base_voice_profile.same_voice_as in by_tag and c.base_voice_profile.same_voice_as != c.tag

    counts = {c.tag: mentions(c, cleaned_text) for c in chars}
    want = [c for c in chars if not shared(c) and design_needed(c)
            and (c.tag == "NARRATOR" or c.is_narrator or counts[c.tag] >= min_mentions)]
    skipped = [c for c in chars if not shared(c) and design_needed(c) and c not in want]

    if want and profile_filler.needs_filling(want) and not preview:
        with make_progress(console) as bar:
            t = bar.add_task("[cyan]Inferring unstated gender, age and accent...", total=None)
            profile_filler.fill(want, [], model, cleaned_text[:1800], title=book.replace("_", " "),
                                log=lambda m: console.print(f"  [cyan]profile[/cyan] {m}"),
                                progress=updater(bar, t, "[cyan]Inferring unstated details: "))

    table = Table(title=f"Voices to design: {book}", show_lines=False)
    for col in ("Name", "Gender", "Age", "Accent", "Mentions"):
        table.add_column(col)
    for c in sorted(want, key=lambda c: -counts[c.tag]):
        vp = c.base_voice_profile
        table.add_row(c.canonical_name, vp.gender or "?", str(vp.age_estimate or vp.age_range or "?"),
                      vp.accent or "?", str(counts[c.tag]))
    console.print(table)
    need = len(want) * CREDITS_PER_VOICE
    try:
        left = credits_left(os.getenv("ELEVENLABS_API_KEY"))
    except Exception:
        left = None
    have = f", {left:,} credits left" if left is not None else ""
    console.print(f"{len(want)} voice(s) to design, about {need:,} credits{have}. "
                  f"Already have a voice: {len(chars) - len(want) - len(skipped)}. "
                  f"Skipped (named under {min_mentions} times): {len(skipped)}"
                  + (f" ({', '.join(c.canonical_name for c in skipped[:8])}{'...' if len(skipped) > 8 else ''})" if skipped else ""))
    if preview or not want:
        console.print("[yellow]Preview only; nothing designed.[/yellow]" if preview else "[green]Nothing to design.[/green]")
        return
    if left is not None and need > left:
        console.print(f"[red]Not enough credits for all of them; raise --min-mentions or top up.[/red]")
        raise SystemExit(1)

    sources = {c.base_voice_profile.same_voice_as for c in want}
    batch = want + [c for c in chars if c.tag in sources and c not in want]
    with make_progress(console) as bar:
        t = bar.add_task("[cyan]Designing character voices with ElevenLabs...", total=None)
        VoiceDesigner(book, reuse_existing=True).design_cast(
            batch, log=lambda m: console.print(f"  [cyan]voice[/cyan] {m}"), story_text=cleaned_text, model_name=model,
            progress=updater(bar, t, "[cyan]Designing voices: "))
    with open(profiles_path, "w", encoding="utf-8") as f:
        for c in chars:
            f.write(c.model_dump_json() + "\n")
    console.print(f"[bold green]Designed {len(want)} voice(s).[/bold green] Render any part; these voices are reused.")
