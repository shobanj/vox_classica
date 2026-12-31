"""
Match story characters to real reference voices from a Mozilla Common Voice corpus.

Speakers come from data/voices/voices.db (built once by scripts/build_voice_library.py db).
Only the voices actually chosen for a story are fetched: the best clip of each picked speaker is
downloaded from VOICE_SOURCE (.env), converted to a 24 kHz mono wav, and cached under
data/voices/<accent>/<gender>_<age>_<speaker>/clip_1.wav (+ .txt transcript) for later runs.

Sets VoiceProfile.reference_audio_path and .seed_dialogue (= the clip's transcript),
which the Fish Audio driver uses for zero-shot cloning.
"""
from __future__ import annotations
import hashlib
import os
import sqlite3
import subprocess
from collections import defaultdict
from typing import Callable, Optional

from src.models.schemas import Character

VOICE_DIR = "data/voices"
# a good cloning reference: 5-12 s, no downvotes, >=2 upvotes, a full sentence
GOOD_CLIP = "c.dur_ms BETWEEN 5000 AND 12000 AND c.down = 0 AND c.up >= 2 AND c.words >= 8"
MIN_LEVEL_DBFS = -38.0   # reference clips quieter than this (RMS) are rejected: Fish copies the reference's level
AGE_ORDER = ["teens", "twenties", "thirties", "fourties", "fifties", "sixties", "seventies", "eighties", "nineties"]

# Accent label (from character profiling) -> library accent group; checked by substring, in order.
ACCENT_KEYWORDS = [
    ("indian", "indian"), ("south_asian", "indian"), ("hindi", "indian"),
    ("scot", "scottish"), ("irish", "irish"), ("welsh", "welsh"),
    ("australia", "australian"), ("new_zealand", "new_zealand"), ("canad", "canadian"),
    ("south_africa", "south_african"), ("afrikaans", "south_african"),
    ("german", "german"),
    ("british", "british"), ("cockney", "british"), ("rp", "british"), ("english", "british"),
    ("london", "british"), ("yorkshire", "british"), ("american", "american"), ("southern", "american"),
]
FALLBACK_ACCENT = "british"      # used when no voice matches the wanted accent
MIDDLE_AGES = [2, 3, 4]          # thirties, forties, fifties: used when no voice matches the wanted age
DEFAULT_ACCENT = "american"


def clip_level_dbfs(path: str) -> float:
    """RMS level of a wav file in dBFS (very negative = near silence)."""
    import numpy as np
    import soundfile as sf
    x, _ = sf.read(path, dtype="float32")
    rms = float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0
    return 20 * np.log10(rms) if rms > 0 else -120.0


REJECT_FILE = "rejected.json"   # in the voice dir: {speaker_id: reason}; those speakers are never picked again
FEMALE_MIN_HZ = 165.0           # Common Voice gender is self-declared and sometimes wrong: sanity-check by pitch
MALE_MAX_HZ = 185.0


def clip_pitch_hz(path: str) -> float:
    """Rough median pitch (Hz) of voiced speech by autocorrelation; 0.0 if it cannot be estimated."""
    import numpy as np
    import soundfile as sf
    x, sr = sf.read(path, dtype="float32")
    x = x if x.ndim == 1 else x.mean(axis=1)
    fl, hop = int(0.04 * sr), int(0.01 * sr)
    lo, hi = int(sr / 400), int(sr / 70)
    f0 = []
    for i in range(0, len(x) - fl, hop):
        fr = x[i:i + fl] - x[i:i + fl].mean()
        if np.sqrt(np.mean(fr ** 2)) < 0.01:
            continue
        ac = np.correlate(fr, fr, "full")[fl - 1:]
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] > 0.4 * ac[0]:
            f0.append(sr / k)
    return float(np.median(f0)) if len(f0) >= 5 else 0.0


def pitch_fits_gender(hz: float, gender: str) -> bool:
    if hz <= 0:
        return True   # could not measure: give the benefit of the doubt
    return hz >= FEMALE_MIN_HZ if gender == "female" else hz <= MALE_MAX_HZ


def _accent_group(accent: str) -> str:
    a = (accent or "").lower()
    for kw, group in ACCENT_KEYWORDS:
        if kw in a:
            return group
    return DEFAULT_ACCENT


def _target_ages(age_range: str, estimate: int = 0) -> list[int]:
    """Indices into AGE_ORDER that suit a profile age (years if known, else a label like 'young_adult (18-30)')."""
    if estimate >= 13:
        base = min(len(AGE_ORDER) - 1, max(0, estimate // 10 - 1))
        other = base + 1 if estimate % 10 >= 5 else base - 1
        order = [base, other, base - 1 if other == base + 1 else base + 1]
        return [i for i in order if 0 <= i < len(AGE_ORDER)]
    a = (age_range or "").lower()
    if a.startswith("child") or a.startswith("teen"):
        return [0]
    if a.startswith("young"):
        return [1]
    if a.startswith("mature"):
        return [3, 4, 2]            # forties, fifties, then thirties
    if a.startswith("elder"):
        return [5, 6, 7, 4]
    if a.startswith("adult"):
        return [2, 3, 4]
    return [2]  # unknown -> thirties


class VoiceMatcher:
    def __init__(self, voice_dir: str = VOICE_DIR):
        self.voice_dir = voice_dir
        db = os.path.join(voice_dir, "voices.db")
        if not os.path.exists(db):
            raise FileNotFoundError(f"{db} not found - run: uv run --with pandas python scripts/build_voice_library.py db")
        self.con = sqlite3.connect(db)
        # speakers with consistent labels who have at least one good reference clip
        rows = self.con.execute(
            "SELECT s.client_id, s.accent_group, s.gender, s.age FROM speakers s WHERE EXISTS ("
            "SELECT 1 FROM clips c WHERE c.client_id = s.client_id AND " + GOOD_CLIP + ")").fetchall()
        self.speakers = [{
            "id": cid[:10], "client_id": cid, "accent": acc,
            "gender": "female" if g.startswith("female") else "male",
            "age": AGE_ORDER.index(age) if age in AGE_ORDER else 2,
        } for cid, acc, g, age in rows]
        self.rejected = self._load_rejected()
        self.speakers = [s for s in self.speakers if s["id"] not in self.rejected]
        if not self.speakers:
            raise FileNotFoundError(f"No usable speakers in {db}")

    def _load_rejected(self) -> dict:
        import json
        p = os.path.join(self.voice_dir, REJECT_FILE)
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, ValueError):
            return {}

    def _reject(self, s: dict, reason: str):
        """Remember a bad speaker (wrong gender label, etc.) so it is never matched again."""
        import json
        self.rejected[s["id"]] = reason
        with open(os.path.join(self.voice_dir, REJECT_FILE), "w", encoding="utf-8") as f:
            json.dump(self.rejected, f, indent=2)

    def _clip_dir(self, s: dict) -> str:
        return os.path.join(self.voice_dir, s["accent"], f"{s['gender']}_{AGE_ORDER[s['age']]}_{s['id']}")

    def _materialize(self, s: dict) -> str:
        """Reference wav for a speaker, rejecting it if its voice contradicts its declared gender."""
        wav = self._fetch_clip(s)
        hz = clip_pitch_hz(wav)
        if not pitch_fits_gender(hz, s["gender"]):
            reason = f"declared {s['gender']} but pitch is {hz:.0f} Hz"
            self._reject(s, reason)
            import shutil
            shutil.rmtree(os.path.dirname(wav), ignore_errors=True)
            raise RuntimeError(reason)
        return wav

    def _fetch_clip(self, s: dict) -> str:
        """Return the path of the speaker's reference wav, downloading + converting it on first use."""
        d = self._clip_dir(s)
        wav = os.path.join(d, "clip_1.wav")
        if os.path.exists(wav) and os.path.exists(wav[:-4] + ".txt"):
            if clip_level_dbfs(wav) >= MIN_LEVEL_DBFS:
                return wav
            os.remove(wav)          # cached clip is nearly silent: fetch it again (levelled) or reject the speaker
        import httpx
        import imageio_ffmpeg
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.getcwd(), ".env"))
        src = os.getenv("VOICE_SOURCE", "").rstrip("/")
        if not src:
            raise RuntimeError("VOICE_SOURCE is not set in .env")
        path, sentence = self.con.execute(
            "SELECT path, sentence FROM clips c WHERE c.client_id = ? AND " + GOOD_CLIP + " ORDER BY up DESC LIMIT 1",
            (s["client_id"],)).fetchone()
        os.makedirs(d, exist_ok=True)
        mp3 = os.path.join(d, "source.mp3")
        r = httpx.get(f"{src}/clips/{path}", timeout=60)
        r.raise_for_status()
        with open(mp3, "wb") as f:
            f.write(r.content)
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", mp3,
                        "-af", "loudnorm=I=-23:TP=-2:LRA=11",   # even loudness across all reference voices
                        "-ar", "24000", "-ac", "1", wav], check=True)
        os.remove(mp3)
        level = clip_level_dbfs(wav)
        if level < MIN_LEVEL_DBFS:
            os.remove(wav)
            raise RuntimeError(f"reference clip too quiet ({level:.0f} dBFS)")
        with open(wav[:-4] + ".txt", "w", encoding="utf-8") as f:
            f.write(sentence or "")
        return wav

    def _choose(self, gender: str, group: str, ages: list[int], tag: str, used: set[str]):
        """
        Fallback order (gender must always match when known; speakers are never reused within a cast):
          1. exact:   accent + age
          2. British accent, wanted age
          3. British accent, middle age
          4. any accent, middle age           (should not happen with a full library)
          5. anything left of that gender
        Returns (speaker, tier_label).
        """
        pool = [s for s in self.speakers if s["id"] not in used
                and (gender not in ("male", "female") or s["gender"] == gender)]
        tiers = [
            ("exact", lambda s: s["accent"] == group and s["age"] in ages),
            (f"{FALLBACK_ACCENT} accent", lambda s: s["accent"] == FALLBACK_ACCENT and s["age"] in ages),
            (f"{FALLBACK_ACCENT} + middle age", lambda s: s["accent"] == FALLBACK_ACCENT and s["age"] in MIDDLE_AGES),
            ("any accent + middle age", lambda s: s["age"] in MIDDLE_AGES),
            ("any", lambda s: True),
        ]
        for label, ok in tiers:
            cands = [s for s in pool if ok(s)]
            if cands:
                # prefer the age closest to the first wanted age; stable per-character jitter for variety
                cands.sort(key=lambda s: (abs(s["age"] - ages[0]),
                                          int(hashlib.md5((tag + s["id"]).encode()).hexdigest()[:6], 16)))
                return cands[0], label
        return None, "none"

    def match_cast(self, characters: list[Character], log: Optional[Callable[[str], None]] = None) -> list[Character]:
        used: set[str] = set()
        # characters with no stated accent share the cast's dominant known accent (family/community)
        from collections import Counter
        known = Counter(_accent_group(c.base_voice_profile.accent) for c in characters
                        if (c.base_voice_profile.accent or "unknown").lower() not in ("", "unknown"))
        story_accent = known.most_common(1)[0][0] if known else DEFAULT_ACCENT
        # narrator first (talks the most), then everyone else in tag order
        ordered = sorted(characters, key=lambda c: (not (c.is_narrator or c.tag == "NARRATOR"), c.tag))
        by_tag = {c.tag: c for c in characters}
        shared = [c for c in ordered if c.base_voice_profile.same_voice_as in by_tag
                  and c.base_voice_profile.same_voice_as != c.tag]
        ordered = [c for c in ordered if c not in shared]      # these copy another character's voice afterwards
        ordered = [c for c in ordered if not (c.base_voice_profile.voice_locked and
                                              os.path.exists(c.base_voice_profile.reference_audio_path or ""))]
        for c in ordered:
            vp = c.base_voice_profile
            gender = vp.gender
            unknown_accent = (vp.accent or "unknown").lower() in ("", "unknown")
            group = story_accent if unknown_accent else _accent_group(vp.accent)
            ages = _target_ages(vp.age_range, vp.age_estimate)
            bad: set[str] = set()      # speakers whose clip could not be fetched
            clip = None
            for _ in range(8):
                pick, tier = self._choose(gender, group, ages, c.tag, used | bad)
                if pick is None:  # cast larger than the library for this gender: allow reuse
                    pick, tier = self._choose(gender, group, ages, c.tag, bad)
                    tier += " (reused)"
                if pick is None:
                    break
                try:
                    clip = self._materialize(pick)
                    break
                except Exception as e:
                    bad.add(pick["id"])
                    if log:
                        log(f"{c.tag}: could not fetch voice {pick['id']} ({e}); trying another")
            if clip is None:
                raise RuntimeError(f"No usable reference voice for {c.tag}")
            used.add(pick["id"])
            with open(clip[:-4] + ".txt", encoding="utf-8") as f:
                vp.seed_dialogue = f.read().strip()
            vp.reference_audio_path = clip.replace("\\", "/")
            if log:
                log(f"{c.tag} ({gender}/{vp.age_estimate or vp.age_range}/{vp.accent or 'unknown'}) -> "
                    f"{pick['accent']} {pick['gender']} {AGE_ORDER[pick['age']]} [{pick['id']}] <{tier}>")
        for c in shared:   # e.g. a first-person narrator speaks with that character's own voice
            src = by_tag[c.base_voice_profile.same_voice_as].base_voice_profile
            c.base_voice_profile.reference_audio_path = src.reference_audio_path
            c.base_voice_profile.seed_dialogue = src.seed_dialogue
            if log:
                log(f"{c.tag} shares the voice of {c.base_voice_profile.same_voice_as}")
        return characters


def has_narrator(characters: list[Character]) -> bool:
    return any(c.is_narrator or c.tag == "NARRATOR" for c in characters)


def ensure_narrator(characters: list[Character]) -> bool:
    """
    If the cast has no narrator (profiling found none, yet the script still contains NARRATOR
    narration), synthesise one whose voice suits the cast: the most common known accent among
    speaking characters, the majority adult gender (ties -> male), adult age.
    Returns True if a narrator was added.
    """
    from collections import Counter
    from src.models.schemas import VoiceProfile

    if has_narrator(characters):
        return False
    cast = [c for c in characters if c.base_voice_profile]
    accents = Counter(_accent_group(c.base_voice_profile.accent) for c in cast
                      if (c.base_voice_profile.accent or "unknown").lower() not in ("", "unknown"))
    accent = accents.most_common(1)[0][0] if accents else DEFAULT_ACCENT
    genders = Counter(c.base_voice_profile.gender for c in cast
                      if c.base_voice_profile.gender in ("male", "female")
                      and not c.base_voice_profile.age_range.lower().startswith(("child", "teen")))
    gender = "female" if genders["female"] > genders["male"] else "male"
    # label the accent in the profile vocabulary so downstream drivers (Edge/Fish) understand it too
    label = {"indian": "indian_english", "british": "british_rp", "american": "american_neutral"}.get(accent, accent)
    characters.insert(0, Character(
        tag="NARRATOR", canonical_name="NARRATOR", role="narrator", is_narrator=True,
        base_voice_profile=VoiceProfile(
            gender=gender, age_range="adult (31-55)", accent=label, speech_style="formal", temperament="calm",
            physical_voice_notes="Neutral storyteller voice; accent inferred from the cast.",
        ),
    ))
    return True
