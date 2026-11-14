"""
Decide who the narrator is: first- or third-person, and the gender / age / accent of the narrating voice.

One LLM call per story, from the opening of the text, any first-person passages and the cast roster.
First-person narrators are a character, so they get that character's profile and voice. Third-person
narrators are a storyteller outside the story: accent follows the setting and cast, age is a mature
storyteller (forties to fifties by default), and gender/age contrast with the main characters so the
narrator is easy to tell apart from them.
"""
import json
import re
from typing import Optional

from src.llm import completion
from src.models.schemas import Character, VoiceProfile

ACCENTS = ["american_neutral", "british_rp", "indian_english", "irish", "scottish", "welsh",
           "australian", "canadian", "new_zealand", "south_african", "german"]
AGES = ["young_adult (18-30)", "adult (31-55)", "mature_adult (40-55)", "elder (55+)"]
MARKER = "Narrator analysis:"   # stored in physical_voice_notes so we know the analysis has run


def _opening(text: str, n: int = 2500) -> str:
    return text[:n]


def _first_person_samples(text: str, limit: int = 6) -> list[str]:
    """Sentences outside quotation marks that use first-person pronouns."""
    narrative = re.sub(r"[\"“][^\"”]*[\"”]", " ", text)
    sents = re.split(r"(?<=[.!?])\s+", narrative)
    hits = [s.strip() for s in sents if re.search(r"\b(I|me|my|mine|we|our|us)\b", s) and 4 <= len(s.split()) <= 40]
    return hits[:limit]


def analyze_narrator(text: str, characters: list[Character], model_name: str) -> Optional[dict]:
    roster = "\n".join(
        f"- {c.tag}: {c.canonical_name} ({c.role or 'unknown role'}); "
        f"{c.base_voice_profile.gender}, {c.base_voice_profile.age_range}, accent {c.base_voice_profile.accent}"
        for c in characters if not (c.is_narrator or c.tag == "NARRATOR")
    )
    first_person = _first_person_samples(text)
    prompt = (
        "You are casting the NARRATOR of an audio drama made from the story below.\n\n"
        f"CAST:\n{roster}\n\n"
        f"OPENING OF THE STORY:\n{_opening(text)}\n\n"
        "NARRATION SENTENCES USING I/WE (outside dialogue):\n"
        + ("\n".join(f"- {s}" for s in first_person) if first_person else "(none found)") + "\n\n"
        "Decide:\n"
        '1. "person": "first" if the narration is told by an \'I\'/\'we\' who is part of the story, else "third".\n'
        '2. "matches_tag": for a first-person narrator, the CAST tag of that character if they are in the cast, '
        "otherwise null (an unnamed 'I' has no tag).\n"
        "3. The narrator's voice. If first person: the gender, age and accent of that narrating character. "
        "If third person: the narrator is a storyteller outside the story, so choose the voice using these rules:\n"
        f"   - accent: follow the story's setting and community, one of {ACCENTS}.\n"
        f"   - age: a mature, experienced storyteller by default, {AGES[2]}; use {AGES[3]} only for an old-fashioned "
        "fable or fairy-tale feel; avoid young voices. Choose one of " + str(AGES) + ".\n"
        "   - gender: choose what suits the tone, and where it is a free choice prefer the gender that CONTRASTS with "
        "most of the main characters so the narrator is easy to tell apart from them.\n"
        '4. "tone": 2-4 words describing the delivery (e.g. "warm, measured").\n'
        '5. "rationale": one sentence explaining the choice.\n\n'
        'Reply with one JSON object only, no markdown: {"person": "first|third", "matches_tag": null, '
        '"gender": "male|female", "age_range": "<one of the ages>", "accent": "<one of the accents>", '
        '"tone": "...", "rationale": "..."}'
    )
    try:
        resp = completion(model=model_name, messages=[{"role": "user", "content": prompt}], temperature=0.0)
        raw = resp.choices[0].message.content.strip()
        raw = re.sub(r"^```[a-z]*\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        data = json.loads(raw)
    except Exception as e:
        print(f"  [narrator] analysis failed, keeping the default narrator: {type(e).__name__}: {str(e)[:120]}")
        return None
    # validate against the vocabularies we can actually cast
    if data.get("gender") not in ("male", "female"):
        return None
    if data.get("age_range") not in AGES:
        data["age_range"] = AGES[2]
    if data.get("accent") not in ACCENTS:
        data["accent"] = "american_neutral"
    tags = {c.tag for c in characters}
    if data.get("person") != "first" or data.get("matches_tag") not in tags:
        data["matches_tag"] = None
    return data


def apply_narrator_profile(characters: list[Character], data: dict) -> Character:
    """Write the analysis into the narrator's VoiceProfile (creating the narrator if the cast has none)."""
    narrator = next((c for c in characters if c.is_narrator or c.tag == "NARRATOR"), None)
    if narrator is None:
        narrator = Character(tag="NARRATOR", canonical_name="NARRATOR", role="narrator", is_narrator=True,
                             base_voice_profile=VoiceProfile())
        characters.insert(0, narrator)
    vp = narrator.base_voice_profile
    vp.gender, vp.age_range, vp.accent = data["gender"], data["age_range"], data["accent"]
    vp.speech_style = "formal"
    vp.temperament = data.get("tone", "") or "calm"
    vp.same_voice_as = data.get("matches_tag") or ""
    vp.physical_voice_notes = f"{MARKER} {data.get('person', 'third')}-person. {data.get('rationale', '')}".strip()
    return narrator


def narrator_analyzed(characters: list[Character]) -> bool:
    n = next((c for c in characters if c.is_narrator or c.tag == "NARRATOR"), None)
    return bool(n and n.base_voice_profile.physical_voice_notes.startswith(MARKER))
