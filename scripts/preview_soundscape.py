"""Mix a slice of a story with its ambience and sound effects, using speech clips that are already cached
(no TTS calls). Writes data/auditions/<story>/soundscape_preview.wav and a speech-only copy to compare.

    uv run python scripts/preview_soundscape.py the_retreat --nodes 0-31
"""
import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv

load_dotenv(".env")

import imageio_ffmpeg
import pydub
from pydub import AudioSegment

pydub.AudioSegment.converter = imageio_ffmpeg.get_ffmpeg_exe()

from src.audio.soundscape import assemble
from src.models.schemas import ScriptNode

ap = argparse.ArgumentParser()
ap.add_argument("story")
ap.add_argument("--nodes", default="0-31", help="node range, e.g. 0-31")
args = ap.parse_args()
lo, hi = (int(x) for x in args.nodes.split("-"))

with open(f"data/scripts/{args.story}.jsonl", encoding="utf-8") as f:
    all_nodes = [ScriptNode(**json.loads(line)) for line in f if line.strip()]
nodes = [n for n in all_nodes if lo <= n.node_index <= hi]
with open(f"data/scenes/{args.story}.json", encoding="utf-8") as f:
    sheet = json.load(f)
from src.audio.staging import assign_positions
assign_positions(sheet, all_nodes)            # in memory only; the pipeline saves them into the sheet

loaded = []
for n in nodes:
    files = sorted(glob.glob(f"data/output/cache/{args.story}/fish/node_{n.node_index:04d}_*.wav"),
                   key=os.path.getmtime)
    if not files:
        continue
    clip = AudioSegment.from_file(files[-1])
    if clip.dBFS != float("-inf"):
        clip = clip.apply_gain(-20.0 - clip.dBFS)        # stand-in for the stitcher's per-speaker levelling
    loaded.append((n, clip))
if not loaded:
    sys.exit("No cached speech clips found; run the story once with --tts fish-audio first.")


def pause_after(idx, node):
    return 1100 if node.is_paragraph_end else 400


out_dir = f"data/auditions/{args.story}"
os.makedirs(out_dir, exist_ok=True)
mixed = assemble(loaded, pause_after, sheet)
mixed.export(f"{out_dir}/soundscape_preview.wav", format="wav")
os.environ["SOUNDS"] = "0"
import src.audio.soundscape as sc          # speech-only copy for comparison
sc.assemble(loaded, pause_after, None).export(f"{out_dir}/speech_only_preview.wav", format="wav")
print(f"{len(loaded)} lines, {len(mixed) / 1000:.0f}s -> {out_dir}/soundscape_preview.wav")
