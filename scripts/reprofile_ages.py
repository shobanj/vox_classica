"""Re-estimate each character's age, and their relationships, for a story that is already profiled.

Uses the cached story index (built with the embedding model in EMBEDDING_MODEL, default Ollama nomic-embed-text)
to find evidence per character, then asks the LLM for an age in years with its basis. Only age_estimate, age_basis,
age_range and relationships are changed; every other field (accents, voices, narrator analysis) is kept.

    uv run python scripts/reprofile_ages.py the_scandal            # dry run: prints old and new
    uv run python scripts/reprofile_ages.py the_scandal --write    # save to data/profiles/<story>.jsonl
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.getcwd())
from dotenv import load_dotenv

load_dotenv(".env")

from src.extractors.character_extractor import CharacterExtractor
from src.extractors.story_index import StoryIndex
from src.models.schemas import Character, DiscoveredCharacter

ap = argparse.ArgumentParser()
ap.add_argument("story")
ap.add_argument("--write", action="store_true", help="save the new ages into the profiles file")
a = ap.parse_args()

profiles_path = f"data/profiles/{a.story}.jsonl"
chars = [Character(**json.loads(l)) for l in open(profiles_path, encoding="utf-8") if l.strip()]
text = open(f"data/cleaned/{a.story}.txt", encoding="utf-8").read()

index = StoryIndex.load_or_build(text, a.story, log=print)
extractor = CharacterExtractor(os.environ["MODEL"])
discovered = [DiscoveredCharacter(tag=c.tag, canonical_name=c.canonical_name, aliases=c.aliases, role=c.role,
                                  is_narrator=c.is_narrator or c.tag == "NARRATOR") for c in chars]
roster = extractor._roster(discovered)
lines = text.split("\n")

print(f"\n{'character':18} {'old label':20} {'new age':8} {'new label':20} basis / relationships")
for c, disc in zip(chars, discovered):
    if disc.is_narrator:
        continue
    new = extractor._build_voice_profile(disc, extractor.evidence(disc, lines, index), roster)
    vp = c.base_voice_profile
    print(f"{c.canonical_name[:17]:18} {vp.age_range[:19]:20} {new.age_estimate or '-':<8} {new.age_range[:19]:20} "
          f"{new.age_basis} | {new.relationships}")
    if new.age_estimate or new.relationships:
        if new.age_estimate:
            vp.age_estimate, vp.age_basis, vp.age_range = new.age_estimate, new.age_basis, new.age_range
        vp.relationships = new.relationships or vp.relationships

if a.write:
    with open(profiles_path, "w", encoding="utf-8") as f:
        for c in chars:
            f.write(c.model_dump_json() + "\n")
    print(f"\nsaved to {profiles_path}")
else:
    print("\n(dry run: nothing saved; add --write to apply)")
