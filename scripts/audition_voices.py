"""
Audition the voices assigned to a story's characters before running the full render.

Renders ONE short line per character (a real line from the script, with its emotion tags) through the
same Fish path and voice assignments the full run uses, levels the loudness, and writes
data/auditions/<story>/<NN>_<name>.wav plus a combined audition.wav with a spoken-order cast reel.

Usage: uv run python scripts/audition_voices.py [STORY] [--only TAG,TAG] [--max-words N]
"""
import argparse, json, os, re, sys

sys.path.insert(0, os.getcwd())
from dotenv import load_dotenv
load_dotenv(".env")

import imageio_ffmpeg, pydub
from pydub import AudioSegment
pydub.AudioSegment.converter = imageio_ffmpeg.get_ffmpeg_exe()

from src.models.schemas import Character, ScriptNode
import dataclasses
from src.audio.tts_driver import FishAudioTTSDriver
from src.audio.pacing import line_speed

ap = argparse.ArgumentParser()
ap.add_argument("story", nargs="?", default="the_retreat")
ap.add_argument("--only", default="", help="comma-separated tags, e.g. NARRATOR,CHARACTER_1")
ap.add_argument("--max-words", type=int, default=28)
ap.add_argument("--voices", choices=["profile", "elevenlabs"], default="profile",
                help="profile = the references stored in the profiles (Common Voice); elevenlabs = designed voices")
a = ap.parse_args()

chars = [Character(**json.loads(l)) for l in open(f"data/profiles/{a.story}.jsonl", encoding="utf-8")]
nodes = [ScriptNode(**json.loads(l)) for l in open(f"data/scripts/{a.story}.jsonl", encoding="utf-8")]
only = {t.strip().upper() for t in a.only.split(",") if t.strip()}

out_dir = f"data/auditions/{a.story}"
if a.voices == "elevenlabs":      # designed voices (cached after the first run); the profiles file is not changed
    from src.audio.voice_designer import VoiceDesigner
    speaking = {n.speaker_tag for n in nodes}
    chars = [c for c in chars if c.tag in speaking or c.is_narrator or c.tag == "NARRATOR"]
    VoiceDesigner(a.story).design_cast(
        chars, log=print, story_text=open(f"data/cleaned/{a.story}.txt", encoding="utf-8").read(),
        model_name=os.environ["MODEL"])
    out_dir += "_designed"
driver = FishAudioTTSDriver()
voices = driver.assign_cast_voices(chars)
os.makedirs(out_dir, exist_ok=True)


def pick_line(tag: str) -> ScriptNode | None:
    """The most emotive line of a speaker that is short enough: prefer lines that carry tags."""
    mine = [n for n in nodes if n.speaker_tag == tag and 4 <= len(n.text.split()) <= a.max_words]
    if not mine:
        mine = [n for n in nodes if n.speaker_tag == tag]
    if not mine:
        return None
    return max(mine, key=lambda n: (bool(n.tts_text and n.tts_text != n.text), len(n.text.split())))


reel = AudioSegment.empty()
print(f"{'speaker':22} {'voice folder':32} line")
for i, c in enumerate(chars, 1):
    if only and c.tag.upper() not in only:
        continue
    node = pick_line(c.tag)
    if node is None or c.tag not in voices:
        print(f"{c.canonical_name[:21]:22} (no lines in script - skipped)")
        continue
    text = node.tts_text or node.text
    path = os.path.join(out_dir, f"{i:02d}_{re.sub(r'[^A-Za-z0-9]+', '_', c.canonical_name).strip('_')}.wav")
    spd = line_speed(node.tts_text, node.emotion)
    driver.synthesize(text, dataclasses.replace(voices[c.tag], speed=spd), path)
    seg = AudioSegment.from_file(path)
    if seg.dBFS != float("-inf"):
        seg = seg.apply_gain(-20.0 - seg.dBFS)          # same target level as the final mix
    seg.export(path, format="wav")
    reel += seg + AudioSegment.silent(duration=900)
    folder = os.path.basename(os.path.dirname(c.base_voice_profile.reference_audio_path))
    print(f"{c.canonical_name[:21]:22} {folder:32} speed {spd:.2f} {text[:60]}")

reel.export(os.path.join(out_dir, "audition_reel.wav"), format="wav")
print(f"\nfiles in {out_dir}/ (audition_reel.wav = every voice in order)")
