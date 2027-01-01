"""
Moving the break between two parts: whole paragraphs go from the end of one to the start of the next, or back.

Runs as a job (with STUDIO_DATA set), so the part texts, scripts, scene sheets and records that change are the
project's own. Lines keep their ids, so their sounds, edits and recordings go with them; both parts' audio
becomes out of date, and nothing has to be spoken again.
"""
import glob
import json
import os
import re
import shutil

from src import lines, parts, stamps
from src.studio.book import Book, BookError


def _squash(text: str) -> str:
    """The words alone: a script line need not keep the text's quotation marks, dashes or capitals."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower().replace("\u2019", "").replace("'", "")))


def text_line_of(rows: list[str], start: int, end: int, nodes: list, originals: list[str], index: int) -> int:
    """The row of the cleaned text where nodes[index] begins. It must be the start of a row."""
    joined, starts = "", {}
    for r in range(start, end):
        words = _squash(rows[r])
        if words:
            starts[len(joined)] = r
            joined += words + " "
    at = 0
    for i in range(1, index + 1):                   # node 0 is the part's heading
        words = _squash(originals[i])
        opening = words[:60]
        if not opening:                             # "* * *": nothing to find it by
            if i == index:
                break
            continue
        begins = i == 1 or nodes[i].paragraph_index != nodes[i - 1].paragraph_index
        if begins:                                  # a paragraph begins a row: look only there
            found = next((s for s in starts if s >= at and joined.startswith(opening, s)), -1)
        else:
            found = joined.find(opening, at)
        if i == index:
            if found in starts:
                return starts[found]
            break
        if found >= 0:
            at = found + len(words)
    raise BookError("The text cannot be divided at this line. Choose the line that starts a paragraph.")


def _scene_of(sheet: dict, nodes: list) -> dict:
    """{line id: its scene}"""
    out = {}
    for scene in sheet.get("scenes", []):
        for n in nodes[scene["start"]:scene["end"] + 1]:
            out[n.line_id] = scene
    return out


def _rebuild_sheet(sheet: dict, nodes: list, scene_of: dict, effects: list) -> None:
    scenes, previous = [], None
    for n in nodes:
        source = scene_of.get(n.line_id) or previous
        if source is None:
            continue
        if source is not previous:
            scenes.append({**source, "start_line": n.line_id})
            previous = source
        scenes[-1]["end_line"] = n.line_id
    if scenes:
        scenes[0]["start_line"] = nodes[0].line_id
    at = {n.line_id: i for i, n in enumerate(nodes)}
    for number, scene in enumerate(scenes, 1):
        scene["id"] = number
        scene["start"], scene["end"] = at[scene["start_line"]], at[scene["end_line"]]
    sheet["scenes"] = scenes
    sheet["effects"] = sorted((e for e in effects if e.get("line") in at), key=lambda e: at[e["line"]])
    for e in sheet["effects"]:
        e["node"] = at[e["line"]]
    sheet["node_count"] = len(nodes)


def move(book: Book, number: int, line_id: str, direction: str) -> None:
    """direction "previous": this line's paragraph and all above go to the part before.
    "next": its paragraph and all below go to the part after."""
    from src.studio.script import Part, plan as read_plan
    plan = read_plan(book)
    first = number - 1 if direction == "previous" else number
    if not 1 <= first < len(plan):
        raise BookError("There is no part on that side.")
    a, b = Part(book, first), Part(book, first + 1)
    if not (a.exists() and b.exists()):
        raise BookError("Write both parts' scripts before moving the break between them.")
    nodes = {p: p.nodes() for p in (a, b)}
    here = b if direction == "previous" else a
    index = next((i for i, n in enumerate(nodes[here]) if n.line_id == line_id), None)
    if index is None:
        raise BookError("That line is no longer in the script.")
    paragraph = nodes[here][index].paragraph_index
    if index == 0:
        raise BookError("A part's heading stays with its part.")

    old = {**{n.line_id: n for n in nodes[a]}, **{n.line_id: n for n in nodes[b]}}
    scene_of, effects, sheets = {}, [], {}
    for p in (a, b):
        sheets[p] = p.sheet()
        scene_of.update(_scene_of(sheets[p], nodes[p]))
        effects += sheets[p].get("effects", [])

    if direction == "previous":
        stop = index
        while stop + 1 < len(nodes[b]) and nodes[b][stop + 1].paragraph_index == paragraph:
            stop += 1
        if stop == len(nodes[b]) - 1:
            raise BookError("That would leave this part empty.")
        boundary = stop + 1                                   # in b: its first remaining line
        moved = nodes[b][1:stop + 1]
        new_a, new_b = nodes[a] + moved, [nodes[b][0]] + nodes[b][stop + 1:]
    else:
        begin = index
        while begin - 1 > 0 and nodes[a][begin - 1].paragraph_index == paragraph:
            begin -= 1
        if begin <= 1:
            raise BookError("That would leave this part empty.")
        boundary = begin                                      # in a: the first line that moves
        moved = nodes[a][begin:]
        new_a, new_b = nodes[a][:begin], [nodes[b][0]] + moved + nodes[b][1:]

    edits = {p: p.edits() for p in (a, b)}
    written = {**edits[a], **edits[b]}
    originals = [written.get(n.line_id, {}).get("original", n.text) for n in nodes[here]]
    text = book.text()
    rows = text.split("\n")
    span = plan[first - 1] if here is a else plan[first]
    row = text_line_of(rows, span["start"], span["end"], nodes[here], originals, boundary)

    left, right = plan[first - 1], plan[first]
    plan[first - 1] = {**parts._part(left["n"], rows, left["start"], row), "moved": True}
    plan[first] = {**parts._part(right["n"], rows, row, right["end"]), "moved": True}
    parts.write_parts(book.slug, text, plan)

    moved_ids = {n.line_id for n in moved}
    source, target = (b, a) if direction == "previous" else (a, b)
    previews = {p: book._json(p.previews_path(), {}) for p in (a, b)}
    for store in (edits, previews):
        for line in [k for k in store[source] if k in moved_ids]:
            store[target][line] = store[source].pop(line)

    for p, new in ((a, new_a), (b, new_b)):
        lines.save_script(p.script_path, new)
        p._save_edits(edits[p])
        book._write(p.previews_path(), json.dumps(previews[p]))
        if sheets[p].get("scenes"):
            _rebuild_sheet(sheets[p], new, scene_of, effects)
            lines.save_sheet(p.sheet_path, sheets[p])
        with open(parts.part_path(book.slug, p.number), encoding="utf-8") as f:
            stamps.put(p.unit, "script", stamps.digest(f.read()))     # the script already matches the new text
        for old_file in glob.glob(book.path("history", f"{p.unit}_?????.*")):
            os.remove(old_file)
    # earlier cast changes saved copies of the scripts as they were divided before
    for saved in glob.glob(book.path("history", "cast_*")):
        shutil.rmtree(saved) if os.path.isdir(saved) else os.remove(saved)
