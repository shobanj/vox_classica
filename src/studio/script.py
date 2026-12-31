"""
One part's script and scene sheet: reading them, changing lines and sound cues, and keeping the user's line edits when
the script is written again.

Edits are made to the same files the pipeline reads. Each line edit is also recorded against the words the line had
when the script was written, so it can be put back on a new script; one whose line has gone is listed, not dropped.
"""
import glob
import os
import re
import shutil
import uuid

from src import lines, parts, stamps
from src.studio.book import Book, BookError, UNDO_LIMIT

TAG = re.compile(r"\[[^\]]*\]")
POSITIONS = ("before", "during", "after")
ROOMS = ("", "none", "small", "room", "corridor", "hall", "outdoor")


def plain(tagged: str) -> str:
    """The words alone, without [mood] and [sound] cues."""
    return " ".join(TAG.sub(" ", tagged).split())


def _same(text: str) -> str:
    return " ".join(text.split())


def plan(book: Book) -> list[dict]:
    """The book's parts. A book short enough to be one part has no parts file."""
    found = book._json(book.path("parts", book.slug, "plan.json"), [])
    if found:
        return found
    with open(book.path("cleaned", f"{book.slug}.txt"), encoding="utf-8") as f:
        text = f.read()
    return [{"n": 1, "minutes": round(parts.minutes_for(len(text.split()))), "label": "The whole story"}]


class Part:
    def __init__(self, book: Book, number: int):
        self.book = book
        self.plan = plan(book)
        if not 1 <= number <= len(self.plan):
            raise BookError("There is no such part.")
        self.number = number
        self.unit = f"{book.slug}_part_{number:02d}" if len(self.plan) > 1 else book.slug
        self.script_path = book.path("scripts", f"{self.unit}.jsonl")
        self.sheet_path = book.path("scenes", f"{self.unit}.json")

    # ---- script ----------------------------------------------------------- #
    def exists(self) -> bool:
        return os.path.exists(self.script_path)

    def nodes(self) -> list:
        return lines.load_script(self.script_path) if self.exists() else []

    def _node(self, nodes: list, line_id: str):
        node = next((n for n in nodes if n.line_id == line_id), None)
        if not node:
            raise BookError("That line is no longer in the script.")
        return node

    def _edits_path(self) -> str:
        return self.book.path("edits", f"{self.unit}.json")

    def edits(self) -> dict:
        return self.book._json(self._edits_path(), {})

    def _save_edits(self, edits: dict) -> None:
        import json
        self.book._write(self._edits_path(), json.dumps(edits, indent=2, ensure_ascii=False))

    def _history(self) -> list[str]:
        return sorted(glob.glob(self.book.path("history", f"{self.unit}_?????.jsonl")))

    def can_undo(self) -> bool:
        return bool(self._history())

    def _remember(self) -> None:
        history = self._history()
        number = int(history[-1][-11:-6]) + 1 if history else 1
        os.makedirs(self.book.path("history"), exist_ok=True)
        stem = self.book.path("history", f"{self.unit}_{number:05d}")
        shutil.copyfile(self.script_path, stem + ".jsonl")
        self._save_edits(self.edits())                      # so there is always a file to copy
        shutil.copyfile(self._edits_path(), stem + ".edits")
        for old in self._history()[:-UNDO_LIMIT]:
            os.remove(old)
            os.remove(old[:-6] + ".edits")

    def undo(self) -> None:
        history = self._history()
        if not history:
            raise BookError("There is nothing to undo.")
        last = history[-1]
        os.replace(last[:-6] + ".edits", self._edits_path())
        os.replace(last, self.script_path)

    def change_line(self, line_id: str, tagged: str | None, speaker: str | None) -> None:
        nodes = self.nodes()
        node = self._node(nodes, line_id)
        written = self.edits().get(line_id, {}).get("original", node.text)
        change = {}
        if tagged is not None:
            tagged = " ".join(tagged.split())[:4000]
            if not plain(tagged):
                raise BookError("A line needs some words to speak.")
            if tagged != (node.tts_text or node.text):
                change["tagged"] = tagged
        if speaker is not None and speaker != node.speaker_tag:
            if speaker not in {c.tag for c in self.book.cast()}:
                raise BookError("That speaker is not in the cast.")
            change["speaker"] = speaker
        if not change:
            return
        self._remember()
        edits = self.edits()
        edits[line_id] = {**edits.get(line_id, {}), **change, "original": written}
        self._apply(node, change)
        lines.save_script(self.script_path, nodes)
        self._save_edits(edits)

    def _apply(self, node, change: dict) -> None:
        if "tagged" in change:
            tagged = change["tagged"]
            node.text, node.tts_text, node.voice_tags = plain(tagged), tagged, TAG.findall(tagged)
        if "speaker" in change:
            character = next((c for c in self.book.cast() if c.tag == change["speaker"]), None)
            if character:
                node.speaker_tag, node.speaker_name = character.tag, character.canonical_name
                node.node_type = "narration" if character.tag == "NARRATOR" else "dialogue"

    def reapply_edits(self) -> int:
        """After the script has been written again: put the user's changes back. Returns how many found no line."""
        nodes, edits = self.nodes(), self.edits()
        if not edits:
            return 0
        by_id = {n.line_id: n for n in nodes}
        by_words = {_same(n.text): n for n in reversed(nodes)}      # the first of identical lines wins
        kept = {}
        for line_id, edit in edits.items():
            node = by_words.get(_same(edit["original"])) or by_id.get(line_id)
            if node is None:
                kept[line_id] = {**edit, "lost": True}
                continue
            self._apply(node, edit)
            kept[node.line_id] = {k: v for k, v in edit.items() if k != "lost"}
        lines.save_script(self.script_path, nodes)
        self._save_edits(kept)
        for old in self._history():                                  # undo does not reach across a rewrite
            os.remove(old)
            os.remove(old[:-6] + ".edits")
        return sum(1 for e in kept.values() if e.get("lost"))

    def discard_edit(self, line_id: str) -> None:
        edits = self.edits()
        if edits.get(line_id, {}).get("lost"):
            del edits[line_id]
            self._save_edits(edits)

    # ---- preview ----------------------------------------------------------- #
    def signature(self, node) -> str:
        """Changes when a line would sound different, so an old recording is not offered as current."""
        from src import pronunciation
        cast = {c.tag: c.base_voice_profile.reference_audio_path for c in self.book.cast()}
        readers = [(d["start_line"], d["narrator"]) for d in self.book.documents()]
        return stamps.digest(node.tts_text or node.text, node.speaker_tag, cast.get(node.speaker_tag), readers,
                             pronunciation.active(self.book.words()))

    def previews_path(self) -> str:
        return self.book.path("previews", f"{self.unit}.json")

    def preview_file(self, node) -> str:
        entry = self.book._json(self.previews_path(), {}).get(node.line_id)
        if not entry or entry["signature"] != self.signature(node) or not os.path.exists(entry["file"]):
            return ""
        return entry["file"]

    # ---- scene sheet -------------------------------------------------------- #
    def sheet(self) -> dict:
        if not os.path.exists(self.sheet_path) or not self.exists():
            return {"scenes": [], "effects": []}
        sheet = lines.load_sheet(self.sheet_path, self.nodes())
        missing = [e for e in sheet.get("effects", []) if not e.get("id")]
        if missing:
            for e in missing:
                e["id"] = uuid.uuid4().hex[:8]
            lines.save_sheet(self.sheet_path, sheet)
        return sheet

    def _effect(self, sheet: dict, effect_id: str) -> dict:
        effect = next((e for e in sheet["effects"] if e.get("id") == effect_id), None)
        if not effect:
            raise BookError("That sound is no longer there.")
        return effect

    def _scene(self, sheet: dict, scene_id: int) -> dict:
        scene = next((s for s in sheet["scenes"] if s.get("id") == scene_id), None)
        if not scene:
            raise BookError("That scene is no longer there.")
        return scene

    def add_effect(self, line_id: str, sound: str, position: str) -> None:
        nodes, sheet = self.nodes(), self.sheet()
        node = self._node(nodes, line_id)
        if not sheet["scenes"]:
            raise BookError("This part has no scene sheet yet.")
        effect = {"id": uuid.uuid4().hex[:8], "node": node.node_index, "line": line_id, "position": "before",
                  "sound": ""}
        self._set_effect(effect, sound, position)
        sheet["effects"].append(effect)
        sheet["effects"].sort(key=lambda e: e["node"])
        lines.save_sheet(self.sheet_path, sheet)

    def _set_effect(self, effect: dict, sound: str | None, position: str | None) -> None:
        if position is not None:
            if position not in POSITIONS:
                raise BookError("A sound plays before, during or after its line.")
            effect["position"] = position
        if sound is not None:
            sound = " ".join(sound.split())[:80]
            if not sound:
                raise BookError("Describe the sound.")
            if sound != effect["sound"]:
                effect["sound"], effect["file"] = sound, None

    def change_effect(self, effect_id: str, sound: str | None, position: str | None) -> None:
        sheet = self.sheet()
        self._set_effect(self._effect(sheet, effect_id), sound, position)
        lines.save_sheet(self.sheet_path, sheet)

    def remove_effect(self, effect_id: str) -> None:
        sheet = self.sheet()
        self._effect(sheet, effect_id)
        sheet["effects"] = [e for e in sheet["effects"] if e.get("id") != effect_id]
        lines.save_sheet(self.sheet_path, sheet)

    def change_scene(self, scene_id: int, ambience: list | None, room: str | None) -> None:
        sheet = self.sheet()
        scene = self._scene(sheet, scene_id)
        if room is not None:
            if room not in ROOMS:
                raise BookError("Unknown room.")
            scene.pop("room", None)
            if room:
                scene["room"] = room
        if ambience is not None:
            phrases = [" ".join(str(a).split())[:80] for a in ambience]
            phrases = [a for a in phrases if a][:2]
            old = dict(zip(scene.get("ambience", []), scene.get("ambience_files") or []))
            scene["ambience"] = phrases
            scene["ambience_files"] = [old.get(a) for a in phrases]
        lines.save_sheet(self.sheet_path, sheet)

    # ---- offered sounds ------------------------------------------------------ #
    def offer_dir(self, target: str) -> str:
        if not re.fullmatch(r"(effect-[0-9a-f]{8}|ambience-\d+-[01])", target):
            raise BookError("Unknown sound.")
        return self.book.path("offers", self.unit, target)

    def offers(self, target: str) -> list:
        return self.book._json(f"{self.offer_dir(target)}/offers.json", [])

    def choose_sound(self, target: str, number: int) -> None:
        offers = self.offers(target)
        if not 0 <= number < len(offers):
            raise BookError("That sound is no longer on offer.")
        file, sheet = offers[number]["file"], self.sheet()
        kind, *rest = target.split("-")
        if kind == "effect":
            self._effect(sheet, rest[0])["file"] = file
        else:
            scene, index = self._scene(sheet, int(rest[0])), int(rest[1])
            files = list(scene.get("ambience_files") or [])
            files += [None] * (len(scene.get("ambience", [])) - len(files))
            if index >= len(files):
                raise BookError("That background sound is no longer there.")
            files[index] = file
            scene["ambience_files"] = files
        lines.save_sheet(self.sheet_path, sheet)
        shutil.rmtree(self.offer_dir(target), ignore_errors=True)
