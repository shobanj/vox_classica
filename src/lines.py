"""
Permanent ids for script lines.

`node_index` is a line's position, which changes when lines are inserted, removed or moved. `line_id` never does.
Anything that must stay attached to a line (sound effects, scene boundaries) records the id, and positions are
worked out again from the ids when the files are loaded.
"""
import difflib
import json
import os
import uuid

from src.models.schemas import ScriptNode


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def _rewrite(path: str, content: str) -> None:
    """Replace a file's content but keep its dates: adding ids is bookkeeping, not an edit."""
    stat = os.stat(path) if os.path.exists(path) else None
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    if stat:
        os.utime(path, (stat.st_atime, stat.st_mtime))


def ensure_ids(nodes: list) -> bool:
    """Give every line an id (and fix duplicates, e.g. a line copied by hand); renumber positions."""
    seen: set[str] = set()
    changed = False
    for i, n in enumerate(nodes):
        if not n.line_id or n.line_id in seen:
            n.line_id = new_id()
            changed = True
        seen.add(n.line_id)
        if n.node_index != i:
            n.node_index = i
            changed = True
    return changed


def read_script(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        return [ScriptNode(**json.loads(line)) for line in f if line.strip()]


def load_script(path: str) -> list:
    """Read a script, adding ids to one written before they existed."""
    nodes = read_script(path)
    if ensure_ids(nodes):
        _rewrite(path, "".join(n.model_dump_json() + "\n" for n in nodes))
    return nodes


def save_script(path: str, nodes: list) -> None:
    ensure_ids(nodes)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for n in nodes:
            f.write(n.model_dump_json() + "\n")


def carry_ids(old: list, new: list) -> int:
    """After a script is generated again, unchanged lines keep their old id. Returns how many did."""
    key = lambda n: (n.node_type, " ".join(n.text.split()))
    matcher = difflib.SequenceMatcher(a=[key(n) for n in old], b=[key(n) for n in new], autojunk=False)
    kept = 0
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            new[block.b + k].line_id = old[block.a + k].line_id
            kept += 1
    ensure_ids(new)
    return kept


# ------------------------------------------------------------------ #
#  Scene sheet                                                        #
# ------------------------------------------------------------------ #
def is_anchored(sheet: dict) -> bool:
    return bool(sheet.get("scenes")) and all("start_line" in s for s in sheet["scenes"])


def align_sheet(sheet: dict, nodes: list) -> bool:
    """
    Make the sheet's positions match the script. Entries without a line id get one from their current position;
    entries with one are moved to wherever that line is now. An effect whose line is gone is kept but not played.
    Returns True if the sheet changed.
    """
    before = json.dumps(sheet, sort_keys=True)
    at = {n.line_id: n.node_index for n in nodes}
    ids = [n.line_id for n in nodes]
    last = len(nodes) - 1
    clamp = lambda i: min(max(int(i), 0), last)

    scenes = sheet.get("scenes", [])
    anchored = is_anchored(sheet)
    previous_end = -1
    for k, s in enumerate(scenes):
        if anchored:
            start = at.get(s["start_line"], s["start"])
            end = at.get(s.get("end_line"), s["end"])
            start = 0 if k == 0 else max(clamp(start), previous_end + 1)     # no gaps between scenes
            end = last if k == len(scenes) - 1 else max(clamp(end), start)
            if k and start > previous_end + 1:
                scenes[k - 1]["end"] = start - 1
                scenes[k - 1]["end_line"] = ids[start - 1]
            s["start"], s["end"] = min(start, last), min(end, last)
        previous_end = s["end"]
        if ids:
            s["start_line"], s["end_line"] = ids[clamp(s["start"])], ids[clamp(s["end"])]

    for e in sheet.get("effects", []):
        if "line" in e:
            e["node"] = at.get(e["line"], -1)
        elif 0 <= int(e.get("node", -1)) <= last:
            e["line"] = ids[int(e["node"])]
    if "node_count" in sheet:
        sheet["node_count"] = len(nodes)
    return json.dumps(sheet, sort_keys=True) != before


def sheet_matches(sheet: dict, nodes: list) -> bool:
    """Whether a sheet still belongs to this script."""
    if not is_anchored(sheet):
        return sheet.get("node_count") == len(nodes)
    present = {n.line_id for n in nodes}
    found = sum(s["start_line"] in present for s in sheet["scenes"])
    return found >= max(1, int(len(sheet["scenes"]) * 0.8))


def load_sheet(path: str, nodes: list) -> dict:
    with open(path, encoding="utf-8") as f:
        sheet = json.load(f)
    if sheet_matches(sheet, nodes) and align_sheet(sheet, nodes):
        _rewrite(path, json.dumps(sheet, indent=2, ensure_ascii=False))
    return sheet


def save_sheet(path: str, sheet: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(sheet, f, indent=2, ensure_ascii=False)
