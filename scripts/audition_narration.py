"""
Compare the narrator read plain and read with its mood direction, on the tagged passages in the script.

For the first N tagged narration passages renders two files in the narrator's voice (same voice, same pace rules as
the full render): <node>_plain.wav and <node>_directed.wav in data/auditions/<story>_narration/. Run
scripts/tag_narration.py --write first so the script has tagged passages.

    uv run python scripts/audition_narration.py the_scandal [--count 6] [--voices elevenlabs]
"""
import argparse
import dataclasses
import json
import os
import sys

sys.path.insert(0, os.getcwd())
from dotenv import load_dotenv

load_dotenv(".env")

import imageio_ffmpeg, pydub
from pydub import AudioSegment

pydub.AudioSegment.converter = imageio_ffmpeg.get_ffmpeg_exe()

from src import pronunciation
from src.audio.pacing import line_speed
from src.audio.tts_driver import FishAudioTTSDriver
from src.models.schemas import Character, ScriptNode

ap = argparse.ArgumentParser()
ap.add_argument("story")
ap.add_argument("--count", type=int, default=6)
ap.add_argument("--voices", choices=["profile", "elevenlabs"], default="profile")
a = ap.parse_args()

chars = [Character(**json.loads(l)) for l in open(f"data/profiles/{a.story}.jsonl", encoding="utf-8") if l.strip()]
nodes = [ScriptNode(**json.loads(l)) for l in open(f"data/scripts/{a.story}.jsonl", encoding="utf-8") if l.strip()]
tagged = [n for n in nodes if n.node_type == "narration" and n.tts_text and n.tts_text != n.text]
if not tagged:
    sys.exit("no tagged narration in the script: run scripts/tag_narration.py --write first")
if a.voices == "elevenlabs":
    from src.audio.voice_designer import VoiceDesigner
    speaking = {n.speaker_tag for n in nodes}
    chars = [c for c in chars if c.tag in speaking or c.is_narrator or c.tag == "NARRATOR"]
    VoiceDesigner(a.story).design_cast(chars, log=print,
                                       story_text=open(f"data/cleaned/{a.story}.txt", encoding="utf-8").read(),
                                       model_name=os.environ["MODEL"])
driver = FishAudioTTSDriver()
voices = driver.assign_cast_voices(chars)
narr_tag = next((n.speaker_tag for n in nodes if n.node_type == "narration" and n.speaker_tag in voices), "NARRATOR")
respell = pronunciation.active(pronunciation.load(a.story))
out_dir = f"data/auditions/{a.story}_narration" + ("_designed" if a.voices == "elevenlabs" else "")
os.makedirs(out_dir, exist_ok=True)

# spread the sample over the story rather than taking the first few
step = max(1, len(tagged) // a.count)
for n in tagged[::step][: a.count]:
    for label, text, spd in (("plain", n.text, line_speed(None, None)),
                             ("directed", n.tts_text, line_speed(n.tts_text, n.emotion))):
        path = os.path.join(out_dir, f"{n.node_index:04d}_{label}.wav")
        driver.synthesize(pronunciation.apply(text, respell), dataclasses.replace(voices[narr_tag], speed=spd), path)
        seg = AudioSegment.from_file(path)
        if seg.dBFS != float("-inf"):
            seg = seg.apply_gain(-20.0 - seg.dBFS)
        seg.export(path, format="wav")
    print(f"[{n.node_index:3}] {n.tts_text[:100]}")
print(f"\nplain/directed pairs in {out_dir}/")
