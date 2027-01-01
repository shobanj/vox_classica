"""
A second reading of a freshly parsed script that checks only who speaks each line.

The parser tags as it splits, and slips: a letter's signature goes to the narrator, or two voices in a quick exchange
are swapped. Here a model sees the lines with their speakers and reports the wrong ones. It can only change who
speaks, never the words, and anything odd in its reply leaves the lines as the parser had them.
"""
import json
import re

from rich.console import Console

from src.llm import completion
from src.models.schemas import Character, ScriptNode

console = Console()

WINDOW = 40        # lines checked per call
CONTEXT = 8        # lines shown before and after them, not to be changed
NARRATOR = "NARRATOR"


def _roster(characters: list[Character]) -> str:
    rows = []
    for c in characters:
        vp = getattr(c, "base_voice_profile", None)
        about = ", ".join(x for x in (getattr(vp, "gender", ""), getattr(vp, "relationships", "")) if x and x != "unknown")
        also = f"; also called {', '.join(c.aliases[:5])}" if c.aliases else ""
        rows.append(f"  {c.tag} = {c.canonical_name}{also}{f' ({about})' if about else ''}")
    if not any(c.tag == NARRATOR for c in characters):
        rows.append(f"  {NARRATOR} = the narrator")
    return "\n".join(rows)


def _listing(nodes: list[ScriptNode], first: int, last: int) -> str:
    rows, paragraph = [], None
    for i in range(max(0, first - CONTEXT), min(len(nodes), last + CONTEXT)):
        node = nodes[i]
        if node.paragraph_index != paragraph:
            rows.append("")
            paragraph = node.paragraph_index
        mark = f"[{i}]" if first <= i < last else "[context]"
        rows.append(f"{mark} {node.speaker_tag}: {node.text}")
    return "\n".join(rows)


def _prompt(nodes, characters, first, last) -> str:
    return (
        "You check who speaks each line of a story that will be performed by a full cast.\n\n"
        f"CAST:\n{_roster(characters)}\n\n"
        "LINES (blank lines separate paragraphs; each line shows the speaker it was given):\n"
        f"{_listing(nodes, first, last)}\n\n"
        "Find the numbered lines whose speaker is wrong.\n"
        "- Spoken words belong to the person who says them, not the person spoken to or about. Use 'she said', who is "
        "answering whom, and how speakers take turns.\n"
        "- A letter, note, message or diary entry belongs to its writer: every line of it, including the greeting and "
        "the signature, even without quotation marks.\n"
        "- Narration stays NARRATOR, including 'he said' and descriptions of a person. A few quoted words inside a "
        "narrator's sentence may stay with it.\n"
        "- A remembered or imagined remark set apart as its own line belongs to whoever said it.\n"
        "- Use only tags from the cast. If the speaker is not in the cast, or you are not sure, leave the line.\n\n"
        "Reply with a JSON array only, no explanation and no markdown fences, one object per wrong line:\n"
        '[{"line": 12, "speaker_tag": "CHARACTER_2"}]\n'
        "Reply [] if every line is right."
    )


def _fixes(raw: str, first: int, last: int, tags: set) -> dict[int, str]:
    raw = re.sub(r"^```[a-z]*\n?", "", raw.strip())
    raw = re.sub(r"\n?```$", "", raw)
    out = {}
    for item in json.loads(raw):
        try:
            number, tag = int(item["line"]), item["speaker_tag"]
        except (KeyError, TypeError, ValueError):
            continue
        if first <= number < last and tag in tags:
            out[number] = tag
    return out


def check(nodes: list[ScriptNode], characters: list[Character], model: str, progress_callback=None) -> list[tuple]:
    """Correct the speakers in place. Returns (node, previous tag) for each line changed."""
    names = {c.tag: c.canonical_name for c in characters}
    tags = set(names) | {NARRATOR}
    changed = []
    total = (len(nodes) + WINDOW - 1) // WINDOW
    for number, first in enumerate(range(0, len(nodes), WINDOW)):
        last = min(first + WINDOW, len(nodes))
        if progress_callback:
            progress_callback(f"[cyan]Checking who speaks, lines {first + 1}–{last} of {len(nodes)}...[/cyan]",
                              number, total)
        try:
            response = completion(model=model, temperature=0.0,
                                  messages=[{"role": "user", "content": _prompt(nodes, characters, first, last)}])
            fixes = _fixes(response.choices[0].message.content, first, last, tags)
        except Exception as e:
            console.print(f"[yellow]Speakers not checked for lines {first + 1}–{last}: {type(e).__name__}: {e}[/yellow]")
            continue
        wrong = {i: tag for i, tag in fixes.items() if nodes[i].speaker_tag != tag}
        if len(wrong) > (last - first) // 2:          # a reply that rewrites most of a window has lost its place
            console.print(f"[yellow]Ignored an implausible check of lines {first + 1}–{last}[/yellow]")
            continue
        for i, tag in sorted(wrong.items()):
            node = nodes[i]
            changed.append((node, node.speaker_tag))
            node.speaker_tag, node.speaker_name = tag, names.get(tag, tag)
            node.node_type = "narration" if tag == NARRATOR else "dialogue"
    return changed
