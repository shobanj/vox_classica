"""Mix a slice of a story with its ambience and sound effects, using speech clips that are already cached
(no TTS calls). Writes data/auditions/<story>/soundscape_preview.wav and a speech-only copy to compare.

    uv run python scripts/preview_soundscape.py the_retreat --nodes 0-31
"""
import argparse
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

from src import lines
from src.audio import clips
from src.audio.soundscape import assemble

ap = argparse.ArgumentParser()
ap.add_argument("story")
ap.add_argument("--nodes", default="0-31", help="node range, e.g. 0-31")
args = ap.parse_args()
lo, hi = (int(x) for x in args.nodes.split("-"))

all_nodes = lines.load_script(f"data/scripts/{args.story}.jsonl")
nodes = [n for n in all_nodes if lo <= n.node_index <= hi]
sheet = lines.load_sheet(f"data/scenes/{args.story}.json", all_nodes)
from src.audio.staging import assign_positions
assign_positions(sheet, all_nodes)            # in memory only; the pipeline saves them into the sheet

index = clips.index_path("data/output", args.story, "fish")      # written by each render
by_line = json.load(open(index, encoding="utf-8")) if os.path.exists(index) else {}

loaded = []
for n in nodes:
    path = by_line.get(n.line_id)
    if not path or not os.path.exists(path):
        continue
    clip = AudioSegment.from_file(path)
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
