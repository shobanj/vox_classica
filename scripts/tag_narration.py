"""
Direct the narrator for a story whose script already exists, without redoing dialogue or anything else.

Asks the LLM which narration passages should carry a mood (selective mode: about a quarter, the strongest moments;
see ENRICH_NARRATION and NARRATION_TAG_FRACTION in .env.example) and shows them. Dialogue lines are untouched.

    uv run python scripts/tag_narration.py the_scandal            # dry run: list the tagged passages
    uv run python scripts/tag_narration.py the_scandal --write    # save (the old script is kept as <story>.jsonl.bak)
    uv run python scripts/tag_narration.py the_scandal --clear --write   # remove all narration tags

Edit data/scripts/<story>.jsonl by hand afterwards if you like: a narration node's tts_text is "[mood] original text".
"""
import argparse
import json
import os
import shutil
import sys

sys.path.insert(0, os.getcwd())
from dotenv import load_dotenv

load_dotenv(".env")

from src.extractors import script_enricher
from src.models.schemas import ScriptNode

ap = argparse.ArgumentParser()
ap.add_argument("story")
ap.add_argument("--write", action="store_true")
ap.add_argument("--clear", action="store_true", help="remove narration tags instead of adding them")
a = ap.parse_args()

path = f"data/scripts/{a.story}.jsonl"
nodes = [ScriptNode(**json.loads(l)) for l in open(path, encoding="utf-8") if l.strip()]
narr = [n for n in nodes if n.node_type == "narration"]

if a.clear:
    for n in narr:
        n.tts_text, n.emotion = n.text, "neutral"
else:
    script_enricher.ScriptEnricher(os.environ["MODEL"])._enrich_narration(
        nodes, progress_callback=lambda m, c, t: print(f"\r{m}", end="", flush=True))
    print()

tagged = [n for n in narr if n.tts_text and n.tts_text != n.text]
print(f"{len(tagged)} of {len(narr)} narration passages tagged (mode: {script_enricher.NARRATION_MODE})\n")
for n in tagged:
    print(f"[{n.node_index:3}] {n.tts_text[:110]}")

if a.write:
    shutil.copyfile(path, path + ".bak")
    with open(path, "w", encoding="utf-8") as f:
        for n in nodes:
            f.write(n.model_dump_json() + "\n")
    print(f"\nsaved to {path} (previous version: {path}.bak)")
else:
    print("\n(dry run: nothing saved; add --write to apply)")
