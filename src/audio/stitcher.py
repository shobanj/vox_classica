import dataclasses
import hashlib
import os
import subprocess
from typing import Optional, Callable
import imageio_ffmpeg
import pydub
from pydub import AudioSegment
from rich.console import Console

console = Console()

# Configure pydub to use imageio-ffmpeg bundled binary
pydub.AudioSegment.converter = imageio_ffmpeg.get_ffmpeg_exe()

from src.models.schemas import ScriptNode, Character
from src.audio.tts_driver import BaseTTSDriver, VoiceSettings
from src.audio.pacing import line_speed
from src.extractors.script_enricher import polish
from src import pronunciation
from src.extractors.script_enricher import ENRICH_NARRATION


class AudioStitcher:
    """
    Renders individual script nodes via TTS and stitches them together,
    applying natural pause durations based on paragraph and chapter boundaries.
    """

    def __init__(
        self,
        tts_driver: BaseTTSDriver,
        intra_paragraph_pause_ms: int = 400,
        paragraph_pause_ms: int = 1100,
        chapter_pause_ms: int = 2400,
    ):
        self.tts_driver = tts_driver
        self.intra_paragraph_pause_ms = intra_paragraph_pause_ms
        self.paragraph_pause_ms = paragraph_pause_ms
        self.chapter_pause_ms = chapter_pause_ms
        self.ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

    def _resolve_character_voices(
        self, characters: list[Character]
    ) -> dict[str, tuple[Optional[Character], VoiceSettings]]:
        """Pre-resolve distinct VoiceSettings across the entire cast."""
        if hasattr(self.tts_driver, "assign_cast_voices"):
            settings_map = self.tts_driver.assign_cast_voices(characters)
        else:
            settings_map = {c.tag: self.tts_driver.resolve_voice(c) for c in characters}

        char_by_tag = {c.tag: c for c in characters}
        resolved: dict[str, tuple[Optional[Character], VoiceSettings]] = {}
        for tag, settings in settings_map.items():
            resolved[tag] = (char_by_tag.get(tag), settings)

        # Fallback for generic NARRATOR if not explicitly in characters list
        if "NARRATOR" not in resolved:
            narrator_char = Character(
                tag="NARRATOR",
                canonical_name="Narrator",
                role="narrator",
                is_narrator=True,
            )
            resolved["NARRATOR"] = (
                narrator_char,
                self.tts_driver.resolve_voice(narrator_char),
            )

        return resolved

    TARGET_DBFS = -20.0       # speech level every voice is brought to (RMS dBFS)
    MAX_SPEAKER_GAIN_DB = 15.0
    MAX_NODE_TRIM_DB = 4.0

    def _normalize_loudness(
        self, loaded: list[tuple[ScriptNode, AudioSegment]]
    ) -> list[tuple[ScriptNode, AudioSegment]]:
        """
        Gives every speaker the same average loudness (one gain per speaker, so a character's own
        whispers/shouts keep their relative dynamics), then trims lines that are still far off the
        target by up to a few dB so no single line jumps out.
        """
        import math
        from collections import defaultdict

        energy: dict[str, float] = defaultdict(float)   # duration-weighted mean power per speaker
        weight: dict[str, float] = defaultdict(float)
        for node, clip in loaded:
            if len(clip) < 50 or clip.dBFS == float("-inf"):
                continue
            energy[node.speaker_tag] += (10 ** (clip.dBFS / 10)) * len(clip)
            weight[node.speaker_tag] += len(clip)

        speaker_gain: dict[str, float] = {}
        for tag, w in weight.items():
            level = 10 * math.log10(energy[tag] / w)
            g = max(-self.MAX_SPEAKER_GAIN_DB, min(self.MAX_SPEAKER_GAIN_DB, self.TARGET_DBFS - level))
            speaker_gain[tag] = g
            console.print(f"  [dim]loudness {tag}: {level:.1f} dBFS -> {g:+.1f} dB[/dim]")

        out = []
        for node, clip in loaded:
            if len(clip) < 50 or clip.dBFS == float("-inf"):
                out.append((node, clip))
                continue
            g = speaker_gain.get(node.speaker_tag, 0.0)
            residual = self.TARGET_DBFS - (clip.dBFS + g)          # how far this line still is from target
            trim = max(-self.MAX_NODE_TRIM_DB, min(self.MAX_NODE_TRIM_DB, residual * 0.5))
            out.append((node, clip.apply_gain(g + trim)))
        return out

    def render_and_stitch(
        self,
        story_name: str,
        script_nodes: list[ScriptNode],
        characters: list[Character],
        output_dir: str = "data/output",
        progress_callback: Optional[Callable[[str, int, int], None]] = None,
        force: bool = False,
        sheet: Optional[dict] = None,
        pronunciation_story: Optional[str] = None,       # the book's table when story_name is one part of it
        metadata: Optional[dict] = None,                  # title, album, author, part, parts, cover, comment (MP3 tags)
    ) -> tuple[str, str]:
        """
        Synthesizes all nodes (with per-node caching) and stitches them with
        contextual silence into master WAV and MP3 deliverables.
        Returns (wav_output_path, mp3_output_path).
        """
        os.makedirs(output_dir, exist_ok=True)
        name = self.tts_driver.__class__.__name__
        driver_slug = "fish" if "FishAudio" in name else "elevenlabs" if "ElevenLabs" in name else "edge"
        cache_dir = os.path.join(output_dir, "cache", story_name, driver_slug)
        os.makedirs(cache_dir, exist_ok=True)

        voice_map = self._resolve_character_voices(characters)
        total_nodes = len(script_nodes)
        respell = pronunciation.active(pronunciation.load(pronunciation_story or story_name))

        clip_paths: list[str] = []

        # 1. Synthesize each node with cache check
        for idx, node in enumerate(script_nodes):
            # Resolve speaker voice once; include speaker tag and last 8 chars of voice name/hash in filename
            # so cache is automatically busted whenever the voice assignment changes
            char_tuple = voice_map.get(node.speaker_tag) or voice_map.get("NARRATOR")
            _, settings = char_tuple
            clean_hash = settings.voice_name[-8:] if len(settings.voice_name) >= 8 else settings.voice_name
            voice_slug = f"{node.speaker_tag.lower()}_{clean_hash}"
            # Pace follows the line's emotion (sad/tender slower, angry/excited faster); per-line speed and the
            # directed text are part of the cache key so a retagged or re-paced line is never served stale
            base_speed = getattr(self.tts_driver, "speed", None)
            is_narration = node.node_type == "narration"
            # narration carries a mood tag only where the narrator was directed to feel something (selective mode);
            # with ENRICH_NARRATION=off it is read plain at a steady pace, even if an older script has tags
            directed = (not is_narration) or (ENRICH_NARRATION and node.tts_text and node.tts_text != node.text)
            text_for_tts = node.tts_text if (directed and node.tts_text) else node.text
            if base_speed:
                line_spd = line_speed(node.tts_text, node.emotion) if directed else line_speed(None, None)
                settings = dataclasses.replace(settings, speed=line_spd)
                speed_slug = f"_s{int(round(line_spd * 100))}"
            else:
                speed_slug = ""
            text_for_tts = polish(text_for_tts)                           # at most two cues in a row; laughs/scoffs mid-line
            text_for_tts = pronunciation.apply(text_for_tts, respell)     # approved respellings only
            sampling = getattr(self.tts_driver, "_sampling", lambda: {})()
            model_slug = getattr(self.tts_driver, "model", "") or ""
            if model_slug and hasattr(self.tts_driver, "_sampling"):      # another model is another voice: never reuse its clips
                speed_slug += "_m" + hashlib.md5(model_slug.encode()).hexdigest()[:4]
            if sampling:                                                  # a different temperature is a different take
                speed_slug += "_t" + "".join(f"{int(round(v * 100))}" for v in sampling.values())
            text_slug = hashlib.md5(text_for_tts.encode("utf-8")).hexdigest()[:6]
            node_wav_path = os.path.join(
                cache_dir, f"node_{node.node_index:04d}_{voice_slug}{speed_slug}_{text_slug}.wav")

            if force or not os.path.exists(node_wav_path) or os.path.getsize(node_wav_path) == 0:
                if progress_callback:
                    progress_callback(
                        f"Synthesizing {idx + 1}/{total_nodes} ({node.speaker_name})...",
                        idx + 1,
                        total_nodes,
                    )
                text_to_synthesize = text_for_tts
                self.tts_driver.synthesize(text_to_synthesize, settings, node_wav_path)

            clip_paths.append(node_wav_path)

        if progress_callback:
            progress_callback("Stitching audio nodes with structural pauses...", total_nodes, total_nodes)

        # 2. Load clips, then level loudness so no voice is much louder/quieter than another
        loaded: list[tuple[ScriptNode, AudioSegment]] = []
        for node, clip_path in zip(script_nodes, clip_paths):
            try:
                loaded.append((node, AudioSegment.from_file(clip_path, format="wav")))
            except Exception as e:
                console.print(f"[yellow]Warning: Could not load {clip_path}: {e}[/yellow]")
        loaded = self._normalize_loudness(loaded)

        # 3. Build the master: speech with structural pauses, plus effects and ambience when a scene sheet is given
        def pause_after(idx: int, node: ScriptNode) -> int:
            if node.is_chapter_start and idx > 0:
                return self.chapter_pause_ms
            if node.is_paragraph_end:
                return self.paragraph_pause_ms
            return self.intra_paragraph_pause_ms

        from src.audio.soundscape import assemble
        from src.audio import mastering
        spans: dict[int, tuple[int, int]] = {}
        master_audio = assemble(loaded, pause_after, sheet, log=lambda m: console.print(f"[dim]{m}[/dim]"),
                                spans_out=spans)
        total_ms = len(master_audio)

        def headroom(audio):                                  # fallback: just keep 1 dB so the mix never clips
            if len(audio) and audio.max_dBFS > -1.0:
                audio = audio.apply_gain(-1.0 - audio.max_dBFS)
            return audio

        # 4. Export the WAV deliverable, loudness-mastered so every part plays at the same level
        wav_path = os.path.join(output_dir, f"{story_name}.wav")
        mastered = False
        if mastering.MASTER and total_ms:
            raw = wav_path + ".premaster.wav"
            try:
                master_audio.export(raw, format="wav")
                stats = mastering.master(self.ffmpeg_exe, raw, wav_path, master_audio.frame_rate)
                mastered = True
                console.print(f"  [dim]mastered: {stats['before']:.1f} -> {stats['after']:.1f} LUFS, "
                              f"true peak {stats['true_peak']:.1f} dBTP[/dim]")
            except Exception as e:
                console.print(f"[yellow]Warning: mastering failed ({str(e)[:120]}); using plain headroom[/yellow]")
            finally:
                if os.path.exists(raw):
                    os.remove(raw)
        if not mastered:
            headroom(master_audio).export(wav_path, format="wav")

        # 5. Export the MP3 deliverable with tags, chapter markers (one per scene) and cover art
        mp3_path = os.path.join(output_dir, f"{story_name}.mp3")
        meta = metadata or {}
        try:
            chapters = mastering.chapters_for(script_nodes, spans, total_ms, sheet)
            tags = mastering.tags_for(meta.get("title") or story_name, meta.get("album") or story_name,
                                      meta.get("author", ""), meta.get("part", 0), meta.get("parts", 0),
                                      meta.get("comment", ""))
            mastering.encode_mp3(self.ffmpeg_exe, wav_path, mp3_path, tags, chapters, meta.get("cover", ""),
                                 bitrate=os.getenv("MP3_BITRATE", "192k"))
            console.print(f"  [dim]MP3: {len(chapters)} chapter marker(s)"
                          f"{', cover art' if meta.get('cover') and os.path.exists(meta['cover']) else ''}[/dim]")
        except Exception as e:
            console.print(f"[yellow]Warning: Could not encode MP3 deliverable: {str(e)[:200]}[/yellow]")

        return wav_path, mp3_path
