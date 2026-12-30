import os
import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional
import imageio_ffmpeg
import pydub
from pydub import AudioSegment

# Configure pydub to use imageio-ffmpeg bundled binary
pydub.AudioSegment.converter = imageio_ffmpeg.get_ffmpeg_exe()

from src.models.schemas import Character, VoiceProfile


@dataclass
class VoiceSettings:
    """TTS configuration parameters for synthesizing a character's lines."""
    voice_name: str
    rate: str = "+0%"     # e.g. "+5%", "-10%"
    pitch: str = "+0Hz"   # e.g. "+5Hz", "-10Hz"
    volume: str = "+0%"   # e.g. "+0%", "-5%"
    description: str = "" # Human-readable voice label / title
    reference_audio_path: str = "" # Path to seed audio for zero-shot cloning
    reference_transcript: str = "" # Transcript of the seed audio
    reference_bytes: Optional[bytes] = None # Cached audio bytes
    speed: Optional[float] = None # Per-line speaking speed (Fish prosody); None = the driver's base speed


class BaseTTSDriver(ABC):
    """Abstract Base Class for all Text-To-Speech drivers."""

    @abstractmethod
    def resolve_voice(self, character: Character) -> VoiceSettings:
        """Map a Character (and its VoiceProfile) to engine-specific VoiceSettings."""
        pass

    @abstractmethod
    def synthesize(self, text: str, settings: VoiceSettings, output_path: str) -> None:
        """Synthesize given text with VoiceSettings and save to output_path."""
        pass


class EdgeTTSDriver(BaseTTSDriver):
    """
    Modular TTS driver using Microsoft Edge Neural Voices via edge-tts.
    Provides diverse, natural voices across accents, genders, and age profiles.
    """

    # Voice pools for unique cast allocation
    FEMALE_VOICES = [
        "en-US-JennyNeural",             # Warm, natural young adult female
        "en-US-AriaNeural",              # Crisp, mature, dramatic female
        "en-GB-SoniaNeural",             # Sharp British female
        "en-US-AvaNeural",               # Bright, conversational female
        "en-US-EmmaMultilingualNeural",  # Expressive multilingual female
        "en-US-MichelleNeural",          # Calm, older female
        "en-AU-NatashaNeural",           # Australian female
    ]

    MALE_VOICES = [
        "en-US-GuyNeural",               # Youthful, earnest, natural male
        "en-GB-RyanNeural",              # Distinctive British male
        "en-US-BrianNeural",             # Warm adult male
        "en-US-EricNeural",              # Older, grounded male
        "en-AU-WilliamNeural",           # Resonant Australian male
        "en-US-ChristopherNeural",       # Deep authoritative male (reserved for narrator by default)
    ]

    def assign_cast_voices(self, characters: list[Character]) -> dict[str, VoiceSettings]:
        """
        Assigns distinct, non-overlapping voices to every character in the cast.
        Guarantees that two characters of the same gender sound clearly different.
        """
        used_voices: set[str] = set()
        cast_settings: dict[str, VoiceSettings] = {}

        # 1. Allocate Narrator first (fixed distinctive storytelling voice)
        narrator_char = next((c for c in characters if c.is_narrator or c.tag == "NARRATOR"), None)
        narrator_voice = "en-US-ChristopherNeural"
        if narrator_char and narrator_char.base_voice_profile.gender == "female":
            narrator_voice = "en-US-AriaNeural"

        used_voices.add(narrator_voice)
        cast_settings["NARRATOR"] = VoiceSettings(voice_name=narrator_voice, rate="-4%", pitch="+0Hz")

        # 2. Allocate voices for speaking characters
        for c in characters:
            if c.is_narrator or c.tag == "NARRATOR":
                continue

            vp = c.base_voice_profile
            gender = vp.gender.lower() if vp.gender else "unknown"
            accent = vp.accent.lower() if vp.accent else ""
            age = vp.age_range.lower() if vp.age_range else ""
            style = vp.speech_style.lower() if vp.speech_style else ""
            temperament = vp.temperament.lower() if vp.temperament else ""

            # Rate adjustments
            rate = "+0%"
            if "hurried" in temperament or "passionate" in temperament or "informal" in style:
                rate = "+3%"
            elif "calm" in temperament or "cold" in temperament:
                rate = "-3%"

            # Pitch adjustments
            pitch = "+0Hz"
            if "young" in age and gender == "female":
                pitch = "+4Hz"
            elif "elder" in age:
                pitch = "-5Hz"

            # Select voice pool
            pool = self.FEMALE_VOICES if gender == "female" else self.MALE_VOICES

            # Prioritize accents
            ranked_pool = list(pool)
            if "british" in accent or "cockney" in accent:
                ranked_pool = [v for v in pool if "GB" in v] + [v for v in pool if "GB" not in v]
            elif "mature" in age or "adult" in age or "cold" in temperament or "blunt" in style:
                # Mature/dramatic female prefers Aria or Sonia over youthful Jenny
                if gender == "female":
                    ranked_pool = ["en-US-AriaNeural", "en-GB-SoniaNeural", "en-US-MichelleNeural", "en-US-JennyNeural"]

            # Pick first available voice not yet used in this story
            chosen_voice = next((v for v in ranked_pool if v not in used_voices), ranked_pool[0])
            used_voices.add(chosen_voice)

            cast_settings[c.tag] = VoiceSettings(voice_name=chosen_voice, rate=rate, pitch=pitch)

        return cast_settings

    def resolve_voice(self, character: Character) -> VoiceSettings:
        """Fallback for single-character resolution."""
        res = self.assign_cast_voices([character])
        return res.get(character.tag, VoiceSettings(voice_name="en-US-GuyNeural"))

    def synthesize(self, text: str, settings: VoiceSettings, output_path: str) -> None:
        import subprocess
        import edge_tts
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

        async def _synthesize_async():
            import re
            # Strip bracketed acoustic/emotion tags like [sigh], [laugh], [angry] for Edge-TTS
            sanitized = re.sub(r"\[[a-zA-Z_\s\-]+\]", "", text)
            # Clean up leading/trailing quotes and collapse internal newlines to single spaces
            clean_text = " ".join(sanitized.strip().strip('"\'').split())
            if not clean_text:
                clean_text = "..."

            communicate = edge_tts.Communicate(
                text=clean_text,
                voice=settings.voice_name,
                rate=settings.rate,
                pitch=settings.pitch,
                volume=settings.volume,
            )

            os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

            if output_path.endswith(".mp3"):
                await communicate.save(output_path)
            else:
                temp_mp3 = f"{output_path}.temp.mp3"
                await communicate.save(temp_mp3)
                # Convert MP3 to target WAV using ffmpeg binary directly
                try:
                    subprocess.run(
                        [ffmpeg_exe, "-y", "-i", temp_mp3, output_path],
                        check=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                finally:
                    if os.path.exists(temp_mp3):
                        try:
                            os.remove(temp_mp3)
                        except Exception:
                            pass

        asyncio.run(_synthesize_async())


class FishAudioTTSDriver(BaseTTSDriver):
    """
    TTS driver using the Fish Audio API and public voice model repository.
    Strictly verifies language and gender to guarantee authentic casting.
    """

    # Curated, verified, popular English voice models on Fish Audio
    VERIFIED_VOICE_POOLS = {
        "narrator_male": [
            ("5e79e8f5d2b345f98baa8c83c947532d", "Paddington (Warm British Storyteller Narrator)"),
            ("bbb58d698b5f46719fd04688dfac7359", "Nathan (Clear US Audiobook Narrator)"),
            ("bf322df2096a46f18c579d0baa36f41d", "Adrian (Deep Measured Male Narrator)"),
            ("536d3a5e000945adb7038665781a4aca", "Ethan (Professional Clear Male Narrator)"),
        ],
        "narrator_female": [
            ("f6a19fe5ab494e1fa51bb1476d583a44", "Abby (Warm US Audiobook Narrator)"),
            ("0af969cba6c24e74b5600d6df78e8975", "Narration (Clear Professional Female Narrator)"),
            ("b347db033a6549378b48d00acb0d06cd", "Selene (Gentle Calm Female Narrator)"),
        ],
        "female": [
            ("933563129e564b19a115bedd57b7406a", "Sarah (Young Natural Female - 2.5M uses)"),
            ("e9b134e4c0b547a3894793be502314f1", "Jasphina (Adult Expressive Female - 1.15M uses)"),
            ("b347db033a6549378b48d00acb0d06cd", "Selene (Soft Calm Female - 611k uses)"),
            ("f6a19fe5ab494e1fa51bb1476d583a44", "Abby (Warm US Female)"),
            ("4a638fd885b04567b243d7e426cabcea", "British (Friendly British Female)"),
            ("7a8edf04bc874e60b35570d1371a7a58", "British (Soft Intimate British Female)"),
        ],
        "male": [
            ("c5f56a6cc2ec4fa8920cb4c5889a3fb7", "Slax (Clear Crisp Young/Adult Male - 1.5M uses)"),
            ("711cf3ed00ab441a8f54a45058047b7a", "Verity (Natural Conversational Male - 2.25M uses)"),
            ("8d21b053e2804e2a890e1cf62f267b6f", "Verity Middle-Aged (Warm Conversational Male)"),
            ("536d3a5e000945adb7038665781a4aca", "Ethan (Clear Professional Male)"),
            ("55f0cafef00f4e16808bcd75c4b41a6f", "Henry (Warm British Character Male)"),
        ],
    }

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: str = "https://api.fish.audio",
        model: Optional[str] = None,
    ):
        self.api_key = api_key or os.getenv("FISH_AUDIO_API_KEY")
        if not self.api_key:
            raise ValueError(
                "FISH_AUDIO_API_KEY environment variable or api_key parameter is required to use FishAudioTTSDriver."
            )
        self.base_url = base_url.rstrip("/")
        # Free tier model s2.1-pro-free by default unless specified
        self.model = model or os.getenv("FISH_AUDIO_MODEL", "s2.1-pro-free")
        self._voice_cache: dict[str, list[dict]] = {}
        # Speaking speed (1.0 = the voice's natural pace). Cloned Common Voice references are read quickly,
        # so default a bit slower. Override with FISH_SPEED in .env.
        self.speed = float(os.getenv("FISH_SPEED", "0.99"))
        # Sampling: higher temperature / top_p = more varied, livelier delivery; lower = steadier. Unset = Fish's
        # own defaults (0.7 / 0.7). Set FISH_TEMPERATURE (0-1) and FISH_TOP_P (0-1) in .env or the project file.
        self.temperature = float(os.environ["FISH_TEMPERATURE"]) if os.getenv("FISH_TEMPERATURE") else None
        self.top_p = float(os.environ["FISH_TOP_P"]) if os.getenv("FISH_TOP_P") else None

    _no_speed = False

    def _prosody(self, settings) -> dict:
        return {} if self._no_speed else {"prosody": {"speed": settings.speed or self.speed}}

    def _refuses_speed(self, resp) -> bool:
        """Some models (the free S3) reject prosody.speed; remember that and send plain requests from then on."""
        if resp.status_code == 400 and "prosody" in resp.text and not self._no_speed:
            self._no_speed = True
            print(f"  [fish] {self.model} does not support per-line speed; using its default pace")
            return True
        return False

    def _sampling(self) -> dict:
        return {k: v for k, v in (("temperature", self.temperature), ("top_p", self.top_p)) if v is not None}

    def _is_clean_english_model(self, m: dict, required_gender: Optional[str] = None) -> bool:
        """
        Validates that a model is:
          - English language
          - Free of foreign / meme / gaming / crowd / non-character markers
          - Sufficiently popular (min 10k task_count) to signal quality
          - Matches the requested gender (using both API tags and title heuristics)

        Note: We pass gender tags to the Fish Audio API query upstream, so the models
        arriving here are already pre-filtered. This function is the strict second pass.
        """
        langs = [l.lower() for l in m.get("languages", [])]
        tags = [t.lower() for t in m.get("tags", [])]
        title = m.get("title", "").lower()
        task_count = m.get("task_count", 0) or 0

        # 1. Must support English
        if "en" not in langs and "english" not in tags:
            return False

        # 2. Minimum popularity threshold — filters out untested/low-quality models
        if task_count < 10_000:
            return False

        # 3. Reject foreign / meme / gaming / non-character markers in tags or title
        bad_tags = {
            "spanish", "es", "rus", "ru", "russian", "japanese", "ja", "jp",
            "chinese", "zh", "pt", "portuguese", "indonesia", "french", "fr",
            "gaming", "meme", "anime", "egirl", "announcer", "crowd", "sound effect",
        }
        if bad_tags.intersection(tags):
            return False

        bad_title_fragments = [
            "spanish", "narrador", "ruso", "russian", "japanese", "miku",
            "smash bros", "mortal kombat", "announcer", "crowd", "mob",
            "sound effect", "sfx", "тест",
        ]
        if any(frag in title for frag in bad_title_fragments):
            return False

        # 4. Gender validation using tags + title heuristics
        if required_gender == "female":
            # Must have "female" tag; must NOT have "male" without "female" taking precedence
            if "female" not in tags:
                return False
            if "male" in tags and "female" not in tags:  # both present → ambiguous, skip
                return False
            # Title must not contain clear male markers
            male_title_markers = [" man", " male", " dude", " boy", " guy", "mr.", "his voice"]
            if any(w in title for w in male_title_markers):
                return False

        elif required_gender == "male":
            if "male" not in tags:
                return False
            if "female" in tags and "male" not in tags:
                return False
            female_title_markers = [" woman", " female", " girl", " lady", " she", "mrs.", "ms."]
            if any(w in title for w in female_title_markers):
                return False

        return True

    def query_voice_models(
        self,
        tags: Optional[list[str]] = None,
        title: Optional[str] = None,
        page_size: int = 25,
    ) -> list[dict]:
        """Query public voice models from Fish Audio matching tags and keywords."""
        import httpx

        cache_key = f"{tags}:{title}:{page_size}"
        if cache_key in self._voice_cache:
            return self._voice_cache[cache_key]

        headers = {"Authorization": f"Bearer {self.api_key}"}
        params: dict = {
            "page_size": page_size,
            "sort_by": "task_count",
            "self_only": False,
        }
        if tags:
            params["tags"] = tags
        if title:
            params["title"] = title

        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(f"{self.base_url}/model", headers=headers, params=params)
                resp.raise_for_status()
                data = resp.json()
                items = data.get("items", []) if isinstance(data, dict) else []
                self._voice_cache[cache_key] = items
                return items
        except Exception:
            return []

    def _search_best_voice(
        self,
        gender: str,
        extra_tags: Optional[list[str]],
        used_voice_ids: set[str],
        page_size: int = 40,
    ) -> tuple[Optional[str], str]:
        """
        Query Fish Audio API using proper tag-based search, then apply strict local filter.

        Tag strategy (all sent to the API for server-side pre-filtering):
          - Always: [gender, "english"]
          - Plus any extra_tags e.g. ["narrator"], ["american"], ["british"]

        If the specific tag combo yields no passing results, falls back to [gender, "english"] only.
        Returns (voice_id, description) or (None, "") if nothing suitable found.
        """
        base_tags = [gender, "english"]
        specific_tags = base_tags + (extra_tags or [])

        # Pass 1: specific tags (e.g. male + english + narrator)
        candidates = self.query_voice_models(tags=specific_tags, page_size=page_size)

        # Pass 2: if specific tags yield nothing valid, broaden to base tags only
        if extra_tags and not any(
            self._is_clean_english_model(m, required_gender=gender) for m in candidates
        ):
            candidates = self.query_voice_models(tags=base_tags, page_size=page_size)

        for m in candidates:
            if not self._is_clean_english_model(m, required_gender=gender):
                continue
            mid = m.get("_id") or m.get("id")
            if mid and mid not in used_voice_ids:
                return mid, m.get("title", "")

        return None, ""

    # Map of accent strings (from VoiceProfile) → Fish Audio accent tags
    ACCENT_TAG_MAP: dict[str, str] = {
        "american":   "american",
        "us":         "american",
        "british":    "british",
        "uk":         "british",
        "english":    "british",
        "irish":      "irish",
        "scottish":   "scottish",
        "australian": "australian",
        "southern":   "southern",
        "canadian":   "canadian",
    }

    def assign_cast_voices(self, characters: list[Character]) -> dict[str, VoiceSettings]:
        """
        Assigns distinct, character-tailored voices to every character in the cast.

        Priority:
          1. Reference audio (zero-shot cloning) if reference_audio_path exists: a Common Voice clip chosen by the
             voice matcher, or a Parler-TTS seed when --voices parler.
          2. Server-side tag search on Fish Audio API with strict clean English filters.
          3. Curated VERIFIED_VOICE_POOLS fallback.
        """
        import hashlib
        used_voice_ids: set[str] = set()
        cast_settings: dict[str, VoiceSettings] = {}

        # ── 1. Check for custom reference seed voices (Zero-Shot) ─────────────
        for c in characters:
            vp = c.base_voice_profile
            ref_path = vp.reference_audio_path
            if ref_path and os.path.exists(ref_path) and os.path.getsize(ref_path) > 0:
                try:
                    with open(ref_path, "rb") as f:
                        audio_bytes = f.read()
                    hash_slug = hashlib.md5(audio_bytes).hexdigest()[:8]
                    voice_name = f"seed_{c.tag.lower()}_{hash_slug}"
                    src = "Parler seed" if "parler" in ref_path.replace("\\", "/").lower() else "Common Voice"
                    speaker = os.path.basename(os.path.dirname(ref_path))
                    desc = f"{src} {speaker} ({vp.gender}, {vp.age_estimate or vp.age_range})"
                    cast_settings[c.tag] = VoiceSettings(
                        voice_name=voice_name,
                        description=desc,
                        reference_audio_path=ref_path,
                        reference_transcript=vp.seed_dialogue or "Seed audio sample.",
                        reference_bytes=audio_bytes,
                    )
                except Exception:
                    pass

        # If every character has a custom seed voice, return immediately
        unassigned = [c for c in characters if c.tag not in cast_settings]
        if not unassigned:
            return cast_settings

        # ── 2. Fallback: Public Fish Audio Models for unassigned characters ────
        narrator_char = next((c for c in unassigned if c.is_narrator or c.tag == "NARRATOR"), None)
        if narrator_char:
            narrator_gender = "female" if narrator_char.base_voice_profile.gender == "female" else "male"
            narrator_voice_id, narrator_desc = self._search_best_voice(
                gender=narrator_gender,
                extra_tags=["narrator"],
                used_voice_ids=used_voice_ids,
            )
            if not narrator_voice_id:
                for vid, desc in self.VERIFIED_VOICE_POOLS[f"narrator_{narrator_gender}"]:
                    if vid not in used_voice_ids:
                        narrator_voice_id, narrator_desc = vid, desc
                        break
            used_voice_ids.add(narrator_voice_id)
            cast_settings[narrator_char.tag] = VoiceSettings(
                voice_name=narrator_voice_id,
                description=narrator_desc,
                rate="+0%",
                pitch="+0Hz",
            )

        for c in unassigned:
            if c.is_narrator or c.tag == "NARRATOR":
                continue

            vp = c.base_voice_profile
            gender = vp.gender.lower() if vp.gender in ("male", "female") else "male"
            accent = vp.accent.lower() if vp.accent else ""

            accent_tag = None
            for keyword, tag in self.ACCENT_TAG_MAP.items():
                if keyword in accent:
                    accent_tag = tag
                    break

            chosen_voice_id, chosen_desc = self._search_best_voice(
                gender=gender,
                extra_tags=[accent_tag] if accent_tag else None,
                used_voice_ids=used_voice_ids,
            )

            if not chosen_voice_id:
                for vid, desc in self.VERIFIED_VOICE_POOLS[gender]:
                    if vid not in used_voice_ids:
                        chosen_voice_id, chosen_desc = vid, desc
                        break

            if not chosen_voice_id:
                chosen_voice_id, chosen_desc = self.VERIFIED_VOICE_POOLS[gender][0]

            used_voice_ids.add(chosen_voice_id)
            cast_settings[c.tag] = VoiceSettings(
                voice_name=chosen_voice_id,
                description=chosen_desc,
                rate="+0%",
                pitch="+0Hz",
            )

        return cast_settings

    def resolve_voice(self, character: Character) -> VoiceSettings:
        res = self.assign_cast_voices([character])
        return res.get(
            character.tag,
            VoiceSettings(
                voice_name=self.VERIFIED_VOICE_POOLS["male"][0][0],
                description=self.VERIFIED_VOICE_POOLS["male"][0][1],
            )
        )

    def synthesize(self, text: str, settings: VoiceSettings, output_path: str) -> None:
        import subprocess
        import httpx
        import msgpack

        clean_text = " ".join(text.strip().strip('"\'').split())
        if not clean_text:
            clean_text = "..."

        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        temp_mp3 = f"{output_path}.temp.mp3" if not output_path.endswith(".mp3") else output_path

        # If zero-shot reference audio is provided, synthesize via MessagePack
        if settings.reference_bytes or (settings.reference_audio_path and os.path.exists(settings.reference_audio_path)):
            audio_bytes = settings.reference_bytes
            if not audio_bytes and settings.reference_audio_path:
                with open(settings.reference_audio_path, "rb") as f:
                    audio_bytes = f.read()

            payload = {
                "text": clean_text,
                "references": [
                    {
                        "audio": audio_bytes,
                        "text": settings.reference_transcript or "Reference sample.",
                    }
                ],
                "format": "mp3",
                **self._prosody(settings),
                **self._sampling(),
            }
            packed_content = msgpack.packb(payload)
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/msgpack",
                "model": self.model,
            }

            with httpx.Client(timeout=60.0) as client:
                resp = client.post(f"{self.base_url}/v1/tts", headers=headers, content=packed_content)
                if self._refuses_speed(resp):
                    payload.pop("prosody", None)
                    resp = client.post(f"{self.base_url}/v1/tts", headers=headers, content=msgpack.packb(payload))
                if resp.status_code != 200:
                    raise RuntimeError(
                        f"Fish Audio Zero-Shot TTS synthesis failed ({resp.status_code}): {resp.text}"
                    )
                with open(temp_mp3, "wb") as f:
                    f.write(resp.content)
        else:
            # Traditional public model reference_id call
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "model": self.model,
            }
            payload = {
                "text": clean_text,
                "reference_id": settings.voice_name,
                "format": "mp3",
                **self._prosody(settings),
                **self._sampling(),
            }

            with httpx.Client(timeout=45.0) as client:
                resp = client.post(f"{self.base_url}/v1/tts", headers=headers, json=payload)
                if self._refuses_speed(resp):
                    payload.pop("prosody", None)
                    resp = client.post(f"{self.base_url}/v1/tts", headers=headers, json=payload)
                if resp.status_code != 200:
                    raise RuntimeError(
                        f"Fish Audio TTS synthesis failed ({resp.status_code}): {resp.text}"
                    )
                with open(temp_mp3, "wb") as f:
                    f.write(resp.content)

        if not output_path.endswith(".mp3"):
            ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
            try:
                subprocess.run(
                    [ffmpeg_exe, "-y", "-i", temp_mp3, output_path],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            finally:
                if os.path.exists(temp_mp3):
                    try:
                        os.remove(temp_mp3)
                    except Exception:
                        pass


class ElevenLabsTTSDriver(BaseTTSDriver):
    """
    TTS driver using ElevenLabs. Voices come from the account itself (premade, designed or cloned voices that
    GET /v2/voices lists); library voices are skipped because free plans cannot use them through the API.
    Each character gets the best-matching voice by gender, age and accent, never reused within a cast.

    Settings (.env): ELEVENLABS_API_KEY; ELEVENLABS_MODEL (default eleven_multilingual_v2; use eleven_v3 for
    expressive audio tags like [whispers]); ELEVENLABS_SPEED (default 1.0); ELEVENLABS_STABILITY (default 0.5);
    ELEVENLABS_ALLOW_LIBRARY=1 to also consider library ("professional") voices on a paid plan.
    """
    BASE = "https://api.elevenlabs.io"
    AGE_BUCKET = [("child", "young"), ("teen", "young"), ("young", "young"), ("elder", "old"), ("old", "old"),
                  ("mature", "middle_aged"), ("adult", "middle_aged"), ("middle", "middle_aged")]
    ACCENTS = {"american": "american", "british": "british", "australian": "australian", "irish": "irish",
               "scottish": "british", "welsh": "british", "south_african": "south african",
               "indian": "indian", "canadian": "american", "new_zealand": "australian", "german": "german"}

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or os.getenv("ELEVENLABS_API_KEY")
        if not self.api_key:
            raise ValueError("ELEVENLABS_API_KEY is required to use ElevenLabsTTSDriver.")
        self.model = model or os.getenv("ELEVENLABS_MODEL", "eleven_multilingual_v2")
        self.speed = float(os.getenv("ELEVENLABS_SPEED", "1.0"))
        self.stability = float(os.getenv("ELEVENLABS_STABILITY", "0.5"))
        self._voices: Optional[list[dict]] = None

    # ---- account info ---------------------------------------------------------------------------------------
    def _headers(self) -> dict:
        return {"xi-api-key": self.api_key}

    def credits_remaining(self) -> Optional[int]:
        import httpx
        try:
            d = httpx.get(f"{self.BASE}/v1/user/subscription", headers=self._headers(), timeout=30).json()
            return int(d["character_limit"]) - int(d["character_count"])
        except Exception:
            return None

    def _account_voices(self) -> list[dict]:
        if self._voices is not None:
            return self._voices
        import httpx
        allow_library = os.getenv("ELEVENLABS_ALLOW_LIBRARY", "0") == "1"
        found, token = [], None
        while True:
            params = {"page_size": 100}
            if token:
                params["next_page_token"] = token
            r = httpx.get(f"{self.BASE}/v2/voices", headers=self._headers(), params=params, timeout=30)
            r.raise_for_status()
            data = r.json()
            found += data.get("voices", [])
            token = data.get("next_page_token")
            if not data.get("has_more") or not token:
                break
        usable = [v for v in found if v.get("category") in ("premade", "generated", "cloned")
                  or (allow_library and v.get("category") in ("professional", "shared"))]
        # a designed voice with no labels cannot be matched, so keep it only as a last resort
        self._voices = usable
        return usable

    # ---- casting --------------------------------------------------------------------------------------------
    @classmethod
    def _age_bucket(cls, age_range: str) -> str:
        a = (age_range or "").lower()
        for key, bucket in cls.AGE_BUCKET:
            if key in a:
                return bucket
        return "middle_aged"

    def _pick(self, gender: str, accent: str, age: str, used: set[str], narrator: bool) -> Optional[dict]:
        def lab(v, k):
            return ((v.get("labels") or {}).get(k) or "").lower().replace(" ", "_")
        pool = [v for v in self._account_voices() if v["voice_id"] not in used]
        same_gender = [v for v in pool if lab(v, "gender") == gender] or [v for v in pool if lab(v, "gender") in ("", "neutral")]
        want_accent = self.ACCENTS.get(accent, accent)

        def score(v):
            s = 0
            s += 4 if lab(v, "accent").replace("_", " ") == want_accent else 0
            s += 3 if lab(v, "age") == age else 0
            s += 1 if (lab(v, "accent") == "british" and want_accent != lab(v, "accent")) else 0   # British fallback
            s += 1 if lab(v, "age") == "middle_aged" and age != lab(v, "age") else 0               # then middle age
            if narrator:
                use = (" ".join(str(x) for x in (v.get("labels") or {}).values()) + " " + v.get("name", "")).lower()
                s += 1 if any(w in use for w in ("narrat", "broadcast", "warm", "calm", "steady", "wise")) else 0
            return s
        return max(same_gender, key=score) if same_gender else None

    def assign_cast_voices(self, characters: list[Character]) -> dict[str, VoiceSettings]:
        used: set[str] = set()
        cast: dict[str, VoiceSettings] = {}
        ordered = sorted(characters, key=lambda c: not (c.is_narrator or c.tag == "NARRATOR"))
        for c in ordered:
            vp = c.base_voice_profile
            gender = vp.gender.lower() if vp.gender in ("male", "female") else "male"
            accent = (vp.accent or "").lower().replace("_neutral", "").replace("_rp", "").replace("_english", "")
            age = self._age_bucket(vp.age_range)
            v = self._pick(gender, accent, age, used, narrator=bool(c.is_narrator or c.tag == "NARRATOR"))
            if v is None:                       # every voice of that gender is used: allow a repeat
                v = self._pick(gender, accent, age, set(), narrator=False)
            if v is None:
                raise RuntimeError("No usable ElevenLabs voice for " + c.canonical_name +
                                   " (check the API key has Voices: Read, and that the account has voices).")
            used.add(v["voice_id"])
            lbl = v.get("labels") or {}
            cast[c.tag] = VoiceSettings(
                voice_name=v["voice_id"],
                description=f"ElevenLabs {v.get('name', '')} ({lbl.get('gender', '?')}, {lbl.get('age', '?')}, "
                            f"{lbl.get('accent', '?')})")
        return cast

    def resolve_voice(self, character: Character) -> VoiceSettings:
        return self.assign_cast_voices([character])[character.tag]

    # ---- synthesis ------------------------------------------------------------------------------------------
    def synthesize(self, text: str, settings: VoiceSettings, output_path: str) -> None:
        import re
        import subprocess
        import httpx

        v3 = "v3" in self.model
        if not v3:                                    # only v3 understands free-form direction tags
            text = re.sub(r"\[[^\]]*\]", " ", text)
        clean = " ".join(text.strip().strip('"\'').split()) or "..."
        voice_settings = {"stability": self.stability, "similarity_boost": 0.75}
        if not v3:
            voice_settings["speed"] = max(0.7, min(1.2, settings.speed or self.speed))
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        mp3 = f"{output_path}.temp.mp3"
        r = httpx.post(f"{self.BASE}/v1/text-to-speech/{settings.voice_name}",
                       params={"output_format": "mp3_44100_128"},
                       headers={**self._headers(), "Content-Type": "application/json"},
                       json={"text": clean, "model_id": self.model, "voice_settings": voice_settings},
                       timeout=120)
        if r.status_code != 200:
            hint = ""
            if r.status_code in (401, 402, 429) or "quota" in r.text.lower():
                hint = " (credits exhausted or plan limit: lines already rendered are cached, so rerun after topping up)"
            raise RuntimeError(f"ElevenLabs TTS failed ({r.status_code}): {r.text[:200]}{hint}")
        with open(mp3, "wb") as f:
            f.write(r.content)
        try:
            subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-i", mp3, "-ar", "24000", "-ac", "1", output_path],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        finally:
            if os.path.exists(mp3):
                os.remove(mp3)


class MockTTSDriver(BaseTTSDriver):
    """
    Mock TTS driver that produces 300ms of silent audio.
    Used for instant offline testing and CI workflows.
    """

    def resolve_voice(self, character: Character) -> VoiceSettings:
        return VoiceSettings(voice_name=f"mock-{character.tag}")

    def synthesize(self, text: str, settings: VoiceSettings, output_path: str) -> None:
        # Generate 300ms of silence
        silence = AudioSegment.silent(duration=300)
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        fmt = "wav" if output_path.endswith(".wav") else "mp3"
        silence.export(output_path, format=fmt)
