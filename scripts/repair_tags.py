"""Re-apply directions the model returned but the old check discarded (voice_tags exist but tts_text carries no mood cue).
Usage: uv run python scripts/repair_tags.py dracula          # every part of a book, or a unit like dracula_part_11
No LLM calls; a .bak copy of each changed script is kept."""
import glob, json, os, shutil, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.extractors.script_enricher import apply_voice_tags, lacks_directions

name = sys.argv[1]
files = sorted(glob.glob(f"data/scripts/{name}_part_*.jsonl")) or [f"data/scripts/{name}.jsonl"]
for f in files:
    rows = [json.loads(l) for l in open(f, encoding="utf-8") if l.strip()]
    fixed = 0
    for r in rows:
        if r.get("voice_tags") and r.get("node_type") == "dialogue" and lacks_directions(r.get("tts_text") or ""):
            base = r.get("tts_text") or r["text"]
            new = apply_voice_tags(base, r["voice_tags"])
            if new != base:
                r["tts_text"], fixed = new, fixed + 1
    if fixed:
        shutil.copyfile(f, f + ".bak")
        with open(f, "w", encoding="utf-8") as o:
            o.write("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    print(f"{os.path.basename(f)}: {fixed} line(s) re-tagged")
