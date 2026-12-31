"""
Splitting a long text into numbered parts of about a given audio length.

Estimated length is words / WORDS_PER_MIN (default 130: measured on this tool's output, narration-heavy text runs
about 160 words a minute and dialogue-heavy text about 115, because of pauses). Parts end at the best boundary available,
in order of preference: a chapter end, a section break (a line of '***' or similar, or a dated diary entry), a paragraph
break that is not inside a spoken exchange. Short chapters are packed together; long ones are cut into equal-length parts.

The cleaned text of each part is written to data/parts/<book>/part_NN.txt, with its first line set to
"Title, Part N, by Author". Part numbers are positional: part_01, part_02, ...
"""
import json
import math
import os
import re
from typing import Optional

from src.paths import DATA

WORDS_PER_MIN = float(os.getenv("WORDS_PER_MIN", "130"))
PARTS_DIR = f"{DATA}/parts"

_CHAPTER = re.compile(r"^\s*(chapter|book|part|act|canto)\s+[ivxlcdm\d]+\b.*$|^\s*[IVXLC]+\.\s*$", re.I)
_BREAK = re.compile(r"^\s*([*#~=_-]\s*){3,}\s*$")
_DATED = re.compile(r"^\s*\(?\d{1,2}\s+(january|february|march|april|may|june|july|august|september|october|november|"
                    r"december)\b|^\s*(january|february|march|april|may|june|july|august|september|october|november|"
                    r"december)\s+\d{1,2}\b", re.I)


def minutes_for(words: int) -> float:
    return words / WORDS_PER_MIN


def _words(lines: list[str]) -> int:
    return sum(len(l.split()) for l in lines)


def _cut_candidates(lines: list[str]) -> list[tuple[int, int]]:
    """(line index where a new block may start, preference: 0 chapter, 1 section break, 2 dated entry, 3 paragraph)."""
    out = []
    for i in range(1, len(lines)):
        if not lines[i].strip():
            continue
        prev_blank = not lines[i - 1].strip()
        if _CHAPTER.match(lines[i]) and prev_blank:
            out.append((i, 0))
        elif i >= 2 and _BREAK.match(lines[i - 1]) or (_BREAK.match(lines[i - 1]) and not lines[i].strip() == ""):
            out.append((i, 1))
        elif prev_blank and _DATED.match(lines[i]):
            out.append((i, 2))
        elif prev_blank:
            # inside an exchange: both neighbouring paragraphs are dialogue
            before = next((lines[j] for j in range(i - 1, -1, -1) if lines[j].strip()), "")
            if before.strip().startswith('"') and lines[i].strip().startswith('"'):
                continue
            out.append((i, 3))
    return out


def plan_parts(text: str, max_minutes: float) -> list[dict]:
    """A list of {n, start, end (line indexes, end exclusive), words, minutes, label}."""
    lines = text.split("\n")
    total = _words(lines)
    max_words = max(200, int(max_minutes * WORDS_PER_MIN))
    if max_minutes <= 0 or total <= max_words:
        return [_part(1, lines, 0, len(lines))]
    cands = _cut_candidates(lines)
    cum = [0]
    for l in lines:
        cum.append(cum[-1] + len(l.split()))
    n_parts = math.ceil(total / max_words)
    # chapter-level atoms first: cut at chapter starts; then cut chapters that are too long
    bounds = [0]
    start = 0
    while cum[len(lines)] - cum[start] > max_words:
        window_end = cum[start] + max_words
        n_left = math.ceil((total - cum[start]) / max_words)
        target = cum[start] + (total - cum[start]) / n_left              # equal-ish parts for the rest
        best = None
        for i, pref in cands:
            if i <= start or cum[i] - cum[start] > max_words:
                continue
            # score: distance from the target length, with a bonus for stronger boundaries
            score = abs(cum[i] - target) - (0, 400, 250, 0)[pref] * (1 if pref < 3 else 0)
            if cum[i] - cum[start] < 0.5 * max_words and pref != 0:
                continue                                                    # avoid tiny parts
            if best is None or score < best[0]:
                best = (score, i)
        if best is None:                                                    # no boundary: cut at the limit
            i = next((j for j in range(start + 1, len(lines)) if cum[j] >= window_end), len(lines) - 1)
        else:
            i = best[1]
        bounds.append(i)
        start = i
        if len(bounds) > 5000:
            break
    bounds.append(len(lines))
    return [_part(k + 1, lines, bounds[k], bounds[k + 1]) for k in range(len(bounds) - 1)]


def _part(n: int, lines: list[str], a: int, b: int) -> dict:
    chunk = lines[a:b]
    heads = [l.strip() for l in chunk if _CHAPTER.match(l)]
    label = heads[0] + (f" ... {heads[-1]}" if len(heads) > 1 else "") if heads else "(section of a chapter)"
    w = _words(chunk)
    return {"n": n, "start": a, "end": b, "words": w, "minutes": round(minutes_for(w), 1), "label": label}


def part_path(book: str, n: int) -> str:
    return os.path.join(PARTS_DIR, book, f"part_{n:02d}.txt")


def unit_name(book: str, n: Optional[int]) -> str:
    return book if not n else f"{book}_part_{n:02d}"


def title_and_author(first_line: str) -> tuple[str, str]:
    m = re.match(r"^(.*?),\s*by\s+(.+)$", first_line.strip(), re.I)
    return (m.group(1).strip(), m.group(2).strip()) if m else (first_line.strip(), "")


def write_parts(book: str, text: str, plan: list[dict]) -> None:
    """Write each part's text (first line "Title, Part N, by Author") and the plan, if anything changed."""
    lines = text.split("\n")
    first = next((l for l in lines if l.strip()), "")
    title, author = title_and_author(first)
    os.makedirs(os.path.join(PARTS_DIR, book), exist_ok=True)
    for p in plan:
        body = lines[p["start"]:p["end"]]
        if p["n"] == 1 and body and body[0].strip() == first.strip():
            body = body[1:]                                       # replace the original title line
        head = f"{title}, Part {p['n']}" + (f", by {author}" if author else "")
        out = (head + "\n\n" + "\n".join(body).strip() + "\n")
        path = part_path(book, p["n"])
        if not (os.path.exists(path) and open(path, encoding="utf-8").read() == out):
            with open(path, "w", encoding="utf-8") as f:
                f.write(out)
    with open(os.path.join(PARTS_DIR, book, "plan.json"), "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=2)


def summary(plan: list[dict]) -> str:
    rows = ["part  words   ~min  starts at"]
    for p in plan:
        rows.append(f"{p['n']:>4}  {p['words']:>6}  {p['minutes']:>5}  {p['label'][:60]}")
    total = sum(p["words"] for p in plan)
    rows.append(f"total {total:>6}  {sum(p['minutes'] for p in plan):>5.0f}  (~{total * 6:,} speech characters)")
    return "\n".join(rows)
