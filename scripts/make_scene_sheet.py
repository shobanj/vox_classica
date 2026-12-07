"""Build (or rebuild) the scene sheet for a story without running the rest of the pipeline.

    uv run python scripts/make_scene_sheet.py the_retreat
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv

load_dotenv(".env")

from src.extractors.scene_director import build_scene_sheet
from src.models.schemas import ScriptNode

ap = argparse.ArgumentParser()
ap.add_argument("story")
args = ap.parse_args()

with open(f"data/scripts/{args.story}.jsonl", encoding="utf-8") as f:
    nodes = [ScriptNode(**json.loads(line)) for line in f if line.strip()]
by_index = {n.node_index: n for n in nodes}

sheet = build_scene_sheet(nodes, os.environ["MODEL"], progress_callback=lambda m, *_: print(m))
sheet = {"node_count": len(nodes), **sheet}
out = f"data/scenes/{args.story}.json"
os.makedirs(os.path.dirname(out), exist_ok=True)
with open(out, "w", encoding="utf-8") as f:
    json.dump(sheet, f, indent=2, ensure_ascii=False)

print(f"\n{len(sheet['scenes'])} scenes, {len(sheet['effects'])} effects -> {out}\n")
for s in sheet["scenes"]:
    print(f"Scene {s['id']}: nodes {s['start']}-{s['end']} | {s['place']} | {s['time']} | {s['setting']} | "
          f"ambience: {'; '.join(s['ambience']) or '(none)'}")
print()
for e in sheet["effects"]:
    n = by_index[e["node"]]
    print(f"Node {e['node']} [{e['position']}] {e['sound']!r}   <- {n.text[:90]}")
