"""
Reading and changing what a project knows about its book: cast, narrator, document readers, voices and words.

Everything is addressed through the project's own folder, so the server can work on any project. Edits are made to the
same files the pipeline reads. The cast as analysis produced it is kept beside the edited one, and every cast change
can be undone.
"""
import glob
import hashlib
import json
import os
import shutil

from src import lines, narrators
from src.extractors.character_extractor import age_range_for
from src.models.schemas import Character, VoiceProfile
from src.studio import db

UNDO_LIMIT = 30
UNKNOWN = ("", "unknown", "none")


class BookError(Exception):
    """A change that cannot be made; the message says why."""


class Book:
    def __init__(self, project: dict):
        self.project = project
        self.slug = project["slug"]
        self.folder = db.project_dir(project["id"])

    def path(self, *parts: str) -> str:
        return "/".join((self.folder, *parts))

    # ---- files ----------------------------------------------------------- #
    def _json(self, path: str, default):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    def _write(self, path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(path + ".tmp", path)                      # never leave half a file behind

    def text(self) -> str:
        with open(self.path("cleaned", f"{self.slug}.txt"), encoding="utf-8") as f:
            return f.read()

    # ---- cast ------------------------------------------------------------ #
    @property
    def profiles(self) -> str:
        return self.path("profiles", f"{self.slug}.jsonl")

    def cast(self, path: str = "") -> list[Character]:
        path = path or self.profiles
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [Character(**json.loads(line)) for line in f if line.strip()]

    def save_cast(self, cast: list, undoable: bool = True) -> None:
        generated = self.profiles + ".generated"
        if not os.path.exists(generated):
            shutil.copyfile(self.profiles, generated)
        if undoable:
            history = self._history()
            number = int(history[-1].rsplit("_", 1)[1]) + 1 if history else 1
            os.makedirs(self.path("history"), exist_ok=True)
            shutil.copyfile(self.profiles, self.path("history", f"cast_{number:05d}"))
            shutil.copyfile(self._readers_path(), self.path("history", f"cast_{number:05d}.readers")) \
                if os.path.exists(self._readers_path()) else None
            if os.path.isdir(self.path("scripts")):
                shutil.copytree(self.path("scripts"), self.path("history", f"cast_{number:05d}.scripts"))
            for old in self._history()[:-UNDO_LIMIT]:
                os.remove(old)
                shutil.rmtree(old + ".scripts", ignore_errors=True)
        self._write(self.profiles, "".join(c.model_dump_json() + "\n" for c in cast))

    def _history(self) -> list[str]:
        return sorted(p.replace("\\", "/") for p in glob.glob(self.path("history", "cast_?????")))

    def can_undo(self) -> bool:
        return bool(self._history())

    def undo(self) -> None:
        history = self._history()
        if not history:
            raise BookError("There is nothing to undo.")
        last = history[-1]
        os.replace(last, self.profiles)
        if os.path.exists(last + ".readers"):
            os.replace(last + ".readers", self._readers_path())
        if os.path.isdir(last + ".scripts"):
            shutil.copytree(last + ".scripts", self.path("scripts"), dirs_exist_ok=True)
            shutil.rmtree(last + ".scripts")

    def _find(self, cast: list, tag: str) -> Character:
        found = next((c for c in cast if c.tag == tag), None)
        if not found:
            raise BookError("That character is no longer in the cast.")
        return found

    def _is_narrator(self, c: Character) -> bool:
        return c.tag == "NARRATOR" or c.is_narrator

    def set_character(self, tag: str, changes: dict) -> None:
        cast = self.cast()
        c = self._find(cast, tag)
        vp = c.base_voice_profile
        old_name = c.canonical_name
        if "name" in changes:
            name = " ".join(str(changes["name"]).split())[:80]
            if not name:
                raise BookError("A character needs a name.")
            c.canonical_name = name
        if "gender" in changes:
            if changes["gender"] not in ("male", "female", "unknown"):
                raise BookError("Gender must be male, female or unknown.")
            vp.gender = changes["gender"]
        if "age" in changes:
            age = str(changes["age"]).strip()
            if not age:
                vp.age_estimate, vp.age_range = 0, ""
            elif age.isdigit() and 1 <= int(age) <= 120:
                vp.age_estimate, vp.age_range = int(age), age_range_for(int(age))
            else:
                raise BookError("Age must be a number of years.")
            vp.age_basis = "set by you" if age else ""
        if "accent" in changes:
            vp.accent = "_".join(str(changes["accent"]).lower().split())[:40]
        if "style" in changes:
            vp.temperament = " ".join(str(changes["style"]).split())[:120]
        # what the user sets is no longer an inference
        if any(k in changes for k in ("gender", "age", "accent")):
            vp.inferred = ""
        self.save_cast(cast)
        if c.canonical_name != old_name:
            self._rename_reader(old_name, c.canonical_name)
            self._relabel({tag: c})

    def set_narrator(self, tag: str) -> None:
        """Who tells the story: a separate storyteller, or (tag of a character) that character in their own voice."""
        from src.extractors.narrator_profiler import MARKER
        cast = self.cast()
        narrator = next((c for c in cast if self._is_narrator(c)), None)
        if not narrator:
            raise BookError("This book has no narrator yet.")
        vp = narrator.base_voice_profile
        source = None if tag in ("", narrator.tag) else self._find(cast, tag)
        if (source.tag if source else "") == vp.same_voice_as:
            return
        vp.same_voice_as = source.tag if source else ""
        theirs = source.base_voice_profile if source else None
        vp.reference_audio_path = theirs.reference_audio_path if theirs else ""
        vp.seed_dialogue = theirs.seed_dialogue if theirs else ""
        vp.voice_locked = False
        if not vp.physical_voice_notes.startswith(MARKER):          # so a render does not work it out again
            vp.physical_voice_notes = f"{MARKER} chosen by you"
        self.save_cast(cast)
        shutil.rmtree(self.pending_dir(narrator.tag), ignore_errors=True)

    def merge(self, tags: list[str], keep: str) -> None:
        cast = self.cast()
        target = self._find(cast, keep)
        others = [self._find(cast, t) for t in tags if t != keep]
        if not others:
            raise BookError("Tick at least two characters to merge.")
        if any(self._is_narrator(c) for c in others):
            raise BookError("The narrator cannot be merged into a character. Keep the narrator instead.")
        names = [target.canonical_name, *target.aliases]
        for other in others:
            names += [other.canonical_name, *other.aliases]
            vp, extra = target.base_voice_profile, other.base_voice_profile
            for field in ("gender", "age_range", "accent", "age_estimate"):
                if str(getattr(vp, field)).lower() in (*UNKNOWN, "0"):
                    setattr(vp, field, getattr(extra, field))
        target.aliases = [n for n in dict.fromkeys(names) if n != target.canonical_name]
        gone = {o.tag for o in others}
        cast = [c for c in cast if c.tag not in gone]
        for c in cast:
            if c.base_voice_profile.same_voice_as in gone:
                c.base_voice_profile.same_voice_as = "" if c.tag == keep else keep
        self.save_cast(cast)
        self._relabel({o.tag: target for o in others})
        for other in others:
            self._rename_reader(other.canonical_name, target.canonical_name)

    def remove(self, tag: str) -> None:
        cast = self.cast()
        c = self._find(cast, tag)
        if self._is_narrator(c):
            raise BookError("The narrator cannot be removed.")
        cast = [x for x in cast if x.tag != tag]
        for x in cast:
            if x.base_voice_profile.same_voice_as == tag:
                x.base_voice_profile.same_voice_as = ""
        self.save_cast(cast)
        narrator = next((x for x in cast if self._is_narrator(x)), None)
        if narrator:
            self._relabel({tag: narrator})
        self._rename_reader(c.canonical_name, narrators.DEFAULT)

    def add(self, name: str) -> str:
        name = " ".join(name.split())[:80]
        if not name:
            raise BookError("Give the new character a name.")
        cast = self.cast()
        if any(c.canonical_name.lower() == name.lower() for c in cast):
            raise BookError("There is already a character with that name.")
        numbers = [int(c.tag.rsplit("_", 1)[1]) for c in cast if c.tag.rsplit("_", 1)[-1].isdigit()]
        tag = f"CHARACTER_{max(numbers, default=0) + 1}"
        cast.append(Character(tag=tag, canonical_name=name, role="supporting", base_voice_profile=VoiceProfile()))
        self.save_cast(cast)
        return tag

    def mentions(self, cast: list) -> dict[str, int]:
        from src.design_all import mentions
        text = self.text()
        return {c.tag: mentions(c, text) for c in cast}

    def duplicates(self, cast: list) -> dict[str, str]:
        """{tag: name of a character it may be the same person as}, from names that share a distinctive word."""
        words = {c.tag: narrators._tokens(c.canonical_name) for c in cast if not self._is_narrator(c)}
        by_tag = {c.tag: c for c in cast}
        out = {}
        for a in words:
            for b in words:
                smaller, larger = words[a], words[b]
                female = {by_tag[a].base_voice_profile.gender, by_tag[b].base_voice_profile.gender}
                if a != b and smaller and smaller <= larger and female != {"male", "female"}:
                    out.setdefault(a, by_tag[b].canonical_name)
                    out.setdefault(b, by_tag[a].canonical_name)
        return out

    def _relabel(self, moves: dict) -> None:
        """Lines spoken by a character who was merged, removed or renamed: {old tag: who speaks them now}."""
        for path in glob.glob(self.path("scripts", "*.jsonl")):
            nodes = lines.read_script(path)
            hit = [n for n in nodes if n.speaker_tag in moves]
            for n in hit:
                to = moves[n.speaker_tag]
                n.speaker_tag, n.speaker_name = to.tag, to.canonical_name
                if to.tag == "NARRATOR":
                    n.node_type = "narration"
            if hit:
                lines.save_script(path, nodes)

    # ---- documents and who reads them ------------------------------------ #
    def _readers_path(self) -> str:
        return self.path("narrators", f"{self.slug}.json")

    def documents(self) -> list[dict]:
        return self._json(self._readers_path(), {}).get("entries", [])

    def _save_documents(self, entries: list) -> None:
        self._write(self._readers_path(), json.dumps({"entries": entries}, indent=2, ensure_ascii=False))

    def _rename_reader(self, old: str, new: str) -> None:
        entries = self.documents()
        if any(e["narrator"] == old for e in entries):
            for e in entries:
                if e["narrator"] == old:
                    e["narrator"] = new
            self._save_documents(entries)

    def set_reader(self, start_line: int, reader: str) -> None:
        entries = self.documents()
        entry = next((e for e in entries if e["start_line"] == start_line), None)
        if not entry:
            raise BookError("No such document.")
        if reader != narrators.DEFAULT and reader not in {c.canonical_name for c in self.cast()}:
            raise BookError("That reader is not in the cast.")
        entry["narrator"], entry["status"] = reader, "approved"
        self._save_documents(entries)

    def own_documents(self) -> bool:
        return self._json(self.path("studio.json"), {}).get("own_documents", True)

    def set_own_documents(self, on: bool) -> None:
        """On: each document is read by its writer where the writer is clear. Off: the narrator reads everything."""
        cast, entries = self.cast(), self.documents()
        for e in entries:
            if not on:
                e["narrator"], e["status"] = narrators.DEFAULT, "approved"
                continue
            name = None
            if e["kind"] not in narrators.DEFAULT_KINDS and e["writer"]:
                name = narrators.match_cast(e["writer"], cast)
            e["narrator"], e["status"] = name or narrators.DEFAULT, "proposed"
        self._save_documents(entries)
        self._write(self.path("studio.json"), json.dumps({"own_documents": on}))

    # ---- voices ----------------------------------------------------------- #
    def voice_file(self, c: Character) -> str:
        """The character's reference clip, if there is one and it lies in this project or the shared library."""
        path = (c.base_voice_profile.reference_audio_path or "").replace("\\", "/")
        if not path or ".." in path or not os.path.exists(path):
            return ""
        return path if path.startswith((self.folder + "/", "data/voices/")) else ""

    def wanting_design(self, cast: list, counts: dict, main: int) -> list:
        """Those who matter and have neither a designed voice nor one the user locked."""
        def settled(c):
            path = self.voice_file(c)
            return bool(path) and (c.base_voice_profile.voice_locked or "/voices/designed/" in path)

        by_tag = {c.tag: c for c in cast}
        wanted = []
        for c in cast:
            if not (c.tag == "NARRATOR" or c.is_narrator or counts.get(c.tag, 0) >= main) or settled(c):
                continue
            c = by_tag.get(c.base_voice_profile.same_voice_as, c)     # a shared voice is designed once, for its owner
            if c not in wanted and not settled(c):
                wanted.append(c)
        return wanted

    def pending_dir(self, tag: str) -> str:
        return self.path("voices", "pending", tag.lower())

    def candidates(self, tag: str) -> dict:
        """Voices offered for a character and not yet accepted: {source, items: [{n, note}]}."""
        return self._json(f"{self.pending_dir(tag)}/meta.json", {})

    def use_voice(self, cast: list, c: Character, wav: str) -> None:
        """Copy a clip (and its transcript) into the project and give it to the character and whoever shares it."""
        with open(wav, "rb") as f:
            data = f.read()
        folder = self.path("voices", "chosen", f"{c.tag.lower()}_{hashlib.md5(data).hexdigest()[:8]}")
        os.makedirs(folder, exist_ok=True)
        shutil.copyfile(wav, f"{folder}/clip_1.wav")
        transcript = ""
        if os.path.exists(wav[:-4] + ".txt"):
            with open(wav[:-4] + ".txt", encoding="utf-8") as f:
                transcript = f.read().strip()
            shutil.copyfile(wav[:-4] + ".txt", f"{folder}/clip_1.txt")
        for x in [c] + [x for x in cast if x.base_voice_profile.same_voice_as == c.tag and x.tag != c.tag]:
            x.base_voice_profile.reference_audio_path = f"{folder}/clip_1.wav"
            x.base_voice_profile.seed_dialogue = transcript

    def choose_candidate(self, tag: str, number: int) -> None:
        cast = self.cast()
        c = self._find(cast, tag)
        wav = f"{self.pending_dir(tag)}/cand_{int(number)}.wav"
        if not os.path.exists(wav):
            raise BookError("That voice is no longer on offer.")
        c.base_voice_profile.same_voice_as = ""           # a voice of their own
        self.use_voice(cast, c, wav)
        c.base_voice_profile.voice_locked = True
        self.save_cast(cast)
        shutil.rmtree(self.pending_dir(tag), ignore_errors=True)

    def discard_candidates(self, tag: str) -> None:
        self._find(self.cast(), tag)
        shutil.rmtree(self.pending_dir(tag), ignore_errors=True)

    def lock(self, tag: str, locked: bool) -> None:
        cast = self.cast()
        c = self._find(cast, tag)
        if locked and not self.voice_file(c):
            raise BookError("There is no voice to lock yet.")
        c.base_voice_profile.voice_locked = locked
        self.save_cast(cast)

    def description(self, c: Character) -> str:
        """The text a voice design would be made from."""
        from src.audio.voice_designer import describe
        region = self._json(self.path("voices", "designed", self.slug, "region.json"), None)
        return describe(c, c.base_voice_profile.accent, region)

    # ---- words ------------------------------------------------------------ #
    def _words_path(self) -> str:
        return self.path("pronunciations", f"{self.slug}.json")

    def words(self) -> dict:
        return self._json(self._words_path(), {})

    def save_words(self, table: dict) -> None:
        self._write(self._words_path(), json.dumps(table, indent=2, ensure_ascii=False))

    def set_word(self, term: str, respelling: str | None, status: str | None) -> None:
        table = self.words()
        if term not in table:
            raise BookError("No such word.")
        entry = table[term]
        if respelling is not None:
            respelling = " ".join(respelling.split())[:80]
            if not respelling:
                raise BookError("The respelling is empty. Reject the word to leave it as written.")
            if respelling != entry.get("respelling"):
                entry.update(respelling=respelling, status="proposed", edited=True)
        if status:
            if status not in ("proposed", "approved", "rejected"):
                raise BookError("Unknown status.")
            entry["status"] = status
        self.save_words(table)

    def approve_heard(self) -> int:
        table = self.words()
        ready = [e for e in table.values()
                 if e.get("status") == "proposed" and e.get("auditioned") == e.get("respelling")]
        for e in ready:
            e["status"] = "approved"
        self.save_words(table)
        return len(ready)

    def mark_heard(self, term: str) -> None:
        """The user has played the current spelling, so it may be approved with the others heard."""
        table = self.words()
        if term in table and os.path.exists(self.audition_path(term)):
            table[term]["auditioned"] = table[term].get("respelling")
            self.save_words(table)

    def audition_path(self, term: str) -> str:
        """Where the recording of a word's current respelling goes."""
        entry = self.words().get(term, {})
        key = hashlib.md5(f"{term}|{entry.get('respelling')}".encode()).hexdigest()[:12]
        return self.path("auditions", f"{key}.wav")
