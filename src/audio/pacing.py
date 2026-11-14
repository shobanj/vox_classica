"""
Emotion-driven pacing: how much faster or slower than the base speaking speed a line should be read.

A line's direction tags (e.g. '[sobbing][heartbroken]', '[furious]', '[quietly wistful]') and its emotion
label decide the factor. The first tag that matches wins; intensity words push it further.
"""
import os
import re

# keyword -> speed factor (1.0 = base speed). Sorted so more specific words are checked first.
SLOW = {
    "sobbing": 0.80, "crying": 0.82, "heartbroken": 0.80, "grief": 0.82, "mourning": 0.82, "despair": 0.83,
    "sad": 0.86, "wistful": 0.88, "melanchol": 0.86, "sorrow": 0.84, "solemn": 0.88, "somber": 0.88,
    "tender": 0.90, "whisper": 0.88, "hushed": 0.88, "trembling": 0.90, "hesitant": 0.88, "weary": 0.86,
    "ominous": 0.88, "slow": 0.86, "sigh": 0.92, "gentle": 0.92, "soft": 0.92, "warm": 0.95, "nostalg": 0.90,
    "defeated": 0.86, "resigned": 0.88, "resignation": 0.86, "reflective": 0.90, "longing": 0.88,
    "loss": 0.86, "crushed": 0.84, "dismay": 0.90, "bleak": 0.86, "aching": 0.86, "yearning": 0.88,
    "poignant": 0.90, "bittersweet": 0.90, "alienation": 0.90, "stunned": 0.90, "frozen": 0.90,
    "heavy": 0.90, "calm": 0.95, "wary": 0.95, "grateful": 0.95, "awe": 0.92, "reverent": 0.90,
    "peaceful": 0.93, "fulfilled": 0.95, "regret": 0.88, "lonely": 0.88, "quiet voice": 0.93,
}
FAST = {
    "furious": 1.12, "screaming": 1.12, "shouting": 1.08, "angry": 1.08, "enraged": 1.12, "outraged": 1.10,
    "terrified": 1.12, "panic": 1.12, "frantic": 1.12, "anxious": 1.08, "nervous": 1.06, "scared": 1.08,
    "overjoyed": 1.10, "excited": 1.10, "joyful": 1.06, "happy": 1.04, "thrilled": 1.10, "eager": 1.06,
    "hurry": 1.10, "urgent": 1.10, "tense": 1.05, "sarcastic": 1.02, "playful": 1.04, "amused": 1.02,
    "indignant": 1.08, "agitated": 1.08, "impatient": 1.08,
    "frustrated": 1.06, "fierce": 1.06, "sharp": 1.05, "insistent": 1.04, "joy": 1.06, "anticipation": 1.05,
    "bitter": 1.02, "pointed": 1.03, "piercing": 1.06, "loud voice": 1.06, "strained": 1.03, "ironic": 1.02,
}
INTENSIFIERS = ("very", "extremely", "deeply", "utterly", "trembling with", "heavy with")
# Speaking speed runs between these bounds: the most subdued lines (grief, whispers) get SPEED_MIN, the most
# agitated (fury, panic, elation) get SPEED_MAX, and neutral lines sit midway. Override in .env.
SPEED_MIN = float(os.getenv("SPEED_MIN", "0.94"))
SPEED_MAX = float(os.getenv("SPEED_MAX", "1.04"))

_TAG = re.compile(r"\[([^\]]+)\]")


def speed_factor(tts_text: str | None, emotion: str | None) -> float:
    """Raw emotional pace of a line: <1 subdued, >1 agitated, 1.0 if nothing in the direction calls for a change."""
    cues = [c.lower() for c in _TAG.findall(tts_text or "")]
    if emotion and emotion.lower() != "neutral":
        cues.append(emotion.lower())
    for cue in cues:
        for table in (SLOW, FAST):
            for word, f in table.items():
                if word in cue:
                    boost = 0.04 if any(i in cue for i in INTENSIFIERS) else 0.0
                    return f - boost if f < 1.0 else f + boost
    return 1.0


def line_speed(tts_text: str | None, emotion: str | None) -> float:
    """Final speaking speed for a line, within [SPEED_MIN, SPEED_MAX] (rounded so equal lines share cache entries)."""
    f = speed_factor(tts_text, emotion)
    # map the raw pace to -1 (most subdued, about 0.78) .. +1 (most agitated, about 1.16)
    e = max(-1.0, (f - 1.0) / 0.22) if f < 1.0 else min(1.0, (f - 1.0) / 0.16)
    mid, half = (SPEED_MIN + SPEED_MAX) / 2, (SPEED_MAX - SPEED_MIN) / 2
    return round(mid + e * half, 2)
