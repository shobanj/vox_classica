"""
Fill in what the text does not say about the characters who speak in a part: gender, age and accent that profiling left
as "unknown", inferred from the character's role, the setting and the lines they speak.

Only empty or unknown fields are touched; anything the text states is kept. Each filled-in profile records what was
inferred and why in VoiceProfile.inferred, so a person can review and correct it (edit the profiles file; a value set
by hand is never replaced). Runs in Phase 4, before voice design, for the speaking characters only.
"""
import json
import re
from collections import Counter
from typing import Callable, Optional

from src.extractors.character_extractor import age_range_for
from src.llm import completion

BATCH = 10
LINES_PER_CHARACTER = 4
UNKNOWN = ("", "unknown", "none")


def _missing(c) -> list[str]:
    vp = c.base_voice_profile
    out = []
    if (vp.gender or "").lower() not in ("male", "female"):
        out.append("gender")
    if not vp.age_estimate and (vp.age_range or "").lower() in UNKNOWN:
        out.append("age")
    if (vp.accent or "").lower() in UNKNOWN:
        out.append("accent")
    return out


def needs_filling(characters: list) -> list:
    return [c for c in characters if not (c.is_narrator or c.tag == "NARRATOR") and _missing(c)]


def _json(raw: str):
    raw = re.sub(r"^```[a-z]*\s*", "", raw.strip())
    raw = re.sub(r"\s*```$", "", raw)
    return json.loads(raw)


def _lines_of(tag: str, nodes) -> list[str]:
    spoken = [" ".join(n.text.split())[:160] for n in nodes if n.speaker_tag == tag and n.node_type == "dialogue"]
    return spoken[:LINES_PER_CHARACTER]


def _prompt(batch: list, nodes, setting: str, known_accents: list[str], title: str) -> str:
    cards = []
    for c in batch:
        vp = c.base_voice_profile
        lines = _lines_of(c.tag, nodes)
        cards.append(
            f"- {c.tag}: {c.canonical_name}; role: {c.role or 'unknown'}; aliases: {', '.join(c.aliases[:4]) or 'none'}; "
            f"notes: {(vp.physical_voice_notes or '')[:140] or 'none'}; relationships: {vp.relationships or 'none'}\n"
            f"  known: gender={vp.gender}, age={vp.age_estimate or vp.age_range or 'unknown'}, accent={vp.accent or 'unknown'}\n"
            f"  missing: {', '.join(_missing(c))}\n"
            f"  lines: {' | '.join(lines) if lines else '(none in this part)'}")
    return (
        f"You are casting voices for an audio drama of \"{title}\".\n\n"
        f"SETTING (the opening of this part of the story):\n{setting}\n\n"
        "For each character below, decide ONLY the fields listed as missing. Rules:\n"
        "- Use evidence: the character's role or trade, where they live and work in the story, titles and pronouns used "
        "about them, their words. Prefer what the story and its period make likely over guesswork.\n"
        "- accent: use a short lowercase_snake name of the accent a person in that place, class and trade would have "
        "when speaking English, for example "
        + ", ".join(known_accents[:14] or ["british_rp", "cockney", "yorkshire", "american_neutral"]) + ". "
        "Local people in a place speak with its local accent; foreign visitors and crew speak English with their own "
        "language's accent. Do not infer an accent from a surname alone; with no evidence, use the plain accent of the setting.\n"
        "- age: whole years. With no evidence, choose a plausible age for the role (most speakers are 30 to 50).\n"
        "- gender: male or female, from titles, pronouns and role; when nothing says, choose the more likely for the role.\n"
        '- basis: five words or fewer on what you relied on, e.g. "Whitby coastguard, local".\n\n'
        "CHARACTERS:\n" + "\n".join(cards) + "\n\n"
        'Reply with a JSON array only, no markdown: [{"tag": "...", "gender": "male|female", "age": 40, '
        '"accent": "...", "basis": "..."}] (include only the fields that were missing, plus tag and basis).')


def _ask(model: str, prompt: str) -> Optional[list]:
    for _ in range(3):
        try:
            r = completion(model=model, messages=[{"role": "user", "content": prompt}], temperature=0.0, fast=True)
            data = _json(r.choices[0].message.content)
            if isinstance(data, list):
                return data
        except Exception:
            continue
    return None


def fill(characters: list, nodes, model: str, setting: str, title: str = "",
         log: Optional[Callable[[str], None]] = None, progress: Optional[Callable[..., None]] = None) -> list:
    """Infer missing gender, age and accent for the speaking characters. Returns the characters that were changed."""
    todo = needs_filling(characters)
    if not todo:
        return []
    known = [a for a, _ in Counter((c.base_voice_profile.accent or "").lower() for c in characters
                                   if (c.base_voice_profile.accent or "").lower() not in UNKNOWN).most_common(14)]
    by_tag = {c.tag: c for c in todo}
    changed = []
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        if progress:
            progress(f"{min(i + BATCH, len(todo))} of {len(todo)} speakers", i, len(todo))
        answers = _ask(model, _prompt(batch, nodes, setting, known, title))
        if answers is None:
            if log:
                log(f"could not infer details for {', '.join(c.canonical_name for c in batch)}; leaving them unknown")
            continue
        for a in answers:
            c = by_tag.get(a.get("tag"))
            if not c:
                continue
            vp, need, did = c.base_voice_profile, _missing(c), []
            g = str(a.get("gender", "")).lower()
            if "gender" in need and g in ("male", "female"):
                vp.gender = g
                did.append("gender")
            try:
                age = int(a.get("age", 0))
            except (TypeError, ValueError):
                age = 0
            if "age" in need and 1 <= age <= 100:
                vp.age_estimate, vp.age_range = age, age_range_for(age)
                vp.age_basis = f"inferred: {a.get('basis', '')}".strip()
                did.append("age")
            acc = re.sub(r"[^a-z_]", "", str(a.get("accent", "")).lower().replace(" ", "_"))
            if "accent" in need and acc and acc not in UNKNOWN:
                vp.accent = acc
                did.append("accent")
            if did:
                vp.inferred = f"{', '.join(did)}: {a.get('basis', '')}".strip(" :")
                changed.append(c)
                if log:
                    log(f"{c.canonical_name}: {vp.gender}, {vp.age_estimate or vp.age_range}, {vp.accent} "
                        f"(inferred {', '.join(did)}: {a.get('basis', '')})")
    return changed
