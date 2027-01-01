import json
import os
import re
from src.llm import completion
from rich.console import Console
from src.models.schemas import RawCharacterSighting, DiscoveredCharacter

console = Console()

BATCH_SIZE = 200
OVERLAP = 50


def age_range_for(age: int) -> str:
    """The profile's age label for an age in years."""
    if age < 13:
        return "child (0-12)"
    if age < 18:
        return "teen (13-17)"
    if age <= 30:
        return "young_adult (18-30)"
    if age <= 55:
        return "adult (31-55)"
    return "elder (55+)"


_FEMALE = re.compile(r"\b(miss|mrs|madam|madame|ms|lady|queen|princess|countess|duchess|landlady|wife|daughter|"
                     r"mother|sister|widow|niece|aunt|grandmother|girl|maid)\b", re.I)
_MALE = re.compile(r"\b(mr|sir|lord|king|prince|count|duke|baron|landlord|husband|son|father|brother|uncle|"
                   r"grandfather|boy|man)\b", re.I)


def gender_from_names(character, relationships: str, model_gender: str) -> str:
    """The model's gender, corrected when the character's own names or main relationship say otherwise
    ('Madam Mina', "Jonathan's wife" are female; 'Mr', 'Lord', 'husband of' are male). A rule is only applied when
    it is one-sided, so ambiguous cases keep the model's answer."""
    first = (relationships or "").strip().lower()
    role = re.match(r"(wife|daughter|mother|sister|widow|niece|aunt|grandmother|husband|son|father|brother|uncle|"
                    r"grandfather)\b", first)
    text = " ".join([character.canonical_name] + list(character.aliases) + ([role.group(1)] if role else []))
    f, m = bool(_FEMALE.search(text)), bool(_MALE.search(text))
    if f and not m and model_gender != "female":
        return "female"
    if m and not f and model_gender != "male":
        return "male"
    return model_gender


_PARENTS = re.compile(r"\bparents\b", re.I)
_FATHERLY = re.compile(r"\b(father|dad|daddy|papa|appa)\b", re.I)
_MOTHERLY = re.compile(r"\b(mother|mom|mum|mummy|mama|amma)\b", re.I)


def split_parents(characters: list[DiscoveredCharacter]) -> list[DiscoveredCharacter]:
    """One voice cannot be two people: "Akash's parents" becomes "Akash's father" and "Akash's mother", unless the
    model has listed them already. The prompts ask for this; this catches the times they are not followed."""
    taken = {n.lower() for c in characters for n in [c.canonical_name, *c.aliases] if not _PARENTS.search(n)}
    number = max((int(c.tag.rsplit("_", 1)[1]) for c in characters if c.tag.rsplit("_", 1)[-1].isdigit()), default=0)
    out = []
    for c in characters:
        if not _PARENTS.search(c.canonical_name) or c.is_narrator:
            out.append(c)
            continue
        tag = c.tag
        for word, pattern in (("father", _FATHERLY), ("mother", _MOTHERLY)):
            name = _PARENTS.sub(word, c.canonical_name)
            if name.lower() in taken:
                continue
            if tag is None:
                number += 1
                tag = f"CHARACTER_{number}"
            aliases = [a for a in c.aliases if pattern.search(a) and a.lower() != name.lower()]
            out.append(c.model_copy(update={"tag": tag, "canonical_name": name, "aliases": aliases}))
            tag = None
    return out


class CharacterExtractor:
    def __init__(self, model_name: str):
        self.model_name = model_name

    # ------------------------------------------------------------------ #
    #  Pass 2.1 — Discovery                                               #
    # ------------------------------------------------------------------ #

    def _extract_characters_from_chunk(
        self, chunk: str, known_characters: list[str]
    ) -> list[RawCharacterSighting]:
        """
        Ask the LLM to list all characters appearing in a single chunk.
        `known_characters` gives the LLM context of names already found,
        so it can recognise aliases more reliably.
        """
        known_str = (
            f"Characters already found: {', '.join(known_characters)}\n\n"
            if known_characters else ""
        )
        prompt = (
            "You are a strict data extraction system analysing a story excerpt.\n"
            f"{known_str}"
            "List every character (including a NARRATOR if the story has one) "
            "who appears or is meaningfully referenced in the text below.\n\n"
            f"{chunk}\n\n"
            "Reply with a JSON array only — no explanation, no markdown fences.\n"
            "Each element must have these keys:\n"
            '  "name"       : the most complete name seen in this excerpt\n'
            '  "aliases"    : other names/titles used for this person in the excerpt\n'
            '  "role_hint"  : one of protagonist | antagonist | supporting | narrator\n'
            '  "notes"      : brief text clues about age, gender, accent, or personality\n\n'
            "Each element is ONE person, because each needs a voice of their own. Never list a couple or group as "
            "one character: for \"Ravi's parents\" list \"Ravi's father\" and \"Ravi's mother\".\n"
            "If there is no narrator character (e.g. pure dialogue with no narrative voice), "
            "do not invent one.\n"
            "Output the JSON array and nothing else."
        )
        response = completion(
            model=self.model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            fast=True,
        )
        raw = response.choices[0].message.content.strip()
        # Strip accidental markdown fences
        raw = re.sub(r"^```[a-z]*\n?", "", raw)
        raw = re.sub(r"\n?```$", "", raw)
        try:
            data = json.loads(raw)
            return [RawCharacterSighting(**item) for item in data]
        except Exception as e:
            console.print(f"[yellow]Warning: Could not parse character chunk: {e}[/yellow]")
            return []

    @staticmethod
    def _norm(name: str) -> str:
        n = re.sub(r"\([^)]*\)", "", name or "").lower().strip(" .,;:'\"")
        return re.sub(r"^(the|a|an)\s+", "", n).strip()

    def _cluster(self, sightings: list[RawCharacterSighting]) -> list[dict]:
        """Group sightings that share a name or alias (so a long book's hundreds of sightings become a manageable
        list), recording in how many windows each person was seen."""
        parent = list(range(len(sightings)))

        def find(a: int) -> int:
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        # Link two sightings only through their PRIMARY names: equal ("the Coach Driver" = "Coach Driver"), or one a
        # whole-word part of the other ("Dracula" in "Count Dracula"). Aliases are never used as bridges, because
        # generic ones ("the Herr", "the driver", "he") are shared by different people.
        toks = [re.findall(r"[a-z']+", self._norm(s.name)) for s in sightings]
        proper = [bool(s.name.strip()[:1].isupper()) for s in sightings]

        def linked(a: int, b: int) -> bool:
            ta, tb = toks[a], toks[b]
            if not ta or not tb:
                return False
            if ta == tb:
                return True
            short, long_, sp = (ta, tb, proper[a]) if len(ta) < len(tb) else (tb, ta, proper[b])
            if len(short) >= 2 or sp:                      # a lone lower-case word ("driver") is too generic
                return any(long_[k : k + len(short)] == short for k in range(len(long_) - len(short) + 1))
            return False

        by_first: dict[str, list[int]] = {}
        for i, t in enumerate(toks):
            for w in set(t):
                for j in by_first.get(w, []):
                    if find(i) != find(j) and linked(i, j):
                        parent[find(i)] = find(j)
                by_first.setdefault(w, []).append(i)
        groups: dict[int, list[RawCharacterSighting]] = {}
        for i, s in enumerate(sightings):
            groups.setdefault(find(i), []).append(s)
        out = []
        for members in groups.values():
            names = [m.name for m in members]
            best = max(set(names), key=lambda x: (names.count(x), len(x)))
            aliases = sorted({a for m in members for a in [m.name] + list(m.aliases)} - {best})
            notes = []
            for m in members:
                t = (m.notes or "").strip()[:160]
                if t and t not in notes and len(notes) < 4:
                    notes.append(t)
            roles = [m.role_hint for m in members]
            out.append({"name": best, "aliases": aliases[:12], "role_hint": max(set(roles), key=roles.count),
                        "notes": " | ".join(notes), "windows_seen": len(members)})
        return sorted(out, key=lambda d: self._norm(d["name"]))

    def _merge_sightings(
        self, all_sightings: list[RawCharacterSighting]
    ) -> list[DiscoveredCharacter]:
        """Merge the sightings of every window into one list of characters. A short story goes to the LLM in one
        call; a long book is clustered first and merged in batches, then once more across the batches."""
        clusters = self._cluster(all_sightings)
        batch = int(os.getenv("MERGE_BATCH", "90"))
        if len(clusters) <= batch:
            return self._merge_llm(clusters)
        stage1: list[DiscoveredCharacter] = []
        for i in range(0, len(clusters), batch):
            stage1.extend(self._merge_llm(clusters[i : i + batch]))
        again = [{"name": c.canonical_name, "aliases": c.aliases, "role_hint": c.role, "notes": c.notes,
                  "windows_seen": 1} for c in stage1]
        return self._merge_llm(again)

    def _merge_llm(self, all_sightings: list[dict]) -> list[DiscoveredCharacter]:
        """
        Ask the LLM to deduplicate and consolidate raw sightings into a
        canonical character list and assign stable tags.
        """
        sightings_json = json.dumps(all_sightings, indent=2)
        prompt = (
            "You are a strict data extraction system.\n"
            "Below is a list of character sightings collected from different windows of a story. "
            "The same character may appear multiple times under different names or aliases.\n\n"
            f"{sightings_json}\n\n"
            "Merge them into a deduplicated list of unique characters. Each item records how many windows it was "
            "seen in (\"windows_seen\"): a name seen in only one window and not clearly a person who acts or speaks "
            "(an animal, a crowd, a quotation, a generic group) is usually not a character.\n"
            "Each entry is ONE person. Split a couple or group such as \"Ravi's parents\" into \"Ravi's father\" and "
            "\"Ravi's mother\" when either speaks.\n"
            "Assign each character a stable short tag: CHARACTER_1, CHARACTER_2, … "
            "(use NARRATOR for the narrator if present). "
            "Order by importance (protagonists first, narrator last).\n\n"
            "CRITICAL — set \"is_active_participant\" carefully:\n"
            "  true  = the character is present in scenes, drives the plot, speaks dialogue, "
            "or meaningfully interacts (even silently). Include the narrator.\n"
            "  false = the character is only mentioned in passing, used in a metaphor, "
            "simile, or historical reference (e.g. 'King Solomon', 'the grocer', 'a wit').\n\n"
            "Reply with a JSON array only — no explanation, no markdown fences.\n"
            "Each element must have these keys:\n"
            '  "tag"                  : e.g. CHARACTER_1\n'
            '  "canonical_name"       : the most complete / formal name\n'
            '  "aliases"              : all other names this character is known by\n'
            '  "role"                 : protagonist | antagonist | supporting | narrator\n'
            '  "is_narrator"          : true or false\n'
            '  "is_active_participant": true or false\n'
            '  "notes"                : merged notes from all sightings\n'
            "Output the JSON array and nothing else."
        )
        response = completion(
            model=self.model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
        )
        raw = response.choices[0].message.content.strip()
        raw = re.sub(r"^```[a-z]*\n?", "", raw)
        raw = re.sub(r"\n?```$", "", raw)
        try:
            data = json.loads(raw)
            all_characters = [
                DiscoveredCharacter(
                    tag=item.get("tag", f"CHARACTER_{i+1}"),
                    canonical_name=item.get("canonical_name", "Unknown"),
                    aliases=item.get("aliases", []),
                    role=item.get("role", "supporting"),
                    is_narrator=item.get("is_narrator", False),
                    is_active_participant=item.get("is_active_participant", True),
                    notes=item.get("notes", ""),
                )
                for i, item in enumerate(data)
            ]
            # Filter to only characters who actively participate in the story
            active = [c for c in all_characters if c.is_active_participant]
            filtered_out = [c.canonical_name for c in all_characters if not c.is_active_participant]
            if filtered_out:
                console.print(
                    f"[dim]Filtered out {len(filtered_out)} referenced-only character(s): "
                    f"{', '.join(filtered_out)}[/dim]"
                )
            return active
        except Exception as e:
            console.print(f"[red]Error merging character sightings: {e}[/red]")
            return []

    def discover_characters(
        self, text: str, progress_callback=None
    ) -> list[DiscoveredCharacter]:
        """
        Phase 2.1 — Slide a 200-line / 50-line-overlap window over the cleaned
        story text, collecting character sightings, then merge into a canonical list.
        """
        lines = text.split("\n")
        step = BATCH_SIZE - OVERLAP
        starts = list(range(0, len(lines), step))
        total_chunks = len(starts)
        workers = max(1, int(os.getenv("DISCOVERY_WORKERS", "6")))
        results: dict[int, list[RawCharacterSighting]] = {}
        failed: list[int] = []

        def scan(k: int, known: list[str]) -> list[RawCharacterSighting]:
            i = starts[k]
            return self._extract_characters_from_chunk("\n".join(lines[i : i + BATCH_SIZE]), known)

        def note(finished: int, k: int):
            if progress_callback:
                i = starts[k]
                progress_callback(f"[cyan]Scanning chunk {min(finished + 1, total_chunks)}/{total_chunks} "
                                  f"(lines {i}–{min(i + BATCH_SIZE, len(lines))})...[/cyan]", finished, total_chunks)

        if workers == 1:
            # one window at a time: each window is told the names already found, which helps alias recognition
            known_names: list[str] = []
            for k in range(total_chunks):
                note(k, k)
                sightings = scan(k, known_names)
                for s in sightings:
                    for n in [s.name] + list(s.aliases):
                        if n not in known_names:
                            known_names.append(n)
                results[k] = sightings
        else:
            # windows are independent, so several run at once; names are reconciled in the merge step
            from concurrent.futures import ThreadPoolExecutor, as_completed
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(scan, k, []): k for k in range(total_chunks)}
                for done, fut in enumerate(as_completed(futures), 1):
                    k = futures[fut]
                    note(done, k)
                    try:
                        results[k] = fut.result()
                    except Exception as e:
                        failed.append(k)
                        console.print(f"[yellow]Window {k + 1} failed ({type(e).__name__}); will retry[/yellow]")
            for k in sorted(failed):                           # one more try, one at a time
                try:
                    results[k] = scan(k, [])
                except Exception as e:
                    console.print(f"[red]Window {k + 1} (lines {starts[k]}-) failed again: {e}[/red]")
                    results[k] = []
        all_sightings = [s for k in sorted(results) for s in results[k]]

        if progress_callback:
            progress_callback("[cyan]Merging and deduplicating characters...[/cyan]", total_chunks, total_chunks)

        return split_parents(self._merge_sightings(all_sightings))

    # ------------------------------------------------------------------ #
    #  Pass 2.2 — Deep Profiling                                          #
    # ------------------------------------------------------------------ #

    def _extract_relevant_passages(
        self, lines: list[str], character: DiscoveredCharacter, context_lines: int = 3
    ) -> str:
        """
        Extract all lines that mention the character's name or any alias,
        with a few lines of surrounding context for speech/tone cues.
        """
        all_names = [character.canonical_name] + character.aliases
        # Build a regex that matches any of the names (case-insensitive)
        pattern = re.compile(
            "|".join(re.escape(n) for n in all_names if n),
            re.IGNORECASE
        )
        relevant_indices: set[int] = set()
        for i, line in enumerate(lines):
            if pattern.search(line):
                for j in range(
                    max(0, i - context_lines),
                    min(len(lines), i + context_lines + 1)
                ):
                    relevant_indices.add(j)

        if not relevant_indices:
            # Narrator fallback — return first 100 lines to capture narrative voice
            return "\n".join(lines[:100])

        return "\n".join(lines[i] for i in sorted(relevant_indices))

    def _build_voice_profile(
        self, character: DiscoveredCharacter, passages: str, roster: str = ""
    ) -> "VoiceProfile":
        """Ask the LLM to infer voice attributes from the character's passages."""
        from src.models.schemas import VoiceProfile

        aliases_str = (
            f"also known as: {', '.join(character.aliases)}"
            if character.aliases else "no other names"
        )
        narrator_hint = (
            " This character is the NARRATOR — focus on narrative voice, tone, and pacing, "
            "and for seed_dialogue select the opening or most evocative sentence from the passages."
            if character.is_narrator else ""
        )
        cast_block = (
            "The full cast of the story (use it for family relationships and for relative ages):\n"
            f"{roster}\n\n" if roster else ""
        )
        notes_block = f"Notes gathered earlier about this character: {character.notes}\n\n" if character.notes else ""
        prompt = (
            f"You are analysing the character \"{character.canonical_name}\" "
            f"({aliases_str}) from a story.{narrator_hint}\n\n"
            f"{cast_block}{notes_block}"
            "Here are passages from the story about this character:\n\n"
            f"{passages}\n\n"
            "Based ONLY on evidence in the text, infer the following voice attributes.\n"
            "Reply with a JSON object only — no explanation, no markdown fences.\n"
            "Keys:\n"
            '  "gender"               : "male" | "female" | "unknown"\n'
            '  "age_estimate"         : the character\'s age in years as an integer, or 0 if there is no evidence. '
            'Prefer an age stated in the text. Otherwise infer it from relationships and generations '
            '(for example the mother of a 25-year-old is about 45 to 55, and her own mother about 70 to 80). '
            'Do not fall back on a round number out of habit.\n'
            '  "age_basis"            : one short phrase saying what the estimate rests on '
            '(e.g. "says she is 79", "mother of a 25-year-old")\n'
            '  "age_range"            : "child (0-12)" | "teen (13-17)" | '
            '"young_adult (18-30)" | "adult (31-55)" | "elder (55+)" | "unknown"\n'
            '  "relationships"        : this character\'s family and key relationships to the other cast members, '
            'one short string (e.g. "mother of Abinaya; wife of Sudhakar")\n'
            '  "accent"               : e.g. "american_neutral" | "british_rp" | '
            '"russian" | "french" | "cockney" | "unknown"\n'
            '  "social_class"         : "working" | "middle" | "upper" | "unknown"\n'
            '  "speech_style"         : e.g. "formal" | "informal" | "terse" | '
            '"verbose" | "poetic" | "blunt"\n'
            '  "temperament"          : e.g. "calm" | "anxious" | "commanding" | '
            '"gentle" | "cold" | "passionate"\n'
            '  "physical_voice_notes" : any textual clues about voice quality '
            '(e.g. "speaks softly", "booming laugh", "measured cadence"). Empty string if no evidence.\n'
            '  "parler_description"  : A rich, precise 1-2 sentence prompt for a voice generation model (Parler-TTS) '
            'describing speaker gender, age, vocal pitch/texture (e.g. raspy, warm, breathy), pacing, temperament, and accent, '
            'ending with "The recording is high quality and very clean in a quiet room."\n'
            '  "seed_dialogue"        : An iconic, expressive 10-25 word dialogue quote spoken by this character in the passages '
            '(or an evocative narration excerpt if Narrator). This will be synthesized as the character\'s master seed voice.\n\n'
            'If there is not enough evidence for a field, use "unknown" (or 0 for age_estimate).\n'
            "Output the JSON object and nothing else."
        )
        response = completion(
            model=self.model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
        )
        raw = response.choices[0].message.content.strip()
        raw = re.sub(r"^```[a-z]*\n?", "", raw)
        raw = re.sub(r"\n?```$", "", raw)
        try:
            data = json.loads(raw)
            try:
                est = int(float(data.get("age_estimate") or 0))
            except (TypeError, ValueError):
                est = 0
            data["age_estimate"] = est if 0 < est < 120 else 0
            for k in ("age_basis", "relationships"):
                v = data.get(k)
                data[k] = "; ".join(str(x) for x in v) if isinstance(v, list) else str(v or "")
            profile = VoiceProfile(**data)
            if profile.age_estimate:
                profile.age_range = age_range_for(profile.age_estimate)   # keep the label consistent with the number
            profile.gender = gender_from_names(character, profile.relationships, profile.gender)
            return profile
        except Exception as e:
            console.print(
                f"[yellow]Warning: Could not parse VoiceProfile for "
                f"{character.canonical_name}: {e}[/yellow]"
            )
            return VoiceProfile()

    @staticmethod
    def _roster(discovered: list[DiscoveredCharacter]) -> str:
        lines = []
        for d in discovered:
            if d.is_narrator:
                continue
            also = f"; also called {', '.join(d.aliases[:4])}" if d.aliases else ""
            note = f"; notes: {d.notes[:160]}" if d.notes else ""
            lines.append(f"- {d.canonical_name} ({d.role or 'character'}){also}{note}")
        return "\n".join(lines)

    def evidence(self, disc: DiscoveredCharacter, lines: list[str], index=None) -> str:
        """Passages to profile a character from: question-driven retrieval when an index exists, else name matches."""
        if index is not None and not disc.is_narrator:
            from src.extractors.story_index import evidence_for
            text = evidence_for(index, disc.canonical_name, disc.aliases)
            if text.strip():
                return text
        return self._extract_relevant_passages(lines, disc)

    def profile_characters(
        self,
        text: str,
        discovered: list[DiscoveredCharacter],
        progress_callback=None,
        index=None,
    ) -> list["Character"]:
        """
        Phase 2.2 — For each discovered character, gather evidence (by question when a story index is given,
        otherwise by name) and query the LLM, together with the whole cast list, for a full VoiceProfile.
        Returns a list of complete Character records.
        """
        from src.models.schemas import Character

        lines = text.split("\n")
        roster = self._roster(discovered)
        characters: list[Character] = []

        for idx, disc in enumerate(discovered, 1):
            if progress_callback:
                progress_callback(
                    f"[cyan]Profiling {disc.canonical_name} "
                    f"({idx}/{len(discovered)})...[/cyan]", idx - 1, len(discovered)
                )
            passages = self.evidence(disc, lines, index)
            voice_profile = self._build_voice_profile(disc, passages, roster)
            characters.append(
                Character(
                    tag=disc.tag,
                    canonical_name=disc.canonical_name,
                    aliases=disc.aliases,
                    role=disc.role,
                    is_narrator=disc.is_narrator,
                    base_voice_profile=voice_profile,
                )
            )

        return characters
