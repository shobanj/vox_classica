"""
Stereo staging: where each character stands in a scene, as a pan between -1 (left) and +1 (right).

Positions are kept small (default at most 0.3 either side of centre, env PAN_MAX) so nobody is hard left or right,
which is disorienting on headphones. The narrator is always at 0. They are stored per scene in the scene sheet
("positions": {"CHARACTER_1": -0.3, ...}), so they can be edited by hand, or filled in later from the layout of a comic.
A scene that already has "positions" is never changed by assign_positions.
"""
import os

PAN_MAX = float(os.getenv("PAN_MAX", "0.3"))
MAX_DISTINCT = 5            # speakers in one scene given their own place; any others share the outer places


def _is_narrator(node, narrator_tags: set[str]) -> bool:
    return node.node_type == "narration" or node.speaker_tag in narrator_tags


def assign_positions(sheet: dict, nodes: list, narrator_tags: set[str] = frozenset({"NARRATOR"})) -> bool:
    """Fill in missing per-scene positions. Returns True if the sheet changed.

    The (up to five) most talkative characters in a scene are spread evenly across [-PAN_MAX, +PAN_MAX] in the order they first speak in
    the story, so two speakers sit at -0.3 and +0.3, three at -0.3, 0 and +0.3, and a lone speaker at the centre."""
    first_seen: dict[str, int] = {}
    for n in nodes:
        if not _is_narrator(n, narrator_tags):
            first_seen.setdefault(n.speaker_tag, len(first_seen))
    changed = False
    for scene in sheet.get("scenes", []):
        if "positions" in scene:
            continue
        counts: dict[str, int] = {}
        for n in nodes:
            if scene["start"] <= n.node_index <= scene["end"] and not _is_narrator(n, narrator_tags):
                counts[n.speaker_tag] = counts.get(n.speaker_tag, 0) + 1
        # the most talkative speakers get distinct places (spacing stays audible); others share the outer places
        majors = sorted(sorted(counts, key=lambda t: -counts[t])[:MAX_DISTINCT], key=lambda t: first_seen.get(t, 10_000))
        k = len(majors)
        pos = {t: (0.0 if k == 1 else round(-PAN_MAX + 2 * PAN_MAX * i / (k - 1), 2)) for i, t in enumerate(majors)}
        minors = sorted((t for t in counts if t not in pos), key=lambda t: first_seen.get(t, 10_000))
        for i, t in enumerate(minors):
            pos[t] = -PAN_MAX if i % 2 == 0 else PAN_MAX
        scene["positions"] = pos
        changed = True
    return changed


def pan_by_node(sheet: dict, narrator_tags: set[str] = frozenset({"NARRATOR"})) -> dict[int, dict[str, float]]:
    """scene start..end -> positions, as a lookup used by the mixer: node_index -> {tag: pan}."""
    out: dict[int, dict[str, float]] = {}
    for scene in sheet.get("scenes", []):
        pos = {t: max(-PAN_MAX, min(PAN_MAX, float(v))) for t, v in (scene.get("positions") or {}).items()
               if t not in narrator_tags}
        for i in range(scene["start"], scene["end"] + 1):
            out[i] = pos
    return out
