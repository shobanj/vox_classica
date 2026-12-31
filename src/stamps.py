"""
What each step was last built from, as content hashes, in data/state/<name>.json.

A step is rebuilt when the hash of its inputs changes, not when a file's date does. A story built before these
records existed has none: the step then trusts the existing output (by the old date rule) and records it.
"""
import hashlib
import json
import os

from src.paths import DATA

DIR = f"{DATA}/state"


def digest(*values) -> str:
    text = json.dumps(values, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def file_digest(path: str) -> str:
    if not path or not os.path.isfile(path):
        return ""
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _path(name: str) -> str:
    return os.path.join(DIR, f"{name}.json")


def get(name: str, step: str) -> str:
    try:
        with open(_path(name), encoding="utf-8") as f:
            return json.load(f).get(step, "")
    except (OSError, ValueError):
        return ""


def put(name: str, step: str, value: str) -> None:
    os.makedirs(DIR, exist_ok=True)
    try:
        with open(_path(name), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data[step] = value
    with open(_path(name), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def is_current(name: str, step: str, value: str, output: str, newer_than: tuple[str, ...] = ()) -> bool:
    """
    True if `output` exists and was built from inputs hashing to `value`. With no record yet, the old rule
    applies (the output is newer than each of `newer_than`) and a pass is recorded.
    """
    if not os.path.exists(output):
        return False
    recorded = get(name, step)
    if recorded:
        return recorded == value
    built = os.path.getmtime(output)
    if any(os.path.exists(p) and os.path.getmtime(p) > built for p in newer_than):
        return False
    put(name, step, value)
    return True
