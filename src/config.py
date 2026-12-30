"""
Project file: one YAML file names the story and every option for it, so a run is `uv run vox_classica.py dracula.yaml`.

    story: data/raw/dracula.txt     # the text (a path), or just a name that already lives in data/raw/<name>.txt
    title: Dracula                  # optional; otherwise made from the file name
    engine: fish-audio              # edge-tts | fish-audio | elevenlabs
    voices: elevenlabs              # commonvoice | parler | elevenlabs
    narration: expressive           # off | selective | expressive | all
    scene_transition: chime         # none | pause | chime
    max_minutes: 20
    part: 10                        # render one numbered part of a long text
    env:                            # any other setting from .env.example, by its name
      PAN_MAX: 0.3

Precedence, highest first: command-line flags, the project file, .env, built-in defaults.
"""
import os
import shutil
from dataclasses import dataclass, field

import yaml

# key in the file -> ("arg", argparse dest) | ("env", variable) ; booleans for env become "1"/"0"
KEYS: dict[str, tuple[str, str]] = {
    "story": ("story", ""), "title": ("arg", "title"),
    "engine": ("arg", "tts_engine"), "tts": ("arg", "tts_engine"),
    "voices": ("arg", "voices"), "part": ("arg", "part"), "max_minutes": ("arg", "max_minutes"),
    "sounds": ("sounds", ""), "force": ("arg", "force"), "rescene": ("arg", "rescene"), "plan": ("arg", "plan"),
    "design_voices": ("arg", "design_voices"), "min_mentions": ("arg", "min_mentions"),
    "model": ("env", "MODEL"), "fallback_models": ("env", "FALLBACK_MODELS"),
    "narration": ("env", "ENRICH_NARRATION"), "narration_tag_fraction": ("env", "NARRATION_TAG_FRACTION"),
    "scene_transition": ("env", "SCENE_TRANSITION"), "scene_pause_ms": ("env", "SCENE_PAUSE_MS"),
    "scene_chime_db": ("env", "SCENE_CHIME_DB"),
    "stereo": ("env", "STEREO"), "pan_max": ("env", "PAN_MAX"), "ambience_dbfs": ("env", "AMBIENCE_DBFS"),
    "words_per_min": ("env", "WORDS_PER_MIN"), "discovery_workers": ("env", "DISCOVERY_WORKERS"),
    "author": ("arg", "author"), "cover": ("arg", "cover"),
    "master": ("env", "MASTER"), "master_lufs": ("env", "MASTER_LUFS"),
    "master_tp": ("env", "MASTER_TP"), "master_lra": ("env", "MASTER_LRA"),
    "room_sound": ("env", "ROOM_SOUND"), "room_level_db": ("env", "ROOM_LEVEL_DB"),
    "mp3_bitrate": ("env", "MP3_BITRATE"),
    "fish_temperature": ("env", "FISH_TEMPERATURE"), "fish_top_p": ("env", "FISH_TOP_P"), "fish_speed": ("env", "FISH_SPEED"),
    "env": ("envmap", ""),
}
CHOICES = {
    "engine": {"edge-tts", "fish-audio", "elevenlabs"}, "tts": {"edge-tts", "fish-audio", "elevenlabs"},
    "voices": {"commonvoice", "parler", "elevenlabs"},
    "narration": {"off", "selective", "expressive", "all"},
    "scene_transition": {"none", "pause", "chime"},
}


class ConfigError(Exception):
    pass


@dataclass
class Project:
    path: str
    story_name: str = ""
    story_file: str = ""                          # the text file as given, if a path
    args: dict = field(default_factory=dict)      # defaults for the command-line options
    env: dict = field(default_factory=dict)       # environment settings


def parse_parts(spec, total: int) -> list[int]:
    """'10' -> [10]; '11-15' -> [11..15]; 'all' -> every part; '0'/empty -> [] (just show the plan)."""
    s = str(spec if spec is not None else 0).strip().lower()
    try:
        if s in ("", "0"):
            return []
        if s == "all":
            return list(range(1, total + 1))
        if "-" in s:
            a, b = (int(x) for x in s.split("-", 1))
            nums = list(range(a, b + 1))
        else:
            nums = [int(s)]
    except ValueError:
        raise ConfigError(f"part: '{spec}' must be a number, a range like 11-15, or 'all'")
    if not nums or nums[0] < 1 or nums[-1] > total:
        raise ConfigError(f"part {s} is outside 1-{total}")
    return nums


def _env_value(v) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (list, tuple)):
        return ",".join(str(x) for x in v)
    return str(v)


def load(path: str) -> Project:
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except FileNotFoundError:
        raise ConfigError(f"project file not found: {path}")
    except yaml.YAMLError as e:
        raise ConfigError(f"{path} is not valid YAML: {e}")
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must be a list of key: value settings")
    unknown = sorted(set(data) - set(KEYS))
    if unknown:
        raise ConfigError(f"unknown setting(s) in {path}: {', '.join(unknown)}. Known: {', '.join(sorted(KEYS))}")

    proj = Project(path=path)
    for key, value in data.items():
        if value is None:
            continue
        if key in CHOICES and str(value).lower() not in CHOICES[key]:
            raise ConfigError(f"{key}: '{value}' is not one of {', '.join(sorted(CHOICES[key]))}")
        kind, name = KEYS[key]
        if key == "part":
            parse_parts(value, 10**9)               # shape check only; the range is checked once the parts are known
            proj.args["part"] = str(value)
            continue
        if kind == "story":
            s = str(value)
            if s.lower().endswith(".txt") or os.sep in s or "/" in s:
                proj.story_file = s
                proj.story_name = os.path.splitext(os.path.basename(s))[0]
            else:
                proj.story_name = s
        elif kind == "sounds":
            proj.args["no_sounds"] = not bool(value)
        elif kind == "arg":
            proj.args[name] = str(value).lower() if key in CHOICES else value
        elif kind == "env":
            proj.env[name] = _env_value(str(value).lower() if key in CHOICES else value)
        elif kind == "envmap":
            if not isinstance(value, dict):
                raise ConfigError("env: must be a list of NAME: value settings")
            for k, v in value.items():
                proj.env[str(k).upper()] = _env_value(v)
    if not proj.story_name:
        raise ConfigError(f"{path} needs a 'story:' (the text file, or its name under data/raw/)")
    return proj


def stage_story(proj: Project, raw_dir: str = "data/raw") -> str:
    """Make sure data/raw/<name>.txt exists: copy the story file there if it lives elsewhere. Returns that path."""
    target = os.path.join(raw_dir, f"{proj.story_name}.txt")
    if proj.story_file:
        if not os.path.exists(proj.story_file):
            raise ConfigError(f"story file not found: {proj.story_file}")
        if os.path.abspath(proj.story_file) != os.path.abspath(target):
            os.makedirs(raw_dir, exist_ok=True)
            if not os.path.exists(target) or os.path.getmtime(proj.story_file) > os.path.getmtime(target):
                shutil.copyfile(proj.story_file, target)
    return target
