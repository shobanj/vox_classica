"""Find and download the sounds named in a story's scene sheet (needs FREESOUND_API_KEY in .env).

    uv run python scripts/resolve_sounds.py the_retreat
    uv run python scripts/resolve_sounds.py the_retreat --redo    # forget earlier matches and search again
"""
import argparse
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv

load_dotenv(".env")

from src.audio.sound_library import SoundLibrary, llm_judge, resolve_sheet

ap = argparse.ArgumentParser()
ap.add_argument("story")
ap.add_argument("--redo", action="store_true", help="discard cached matches and downloads, then search again")
args = ap.parse_args()

path = f"data/scenes/{args.story}.json"
with open(path, encoding="utf-8") as f:
    sheet = json.load(f)

if args.redo:
    shutil.rmtree("data/sounds", ignore_errors=True)
    for s in sheet["scenes"]:
        s.pop("ambience_files", None)
    for e in sheet["effects"]:
        e.pop("file", None)

t0 = time.time()
lib = SoundLibrary(judge=llm_judge(os.environ["MODEL"]))
resolve_sheet(sheet, lib)
with open(path, "w", encoding="utf-8") as f:
    json.dump(sheet, f, indent=2, ensure_ascii=False)

amb = [x for s in sheet["scenes"] for x in s.get("ambience_files", [])]
fx = [e.get("file") for e in sheet["effects"]]
print(f"\nambience: {sum(1 for x in amb if x)}/{len(amb)} found   effects: {sum(1 for x in fx if x)}/{len(fx)} found"
      f"   ({time.time() - t0:.0f}s)")
print("sounds cached in data/sounds/, licences in data/sounds/credits.json")
