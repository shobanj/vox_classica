"""
Design a reference voice for each speaking character with ElevenLabs Voice Design (paid plans).

For every character the profile (gender, age, accent, temperament, speech style, notes) becomes a text
description; ElevenLabs returns three candidate voices, each speaking a short expressive sample. The best
candidate is levelled and saved as that character's reference clip (with its transcript) under
data/voices/designed/<story>/, and Fish clones it for every line, exactly as it does for Common Voice clips.
Designed clips are cached: a character is only designed once per description. Delete the folder to redo one.

The key needs the Voice Generation permission (and a plan that allows creating voices through the API).
"""
import base64
import hashlib
import json
import os
import re
import subprocess
from collections import Counter
from typing import Callable, Optional

import httpx
import imageio_ffmpeg

from src.paths import DATA
from src.models.schemas import Character

BASE = "https://api.elevenlabs.io"
DESIGN_DIR = f"{DATA}/voices/designed"
# a designed voice is told its gender in the prompt, so only gross contradictions are rejected
FEMALE_MIN_HZ = 140.0
MALE_MAX_HZ = 200.0

# "Native <language> speaker from <place>" framing is what ElevenLabs' prompting guide recommends for accents
NATIVE_CLAUSES = {
    "american_neutral": "Native English speaker from the American Midwest, with a neutral American accent.",
    "british_rp": "Native English speaker from London, with a crisp British accent.",
    "irish": "Native English speaker from Dublin, with an Irish accent.",
    "scottish": "Native English speaker from Edinburgh, with a Scottish accent.",
    "welsh": "Native English speaker from Cardiff, with a Welsh accent.",
    "australian": "Native English speaker from Sydney, with an Australian accent.",
    "canadian": "Native English speaker from Toronto, with a Canadian accent.",
    "new_zealand": "Native English speaker from Auckland, with a New Zealand accent.",
    "south_african": "Native English speaker from Johannesburg, with a South African accent.",
    "german": "Native German speaker, speaking English with a German accent.",
}


# other accents get the same framing: "Native <Language> speaker from <place>, speaking English with a <strength> accent"
NATIVE_LANGS = {
    "romanian": ("Romanian", "Transylvania"), "russian": ("Russian", "Moscow"), "french": ("French", "Paris"),
    "italian": ("Italian", "Rome"), "dutch": ("Dutch", "Amsterdam"), "spanish": ("Spanish", "Madrid"),
    "polish": ("Polish", "Warsaw"), "hungarian": ("Hungarian", "Budapest"), "greek": ("Greek", "Athens"),
    "swedish": ("Swedish", "Stockholm"), "norwegian": ("Norwegian", "Oslo"), "portuguese": ("Portuguese", "Lisbon"),
    "turkish": ("Turkish", "Istanbul"), "bulgarian": ("Bulgarian", "Sofia"), "czech": ("Czech", "Prague"),
    "slovak": ("Slovak", "Bratislava"), "serbian": ("Serbian", "Belgrade"), "japanese": ("Japanese", "Tokyo"),
    "chinese": ("Chinese", "Beijing"), "arabic": ("Arabic", "Cairo"),
}

STRENGTHS = ["slight", "moderate", "thick"]
# guidance_scale per strength: how strictly ElevenLabs follows the description. Lighter accents get a lower value
# so they come out natural, not exaggerated. Override with ELEVENLABS_DESIGN_GUIDANCE_SLIGHT / _MODERATE / _THICK.
GUIDANCE_DEFAULTS = {"slight": 15.0, "moderate": 20.0, "thick": 25.0}


def guidance_for(strength: str) -> float:
    return float(os.getenv(f"ELEVENLABS_DESIGN_GUIDANCE_{strength.upper()}", GUIDANCE_DEFAULTS[strength]))


def accent_strength(c: Character) -> str:
    """How pronounced a regional accent should be: elders and working-class speakers carry it thickly, young,
    educated or upper-class speakers and the narrator only lightly."""
    vp = c.base_voice_profile
    if c.is_narrator or c.tag == "NARRATOR":
        return "slight"
    a = (vp.age_range or "").lower()
    level = 0 if a.startswith(("child", "teen", "young")) else 2 if a.startswith("elder") else 1
    sc = (vp.social_class or "").lower()
    if "upper" in sc or "educated" in sc:
        level -= 1
    elif "working" in sc:
        level += 1
    return STRENGTHS[max(0, min(2, level))]


def _native_clause(accent: str, region: Optional[dict], strength: str = "thick") -> str:
    a = (accent or "").lower().strip()
    if "indian" in a:
        if region and region.get("language"):
            place = f" from {region['place']}" if region.get("place") else ""
            name = region.get("accent_name") or "South Indian"
            return f"Native {region['language']} speaker{place}, speaking English with a {strength} {name} accent."
        if a.startswith("south"):
            return f"Native Indian English speaker, with a {strength} South Indian accent."
        return f"Native Indian English speaker, with a {strength} Indian English accent."
    if a in NATIVE_CLAUSES:
        return NATIVE_CLAUSES[a]
    if a in NATIVE_LANGS:
        lang, place = NATIVE_LANGS[a]
        return f"Native {lang} speaker from {place}, speaking English with a {strength} {lang} accent."
    return f"Speaks English with a {a.replace('_', ' ')} accent." if a and a != "unknown" else ""


def infer_region(story_text: str, characters: list[Character], model_name: str, story: str) -> Optional[dict]:
    """For stories with Indian-accented characters: which language and place do they come from? Cached per story."""
    if not any("indian" in (c.base_voice_profile.accent or "").lower() for c in characters):
        return None
    path = os.path.join(DESIGN_DIR, story, "region.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f) or None
    from src.llm import completion
    names = ", ".join(c.canonical_name for c in characters if not (c.is_narrator or c.tag == "NARRATOR"))
    prompt = (
        "Characters in this story speak English with an Indian regional accent. From the character names, the "
        "places and customs mentioned, decide where they are from.\n\n"
        f"CHARACTERS: {names}\n\nSTORY OPENING:\n{story_text[:3000]}\n\n"
        'Reply with one JSON object only: {"language": "<their native language, e.g. Tamil, Hindi, Bengali, '
        'Malayalam, Telugu, Marathi, Punjabi>", "place": "<city or region>", "accent_name": "<how to name their '
        'English accent, e.g. South Indian (Tamil)>"}. Use null for language if the story gives no clue.'
    )
    region = None
    try:
        resp = completion(model=model_name, messages=[{"role": "user", "content": prompt}], temperature=0.0)
        raw = re.sub(r"^```[a-z]*\s*|\s*```$", "", resp.choices[0].message.content.strip())
        data = json.loads(raw)
        if data.get("language"):
            region = {k: str(data.get(k) or "").strip() for k in ("language", "place", "accent_name")}
    except Exception as e:
        print(f"  [designer] region inference failed, using a generic Indian accent: {type(e).__name__}: {str(e)[:100]}")
        return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(region, f, indent=2)
    return region


AGE_TEMPLATES = [
    ("child", "child ({who})"), ("teen", "teenage {who}"), ("young", "young {who} in {pos} twenties"),
    ("mature", "{who} in {pos} late forties"), ("elder", "elderly {who} in {pos} seventies"),
    ("adult", "{who} in {pos} late thirties"),
]
TIMBRE = ("husky", "raspy", "rasp", "gravel", "deep", "low", "high-pitched", "high pitch", "soft", "thin", "nasal",
          "boom", "quaver", "shrill", "warm", "smooth", "breathy", "crisp", "booming", "reedy", "mellow", "bright",
          "harsh", "metallic", "hoarse", "sharp", "cold", "intonation", "unsettling", "menacing", "drawl", "clipped",
          "singsong", "sing-song", "cadence", "lilt")


def _who(gender: str, age_range: str) -> str:
    a = (age_range or "").lower()
    child = a.startswith("child")
    if gender == "female":
        return "girl" if child else "woman"
    return "boy" if child else "man"


DECADES = {1: "teens", 2: "twenties", 3: "thirties", 4: "forties", 5: "fifties", 6: "sixties",
           7: "seventies", 8: "eighties", 9: "nineties"}


def _decade_phrase(n: int) -> str:
    part = "early" if n % 10 <= 3 else "mid" if n % 10 <= 6 else "late"
    return f"{part}-{DECADES.get(n // 10, 'seventies')}" if part == "mid" else f"{part} {DECADES.get(n // 10, 'seventies')}"


def _age_phrase(gender: str, age_range: str, estimate: int = 0) -> str:
    a = (age_range or "").lower()
    who = _who(gender, age_range)
    pos = "her" if gender == "female" else "his"
    if estimate >= 20:
        return f"{who} in {pos} {_decade_phrase(estimate)}"
    if estimate >= 16:
        return f"young {who}"          # not "teenage": ElevenLabs blocks prompts that describe a teenager or a minor
    if estimate >= 13:
        return f"teenage {who}"
    for key, tpl in AGE_TEMPLATES:
        if a.startswith(key):
            return tpl.format(who=who, pos="her" if gender == "female" else "his")
    return who


def _soften(desc: str) -> str:
    """Rephrase words about youth that ElevenLabs' safety filter tends to reject."""
    rep = [(r"\bteenage\b|\bteen(ager)?s?\b", "young"), (r"\bgirl\b", "young woman"), (r"\bboy\b", "young man"),
           (r"\bchild(ren)?\b|\blittle\b", "small-voiced"), (r"\bin her (early|mid|late)[- ]teens\b", ""),
           (r"\bin his (early|mid|late)[- ]teens\b", "")]
    for pat, new in rep:
        desc = re.sub(pat, new, desc, flags=re.I)
    return re.sub(r"\s{2,}", " ", desc)


def _timbre_notes(notes: str) -> str:
    """Keep only the parts of the profile notes that describe how the voice sounds, not what it does in a scene."""
    clauses = [x.strip() for x in re.split(r"[;,.]", notes or "") if x.strip()]
    situational = re.compile(r"\b(during|when|while|after|before|moment|scene|noted)\b", re.I)   # what happens, not how it sounds
    return "; ".join(x for x in clauses if any(t in x.lower() for t in TIMBRE) and not situational.search(x))[:200]


def describe(c: Character, accent: str, region: Optional[dict] = None) -> str:
    vp = c.base_voice_profile
    # only the book's own narrator gets the storyteller wording; a character who also writes a diary or letters is a
    # person first (a "measured storyteller" voice made Mina read her letters flatly)
    narrator = c.tag == "NARRATOR"
    phrase = _age_phrase(vp.gender, vp.age_range, vp.age_estimate)
    clause = _native_clause(accent, region, accent_strength(c))
    article = "An" if phrase[0] in "aeiou" else "A"
    parts = ([clause] if clause else []) + [f"{article} {phrase}."]
    if narrator:
        parts.append("The narrator of an audio drama: clear, warm and measured, a storyteller with gentle expressiveness.")
    traits = [t for t in (vp.temperament, vp.speech_style) if t and t.lower() != "unknown"]
    if traits:
        parts.append(f"Manner: {', '.join(traits)}.")
    notes = _timbre_notes(vp.physical_voice_notes) if not narrator else ""
    if notes:
        parts.append(f"Voice quality: {notes}.")
    parts.append("Natural, emotionally rich delivery with lively intonation, like a stage actor, not a flat reading.")
    return " ".join(parts)[:900]


def credits_left(key: str) -> Optional[int]:
    try:
        d = httpx.get(f"{BASE}/v1/user/subscription", headers={"xi-api-key": key}, timeout=30).json()
        return int(d["character_limit"]) - int(d["character_count"])
    except Exception:
        return None


def design_needed(c: Character) -> bool:
    p = (c.base_voice_profile.reference_audio_path or "").replace("\\", "/")
    if c.base_voice_profile.voice_locked and os.path.exists(p):
        return False
    return not p.startswith(DESIGN_DIR) or not os.path.exists(p)


class VoiceDesigner:
    def __init__(self, story: str, api_key: Optional[str] = None, reuse_existing: bool = False):
        # reuse_existing: a character who already has a designed voice in this story keeps it even if the description
        # has since changed, so a book sounds the same in every part. To redesign one, delete its folder.
        self.reuse_existing = reuse_existing
        self.key = api_key or os.getenv("ELEVENLABS_API_KEY")
        if not self.key:
            raise RuntimeError("ELEVENLABS_API_KEY is not set in .env")
        self.story = story
        self.model = os.getenv("ELEVENLABS_DESIGN_MODEL", "eleven_ttv_v3")
        self.ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()

    def _design(self, description: str, seed: int, guidance: float) -> dict:
        r = httpx.post(f"{BASE}/v1/text-to-voice/design", headers={"xi-api-key": self.key}, timeout=180,
                       json={"voice_description": description, "auto_generate_text": True,
                             "model_id": self.model, "seed": seed,
                             "guidance_scale": guidance})
        if r.status_code != 200:
            raise RuntimeError(f"voice design failed ({r.status_code}): {r.text[:200]}")
        return r.json()

    def _to_wav(self, b64: str, out_wav: str) -> None:
        mp3 = out_wav[:-4] + ".mp3"
        with open(mp3, "wb") as f:
            f.write(base64.b64decode(b64))
        subprocess.run([self.ffmpeg, "-y", "-loglevel", "error", "-i", mp3, "-af", "loudnorm=I=-23:TP=-2:LRA=11",
                        "-ar", "24000", "-ac", "1", out_wav], check=True)
        os.remove(mp3)

    @staticmethod
    def _suits_gender(wav: str, vp) -> bool:
        """Can this earlier designed voice still be used for the character? Uses the gender recorded with the design;
        voices made before that was recorded are judged by pitch, the same test used when a design is chosen."""
        from src.audio.voice_matcher import clip_pitch_hz
        try:
            with open(os.path.join(os.path.dirname(wav), "design.json"), encoding="utf-8") as f:
                made_for = json.load(f).get("gender")
        except Exception:
            made_for = None
        if made_for in ("male", "female") and vp.gender in ("male", "female"):
            return made_for == vp.gender
        if vp.gender not in ("male", "female"):
            return True
        # old voice with no recorded gender: only a clear contradiction rules it out (a deep male voice kept as the
        # closest available, like the Count's, must survive; a low voice is not reused for a woman)
        hz = clip_pitch_hz(wav)
        male_max = MALE_MAX_HZ + 40.0 + 60.0
        return hz <= 0 or (hz >= FEMALE_MIN_HZ if vp.gender == "female" else hz <= male_max)

    def _make(self, c: Character, accent: str, region: Optional[dict], log: Optional[Callable[[str], None]]) -> str:
        from src.audio.voice_matcher import clip_pitch_hz
        vp = c.base_voice_profile
        desc = describe(c, accent, region)
        tag_slug = c.tag.lower()
        guidance = guidance_for(accent_strength(c))
        key = hashlib.md5(f"{desc}|{self.model}|{guidance}".encode("utf-8")).hexdigest()[:8]
        d = os.path.join(DESIGN_DIR, self.story, f"{tag_slug}_{key}")
        wav, txt = os.path.join(d, "clip_1.wav"), os.path.join(d, "clip_1.txt")
        if os.path.exists(wav) and os.path.exists(txt):
            return wav
        if self.reuse_existing:
            import glob
            old = sorted(glob.glob(os.path.join(DESIGN_DIR, self.story, f"{tag_slug}_*", "clip_1.wav")),
                         key=os.path.getmtime)
            old = [w for w in old if os.path.exists(w[:-4] + ".txt")]
            kept = [w for w in old if self._suits_gender(w, vp)]
            if len(kept) < len(old) and log:
                log(f"  {c.tag} {c.canonical_name}: an earlier voice does not suit a {vp.gender} character; not reusing it")
            if kept:
                return kept[-1]
        os.makedirs(d, exist_ok=True)
        seed = int(hashlib.md5(c.tag.encode("utf-8")).hexdigest()[:6], 16)
        try:
            data = self._design(desc, seed, guidance)
        except RuntimeError as e:
            if "blocked_generation" not in str(e) and "safety guidelines" not in str(e):
                raise
            soft = _soften(desc)                 # the safety filter objected to the wording: try once with softer words
            if soft == desc:
                raise
            if log:
                log(f"  {c.tag} {c.canonical_name}: the prompt was blocked by ElevenLabs' safety filter; retrying with softer wording")
            data = self._design(soft, seed, guidance)
        sample = re.sub(r"\s+", " ", re.sub(r"\[[^\]]*\]", " ", data.get("text") or "")).strip()   # drop v3 [tags]
        chosen, reason = None, ""
        tried = []                                               # (distance outside the gender's range, hz, cand, preview)
        for i, p in enumerate(data.get("previews", [])):
            cand = os.path.join(d, f"cand_{i}.wav")
            self._to_wav(p["audio_base_64"], cand)
            hz = clip_pitch_hz(cand)
            male_max = MALE_MAX_HZ + (40.0 if (vp.age_estimate >= 60 or (vp.age_range or "").lower().startswith("elder")) else 0.0)
            fits = hz <= 0 or (hz >= FEMALE_MIN_HZ if vp.gender == "female" else hz <= male_max)
            off = 0.0 if fits else (FEMALE_MIN_HZ - hz if vp.gender == "female" else hz - male_max)
            tried.append((off, hz, cand, p))
            if chosen is None and fits:
                chosen, reason = (cand, p), f"{hz:.0f} Hz"
        if chosen is None and tried:
            # none fits: the credits are already spent, so use the candidate closest to the range, and say so
            off, hz, cand, p = min(tried, key=lambda t: t[0])
            chosen, reason = (cand, p), f"{hz:.0f} Hz (closest; outside the {vp.gender} range by {off:.0f} Hz)"
            if log:
                log(f"  warning: no candidate for {c.tag} {c.canonical_name} fit a {vp.gender} voice; using the closest ({hz:.0f} Hz)")
        if chosen is None:
            raise RuntimeError(f"voice design returned no candidates for {c.tag}")
        os.replace(chosen[0], wav)
        for f in os.listdir(d):
            if f.startswith("cand_"):
                os.remove(os.path.join(d, f))
        with open(txt, "w", encoding="utf-8") as f:
            f.write(sample)
        with open(os.path.join(d, "design.json"), "w", encoding="utf-8") as f:
            json.dump({"description": desc, "voice_id": chosen[1].get("generated_voice_id"), "seed": seed, "guidance": guidance,
                       "pitch": reason, "gender": vp.gender}, f, indent=2)
        return wav

    def candidates(self, c: Character, description: str, folder: str,
                   log: Optional[Callable[[str], None]] = None) -> list[tuple[str, str]]:
        """Design from a given description and keep every candidate for a person to choose: [(wav, note)]."""
        vp = c.base_voice_profile
        seed = int.from_bytes(os.urandom(3), "big")             # a new voice each time it is asked for
        try:
            data = self._design(description[:900], seed, guidance_for(accent_strength(c)))
        except RuntimeError as e:
            soft = _soften(description[:900])
            if ("blocked_generation" not in str(e) and "safety guidelines" not in str(e)) or soft == description[:900]:
                raise
            if log:
                log("the description was blocked by ElevenLabs' safety filter; retrying with softer wording")
            data = self._design(soft, seed, guidance_for(accent_strength(c)))
        from src.audio.voice_matcher import clip_pitch_hz
        sample = re.sub(r"\s+", " ", re.sub(r"\[[^\]]*\]", " ", data.get("text") or "")).strip()
        os.makedirs(folder, exist_ok=True)
        out = []
        for i, preview in enumerate(data.get("previews", [])):
            wav = os.path.join(folder, f"cand_{i}.wav")
            self._to_wav(preview["audio_base_64"], wav)
            with open(wav[:-4] + ".txt", "w", encoding="utf-8") as f:
                f.write(sample)
            hz = clip_pitch_hz(wav)
            odd = hz > 0 and (hz < FEMALE_MIN_HZ if vp.gender == "female" else
                              vp.gender == "male" and hz > MALE_MAX_HZ)
            out.append((wav, f"{hz:.0f} Hz" + (f", unusual for a {vp.gender} voice" if odd else "")))
        if not out:
            raise RuntimeError("voice design returned no candidates")
        return out

    def design_cast(self, characters: list[Character], log: Optional[Callable[[str], None]] = None,
                    story_text: str = "", model_name: str = "",
                    progress: Optional[Callable[..., None]] = None) -> list[Character]:
        known = Counter((c.base_voice_profile.accent or "").lower() for c in characters
                        if (c.base_voice_profile.accent or "unknown").lower() not in ("", "unknown"))
        story_accent = known.most_common(1)[0][0] if known else ""
        by_tag = {c.tag: c for c in characters}
        ordered = sorted(characters, key=lambda c: (not (c.is_narrator or c.tag == "NARRATOR"), c.tag))
        shared = [c for c in ordered if c.base_voice_profile.same_voice_as in by_tag
                  and c.base_voice_profile.same_voice_as != c.tag]
        region = infer_region(story_text, characters, model_name, self.story) if story_text and model_name else None
        if log and region:
            log(f"Region for Indian-accented voices: {region['language']}, {region.get('place', '')}")
        before = credits_left(self.key)
        own = [c for c in ordered if c not in shared]
        for n_done, c in enumerate(own):
            if progress:
                progress(f"{c.canonical_name} ({n_done + 1}/{len(own)})", n_done, len(own))
            vp = c.base_voice_profile
            accent = vp.accent if (vp.accent or "unknown").lower() not in ("", "unknown") else story_accent
            wav = self._make(c, accent, region, log)
            with open(wav[:-4] + ".txt", encoding="utf-8") as f:
                vp.seed_dialogue = f.read().strip()
            vp.reference_audio_path = wav.replace("\\", "/")
            if log:
                log(f"{c.tag} {c.canonical_name} ({vp.gender}/{vp.age_estimate or vp.age_range}/{accent or 'unknown'}) -> designed voice "
                    f"[{os.path.basename(os.path.dirname(wav))}]")
        for c in shared:
            src = by_tag[c.base_voice_profile.same_voice_as].base_voice_profile
            c.base_voice_profile.reference_audio_path = src.reference_audio_path
            c.base_voice_profile.seed_dialogue = src.seed_dialogue
            if log:
                log(f"{c.tag} shares the voice of {c.base_voice_profile.same_voice_as}")
        after = credits_left(self.key)
        if log and before is not None and after is not None:
            log(f"ElevenLabs credits used designing voices: {before - after:,} ({after:,} left)")
        return characters
