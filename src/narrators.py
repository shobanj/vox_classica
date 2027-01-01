"""
Narrators: who is "writing" each stretch of narration, for books made of journals, diaries and letters.

data/narrators/<book>.json lists the stretches found in the cleaned book text, one entry per heading such as
"DR. SEWARD'S DIARY" or "Letter, Lucy Westenra to Mina Murray". Each entry names the narrator who reads it:

    {"start_line": 2329, "heading": "Dr. Seward's Diary.", "kind": "diary", "writer": "Seward",
     "narrator": "Dr. John Seward", "source": "heading", "status": "proposed", "snippet": "..."}

`narrator` is a cast name, a cast tag (CHARACTER_4), or "default" (the book's NARRATOR). Detection is plain pattern
matching on the headings; names are matched to the cast, and anything unclear falls back to the default narrator.
Entries a person has marked "approved" are never overwritten by a later detection run. The script is never changed:
narration nodes are retagged in memory at render time, so editing the file only re-synthesizes the lines affected.
"""
import json
import os
import re

from src.paths import DATA

DIR = f"{DATA}/narrators"
DEFAULT = "default"
# kinds of document read by the default narrator rather than by the person who wrote them
DEFAULT_KINDS = {k.strip() for k in os.getenv("NARRATOR_DEFAULT_KINDS", "clipping").split(",") if k.strip()}

_TITLES = {"dr", "mr", "mrs", "miss", "ms", "hon", "honourable", "professor", "prof", "lord", "lady", "sir",
           "madam", "the", "of", "van"}
_CLIPPING = re.compile(r"^(cutting|extract|clipping)s?\b|^(the\s+)?(pall mall|westminster|dailygraph)\b", re.I)
_OWNED = re.compile(r"^(?P<w>[A-Z][\w.'’ ]{2,40}?)['’]s\s+(?P<k>journal|diary|log|notes|memorandum|record)\b(?P<rest>.*)$",
                    re.I)
_DOC = re.compile(r"^(?P<k>letter|telegram|cable|note|memorandum|mem\.?)\b[,.:]?\s*(?P<rest>.*)$", re.I)
_BY = re.compile(r"^(?:from|left by|by)\s+", re.I)
_TAIL_OK = re.compile(r"^[\s.,:;()\-–—\w]{0,32}$")


def path_for(book: str) -> str:
    return os.path.join(DIR, f"{book}.json")


def load(book: str) -> list[dict]:
    p = path_for(book)
    if not os.path.exists(p):
        return []
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f).get("entries", [])
    except Exception:
        return []


def save(book: str, entries: list[dict]) -> None:
    os.makedirs(DIR, exist_ok=True)
    with open(path_for(book), "w", encoding="utf-8") as f:
        json.dump({"entries": entries}, f, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------- detection

def _namelike(w: str) -> bool:
    """A person's name: a few capitalised words (titles and initials allowed), not a scrap of a sentence."""
    words = w.replace(".", " ").split()
    return (1 <= len(words) <= 5 and
            all(x[0].isupper() or x.lower() in ("van", "von", "de", "of", "the") for x in words))


def _heading(line: str):
    """(kind, writer) if the line is a document heading, else None. writer '' = nobody in particular."""
    s = line.strip()
    if not s or len(s) > 80 or s[0].islower():     # "cutting her out of her life": the middle of a sentence
        return None
    m = _OWNED.match(s)
    if m and _TAIL_OK.match(m.group("rest")) and _namelike(m.group("w")):
        return m.group("k").lower(), m.group("w").strip()
    m = _DOC.match(s)
    if m:
        k = m.group("k").lower().rstrip(".")
        rest = m.group("rest").strip(" ,.:")
        # a heading, not a sentence that happens to begin "Letter..." or "Note...": letters and telegrams
        # name both ends ("X to Y"), memoranda say who wrote them ("left by X")
        if k in ("memorandum", "mem"):
            ok = bool(re.match(r"(left\s+)?by\b", rest, re.I))
        else:
            ok = bool(re.search(r"\bto\b", rest)) and (s[len(m.group("k"))] in ",.:" or
                                                         rest.lower().startswith("from"))
        rest = _BY.sub("", rest)
        writer = re.split(r",|\s+to\s+", rest, maxsplit=1)[0].strip(" .")
        if ok and _namelike(writer):
            return ("memorandum" if k == "mem" else k), writer
        return None
    if _CLIPPING.match(s):
        return "clipping", ""
    return None


def detect(book_text: str) -> list[dict]:
    entries, offset = [], 0
    lines = book_text.split("\n")
    for i, line in enumerate(lines):
        h = _heading(line)
        # a heading opens a paragraph; a line that only wraps on from the one above is prose
        if h and (i == 0 or not lines[i - 1].strip()):
            kind, writer = h
            snippet = " ".join(" ".join(lines[i + 1:i + 4]).split())[:80]
            entries.append({"start_line": i + 1, "heading": line.strip(), "kind": kind, "writer": writer,
                            "narrator": DEFAULT, "source": "heading", "status": "proposed", "snippet": snippet})
    return entries


def _tokens(name: str) -> set[str]:
    return {t for t in re.findall(r"[a-z]+", name.lower()) if t not in _TITLES and len(t) > 1}


def match_cast(writer: str, characters: list) -> str | None:
    """Canonical name of the one cast member this writer is, or None if none or several fit equally."""
    w = _tokens(writer)
    if not w:
        return None
    female = bool(re.match(r"(mrs|miss|ms|lady|madam)\b", writer.strip().lower()))
    best, best_score, tied = None, 0, False
    for c in characters:
        if female and c.base_voice_profile.gender == "male":
            continue
        names = [c.canonical_name] + [a for a in c.aliases if len(a) > 3]
        score = max((len(w & _tokens(n)) for n in names), default=0)
        # an alias counts for less than the canonical name
        if score and len(w & _tokens(c.canonical_name)) < score:
            score -= 0.5
        if score > best_score:
            best, best_score, tied = c, score, False
        elif score == best_score and score > 0:
            tied = True
    return None if tied or best is None else best.canonical_name


def refresh(book: str, book_text: str, characters: list) -> tuple[list[dict], list[str]]:
    """Detect, keep approved entries, match writers to the cast. Writes the file only if it changed.
    Returns (entries, notes about what fell back to the default narrator)."""
    detected = detect(book_text)
    if not detected:
        if load(book):               # stretches found earlier that are not headings after all
            save(book, [])
        return [], []
    old = {(e["start_line"], e["heading"]): e for e in load(book)}
    entries, notes = [], []
    for e in detected:
        prior = old.get((e["start_line"], e["heading"]))
        if prior and prior.get("status") == "approved":
            entries.append(prior)
            continue
        if e["kind"] in DEFAULT_KINDS or not e["writer"]:
            e["narrator"], why = DEFAULT, f"{e['kind']}"
        else:
            name = match_cast(e["writer"], characters)
            e["narrator"] = name or DEFAULT
            why = None if name else f"no single cast match for '{e['writer']}'"
        if e["narrator"] == DEFAULT and why:
            notes.append(f"line {e['start_line']} {e['heading'][:40]!r}: {why}")
        entries.append(e)
    new_json = json.dumps({"entries": entries}, indent=2, ensure_ascii=False)
    p = path_for(book)
    if not os.path.exists(p) or open(p, encoding="utf-8").read() != new_json:
        save(book, entries)
    return entries, notes


# ---------------------------------------------------------------- applying

def resolve(value: str, characters: list) -> str:
    """Cast tag for a narrator value (name, tag, or 'default'); the book's NARRATOR if it can't be resolved."""
    v = (value or "").strip()
    if not v or v.lower() == DEFAULT:
        return "NARRATOR"
    for c in characters:
        if c.tag == v:
            return c.tag
    low = v.lower()
    named = [c for c in characters if c.canonical_name.lower() == low]
    if len(named) == 1:
        return named[0].tag
    name = match_cast(v, characters)
    if name:
        return next(c.tag for c in characters if c.canonical_name == name)
    return "NARRATOR"


def _collapse(text: str) -> tuple[str, list[int]]:
    """Whitespace-collapsed text plus, for each character, its offset in the original."""
    out, idx, prev_space = [], [], False
    for i, ch in enumerate(text):
        if ch.isspace():
            if prev_space:
                continue
            ch, prev_space = " ", True
        else:
            prev_space = False
        out.append(ch)
        idx.append(i)
    return "".join(out), idx


def retag(nodes: list, entries: list[dict], book_text: str, part_text: str, characters: list) -> dict[str, int]:
    """Give narration nodes the tag of the narrator for the stretch they sit in. Returns {tag: nodes retagged}."""
    if not entries:
        return {}
    starts = [0]
    for ln in book_text.split("\n"):
        starts.append(starts[-1] + len(ln) + 1)
    bounds = sorted((starts[min(e["start_line"] - 1, len(starts) - 1)], resolve(e["narrator"], characters),
                     e["heading"]) for e in entries)

    bnorm, bmap = _collapse(book_text)
    pnorm, pmap = _collapse(part_text)
    # where this part sits in the book (parts begin with a "Title, Part N, by Author" line the book lacks)
    body = part_text.split("\n", 1)[1] if part_text.split("\n", 1)[0].count(",") >= 2 and "\n" in part_text else part_text
    probe = " ".join(body.split())[:200]
    at = bnorm.find(probe) if probe else -1
    if at < 0:
        return {}
    part_shift = bmap[at] - (pmap[pnorm.find(probe)] if pnorm.find(probe) >= 0 else 0)

    names = {c.tag: c.canonical_name for c in characters}
    by_tag: dict[str, int] = {}
    cursor, current = 0, "NARRATOR"
    j = 0
    for n in nodes:
        key = " ".join(n.text.split())[:50]
        pos = pnorm.find(key, cursor) if key else -1
        if pos >= 0:
            cursor = pos
            off = pmap[pos] + part_shift
            while j < len(bounds) and bounds[j][0] <= off:
                current = bounds[j][1]
                j += 1
            if j == 0:
                current = "NARRATOR"
        is_heading = _heading(n.text.strip().split("\n", 1)[0]) is not None     # "Letter, X to Y": announced, not performed
        if n.node_type == "narration" and n.speaker_tag == "NARRATOR" and current != "NARRATOR" and not is_heading:
            n.speaker_tag, n.speaker_name = current, names.get(current, current)
            by_tag[current] = by_tag.get(current, 0) + 1
    return by_tag


def performed_indices(nodes: list, entries: list[dict], book_text: str, part_text: str, characters: list) -> set[int]:
    """node_index of narration that someone other than the book's narrator reads: a letter, a diary entry.
    The script itself is not changed (the nodes are copied before they are retagged)."""
    if not entries:                    # a book with no journal or letter headings: nothing is performed
        return set()
    copies = [n.model_copy() for n in nodes]
    retag(copies, entries, book_text, part_text, characters)
    return {n.node_index for n in copies if n.node_type == "narration" and n.speaker_tag != "NARRATOR"}


def status_line(entries: list[dict], notes: list[str] | None = None) -> str:
    who = {}
    for e in entries:
        who[e["narrator"]] = who.get(e["narrator"], 0) + 1
    parts = ", ".join(f"{k} x{v}" for k, v in sorted(who.items(), key=lambda kv: -kv[1]))
    approved = sum(1 for e in entries if e.get("status") == "approved")
    return f"{len(entries)} stretches ({approved} approved): {parts}"
