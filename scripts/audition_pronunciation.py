"""
Listen to the pronunciations in data/pronunciations/<story>.json before approving them.

For each term (new or changed since the last audition) this renders its sample sentence, with the respelling
substituted, in the voice of the character who says it, and writes data/auditions/<story>_pronunciation/<term>.wav.
Approved or not, the current respelling is used: this is how you test an edit. Nothing is changed in the table except
the `auditioned` field. Unchanged terms are skipped (and cost nothing).

    uv run python scripts/audition_pronunciation.py the_scandal [--all] [--only Paati,amma] [--voices elevenlabs]
Then set "status": "approved" for the ones that sound right.
"""
import argparse
import dataclasses
import json
import os
import re
import sys

sys.path.insert(0, os.getcwd())
from dotenv import load_dotenv

load_dotenv(".env")

import imageio_ffmpeg, pydub
from pydub import AudioSegment

pydub.AudioSegment.converter = imageio_ffmpeg.get_ffmpeg_exe()

from src import pronunciation
from src.audio.tts_driver import FishAudioTTSDriver
from src.models.schemas import Character, ScriptNode

ap = argparse.ArgumentParser()
ap.add_argument("story")
ap.add_argument("--all", action="store_true", help="render every term, not only new or changed ones")
ap.add_argument("--only", default="", help="comma-separated terms")
ap.add_argument("--voices", choices=["profile", "elevenlabs"], default="profile",
                help="elevenlabs = use the designed voices (cached; the profiles file is not changed)")
a = ap.parse_args()

table = pronunciation.load(a.story)
if not table:
    sys.exit(f"no table yet: run the pipeline once (Phase 3.8) to create {pronunciation.path_for(a.story)}")
chars = [Character(**json.loads(l)) for l in open(f"data/profiles/{a.story}.jsonl", encoding="utf-8") if l.strip()]
nodes = [ScriptNode(**json.loads(l)) for l in open(f"data/scripts/{a.story}.jsonl", encoding="utf-8") if l.strip()]
if a.voices == "elevenlabs":
    from src.audio.voice_designer import VoiceDesigner
    speaking = {n.speaker_tag for n in nodes}
    chars = [c for c in chars if c.tag in speaking or c.is_narrator or c.tag == "NARRATOR"]
    VoiceDesigner(a.story).design_cast(chars, log=print,
                                       story_text=open(f"data/cleaned/{a.story}.txt", encoding="utf-8").read(),
                                       model_name=os.environ["MODEL"])
driver = FishAudioTTSDriver()
voices = driver.assign_cast_voices(chars)
only = {t.strip() for t in a.only.split(",") if t.strip()}
out_dir = f"data/auditions/{a.story}_pronunciation" + ("_designed" if a.voices == "elevenlabs" else "")
os.makedirs(out_dir, exist_ok=True)

done = 0
for term, e in table.items():
    if only and term not in only:
        continue
    respell = (e.get("respelling") or "").strip()
    if not respell:
        continue
    if not a.all and not only and e.get("auditioned") == respell:
        continue
    tag = e.get("speaker") if e.get("speaker") in voices else "NARRATOR"
    if tag not in voices:
        print(f"{term:16} no voice for {e.get('speaker')}, skipped")
        continue
    text = pronunciation.apply(e.get("sample") or term, {term: respell})
    path = os.path.join(out_dir, f"{re.sub(r'[^A-Za-z0-9]+', '_', term)}.wav")
    driver.synthesize(text, dataclasses.replace(voices[tag], speed=0.99), path)
    seg = AudioSegment.from_file(path)
    if seg.dBFS != float("-inf"):
        seg = seg.apply_gain(-20.0 - seg.dBFS)
    seg.export(path, format="wav")
    e["auditioned"] = respell
    pronunciation.save(a.story, table)             # saved as we go, so an interrupted run keeps its progress
    done += 1
    print(f"{term:16} -> {respell:20} [{e.get('status')}] {text[:70]}")

print(f"\n{done} rendered into {out_dir}/. Set \"status\": \"approved\" in {pronunciation.path_for(a.story)} for the good ones.")
