"""
One spoken line, one file, named by everything that affects how it sounds: data/output/cache/clips/<engine>/.

Nothing about the line's position or part is in the name, so inserting a line or moving it to another part never
voices anything again. Clips made under the old position-based names are picked up and reused.
"""
import glob
import hashlib
import json
import os
import shutil

# Clips from before the model was part of the old name can only have come from this one.
ORIGINAL_FISH_MODEL = "s2.1-pro-free"


def key(engine: str, text: str, settings, model: str, sampling: dict) -> str:
    inputs = [engine, text, settings.voice_name, getattr(settings, "rate", None), getattr(settings, "pitch", None),
              getattr(settings, "speed", None), model, sampling]
    return hashlib.sha1(json.dumps(inputs, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:20]


def path_for(output_dir: str, engine: str, clip_key: str) -> str:
    return os.path.join(output_dir, "cache", "clips", engine, f"{clip_key}.wav")


def _legacy_suffixes(speaker_tag: str, text: str, settings, driver, sampling: dict) -> list[str]:
    name = settings.voice_name
    voice = f"{speaker_tag.lower()}_{name[-8:] if len(name) >= 8 else name}"
    speed = f"_s{int(round(settings.speed * 100))}" if getattr(driver, "speed", None) else ""
    model = getattr(driver, "model", "") or ""
    extra = ""
    if model and hasattr(driver, "_sampling"):
        extra += "_m" + hashlib.md5(model.encode()).hexdigest()[:4]
    takes = "_t" + "".join(f"{int(round(v * 100))}" for v in sampling.values()) if sampling else ""
    text_slug = hashlib.md5(text.encode("utf-8")).hexdigest()[:6]
    out = [f"_{voice}{speed}{extra}{takes}_{text_slug}.wav"]
    if model == ORIGINAL_FISH_MODEL and not sampling:
        out.append(f"_{voice}{speed}_{text_slug}.wav")
    return out


def adopt(target: str, output_dir: str, engine: str, speaker_tag: str, text: str, settings, driver,
          sampling: dict) -> bool:
    """Reuse a clip saved under an old name, from any part. The old file is left where it is."""
    root = os.path.join(glob.escape(output_dir), "cache", "*", engine)
    for suffix in _legacy_suffixes(speaker_tag, text, settings, driver, sampling):
        for old in sorted(glob.glob(os.path.join(root, "node_*" + glob.escape(suffix)))):
            if os.path.getsize(old) == 0:
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            try:
                os.link(old, target)
            except OSError:
                shutil.copyfile(old, target)
            return True
    return False


def index_path(output_dir: str, unit: str, engine: str) -> str:
    return os.path.join(output_dir, "cache", unit, f"clips_{engine}.json")


def write_index(output_dir: str, unit: str, engine: str, by_line: dict[str, str]) -> None:
    """Which clip each line of a part uses, for previews and tools."""
    path = index_path(output_dir, unit, engine)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(by_line, f, indent=2)
