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
import re
import shutil
import sys

sys.path.insert(0, os.getcwd())
from dotenv import load_dotenv

load_dotenv(".env")

from src import narrators
from src.extractors import script_enricher
from src.models.schemas import Character, ScriptNode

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
    # a part of a longer book ("dracula_part_10"): letters and diary entries written by a character are performed
    # like dialogue (a mood per sentence), the rest of the narration gets the restrained narrator treatment
    performed: set[int] = set()
    m = re.match(r"^(.*)_part_(\d+)$", a.story)
    book = m.group(1) if m else a.story
    book_path = f"data/cleaned/{book}.txt"
    part_path = f"data/parts/{book}/part_{int(m.group(2)):02d}.txt" if m else book_path
    profiles = f"data/profiles/{book}.jsonl"
    if os.path.exists(book_path) and os.path.exists(part_path) and os.path.exists(profiles):
        chars = [Character(**json.loads(l)) for l in open(profiles, encoding="utf-8") if l.strip()]
        whole = open(book_path, encoding="utf-8").read()
        entries, _ = narrators.refresh(book, whole, chars)
        performed = narrators.performed_indices(nodes, entries, whole, open(part_path, encoding="utf-8").read(), chars)
        print(f"{len(performed)} passages are written by a character and will be directed like dialogue")
    script_enricher.ScriptEnricher(os.environ["MODEL"]).enrich_script(
        nodes, performed=performed, only_performed=True,
        progress_callback=lambda msg, c, t: print(f"\r{msg}", end="", flush=True))
    print()

tagged = [n for n in narr if n.tts_text and n.tts_text != n.text]
from src.llm import STATS
print(f"{len(tagged)} of {len(narr)} narration passages tagged (mode: {script_enricher.NARRATION_MODE}); "
      f"{STATS['calls']} model calls\n")
for n in tagged:
    print(f"[{n.node_index:3}] {n.speaker_name[:10]}: {n.tts_text[:260]}")

if a.write:
    shutil.copyfile(path, path + ".bak")
    with open(path, "w", encoding="utf-8") as f:
        for n in nodes:
            f.write(n.model_dump_json() + "\n")
    print(f"\nsaved to {path} (previous version: {path}.bak)")
else:
    print("\n(dry run: nothing saved; add --write to apply)")
