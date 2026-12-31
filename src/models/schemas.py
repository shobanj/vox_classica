from __future__ import annotations
from typing import Literal
from pydantic import BaseModel, Field


class ScriptNode(BaseModel):
    """A single tagged segment of the story script — either narration or dialogue."""
    node_index: int
    line_id: str = ""                         # permanent id (node_index is only the current position)
    speaker_tag: str                          # CHARACTER_1, NARRATOR, etc.
    speaker_name: str                         # Canonical name for display / TTS lookup
    node_type: Literal["narration", "dialogue"]
    text: str                                 # The verbatim text of this segment
    tts_text: str | None = None               # Text with emotion/prosody/voice tags for TTS
    emotion: str | None = None                # Primary emotion detected (e.g. angry, sad, nervous)
    voice_tags: list[str] = Field(default_factory=list) # Acoustic tags (e.g. ['[sigh]', '[pause]'])
    # --- Structural metadata (for audio pacing) ---
    paragraph_index: int = 0                  # Which paragraph this node came from
    is_paragraph_start: bool = False          # True for the first node of each paragraph
    is_paragraph_end: bool = False            # True for the last node of each paragraph
    chapter_index: int = 0                    # Which chapter (0 if story has no chapters)
    is_chapter_start: bool = False            # True for the first node of a new chapter


class RawCharacterSighting(BaseModel):
    """A single character mention discovered in one sliding window chunk."""
    name: str
    aliases: list[str] = Field(default_factory=list)
    role_hint: str = ""          # e.g. "protagonist", "minor", "narrator"
    notes: str = ""              # any text clues about the character


class DiscoveredCharacter(BaseModel):
    """
    A deduplicated character produced after merging all sightings.
    Assigned a stable short tag used throughout the rest of the pipeline.
    """
    tag: str                     # e.g. CHARACTER_1, CHARACTER_2, NARRATOR
    canonical_name: str
    aliases: list[str] = Field(default_factory=list)
    role: str = ""               # protagonist | antagonist | supporting | narrator
    is_narrator: bool = False
    is_active_participant: bool = True   # False = only mentioned/referenced in passing
    first_seen_line: int = 0
    notes: str = ""


class VoiceProfile(BaseModel):
    """Voice attributes used to select a TTS voice for a character."""
    gender: Literal["male", "female", "unknown"] = "unknown"
    age_range: str = ""          # e.g. "young_adult (18-30)"
    accent: str = ""             # e.g. "british_rp", "american_neutral"
    social_class: str = ""       # working | middle | upper
    speech_style: str = ""       # formal | informal | terse | verbose
    temperament: str = ""        # calm | anxious | commanding | gentle
    physical_voice_notes: str = ""
    # --- Parler-TTS & Seed Voice Generation ---
    parler_description: str = "" # Natural language voice description prompt for Parler-TTS
    seed_dialogue: str = ""      # Characteristic line from the text used to synthesize the seed voice
    reference_audio_path: str = "" # Path to generated .wav reference audio on disk
    same_voice_as: str = ""      # Character tag whose voice this character shares (first-person narrator)
    age_estimate: int = 0        # best estimate of the age in years (0 = unknown)
    age_basis: str = ""          # what the estimate rests on, e.g. "says she is 79"
    relationships: str = ""      # e.g. "mother of Sudhakar; grandmother of Abinaya"
    voice_locked: bool = False   # keep this voice: nothing picks or designs another
    inferred: str = ""           # fields filled by inference rather than stated in the text, and why


class CharacterVariant(BaseModel):
    """A sparse override of the base VoiceProfile for a specific scene context."""
    variant_name: str
    trigger: str                 # Scene/context description that activates this variant
    overrides: dict = Field(default_factory=dict)


class Character(BaseModel):
    """
    Full character record combining discovery metadata and voice profile.
    Produced after Phase 2.2 (profiling) completes.
    """
    tag: str
    canonical_name: str
    aliases: list[str] = Field(default_factory=list)
    role: str = ""
    is_narrator: bool = False
    base_voice_profile: VoiceProfile = Field(default_factory=VoiceProfile)
    variants: list[CharacterVariant] = Field(default_factory=list)
