import json
import re
from src.llm import completion
from rich.console import Console
from src.models.schemas import RawCharacterSighting, DiscoveredCharacter

console = Console()

BATCH_SIZE = 200
OVERLAP = 50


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
            "If there is no narrator character (e.g. pure dialogue with no narrative voice), "
            "do not invent one.\n"
            "Output the JSON array and nothing else."
        )
        response = completion(
            model=self.model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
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

    def _merge_sightings(
        self, all_sightings: list[RawCharacterSighting]
    ) -> list[DiscoveredCharacter]:
        """
        Ask the LLM to deduplicate and consolidate all raw sightings into a
        canonical character list and assign stable tags.
        """
        sightings_json = json.dumps(
            [s.model_dump() for s in all_sightings], indent=2
        )
        prompt = (
            "You are a strict data extraction system.\n"
            "Below is a list of character sightings collected from different windows of a story. "
            "The same character may appear multiple times under different names or aliases.\n\n"
            f"{sightings_json}\n\n"
            "Merge them into a deduplicated list of unique characters.\n"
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
        all_sightings: list[RawCharacterSighting] = []
        known_names: list[str] = []

        total_chunks = max(1, (len(lines) - OVERLAP) // step)
        chunk_num = 0

        for i in range(0, len(lines), step):
            chunk_num += 1
            chunk = "\n".join(lines[i : i + BATCH_SIZE])
            if progress_callback:
                progress_callback(
                    f"[cyan]Scanning chunk {chunk_num}/{total_chunks} "
                    f"(lines {i}–{min(i + BATCH_SIZE, len(lines))})...[/cyan]"
                )
            sightings = self._extract_characters_from_chunk(chunk, known_names)
            # Keep known_names updated so later chunks get better alias hints
            for s in sightings:
                if s.name not in known_names:
                    known_names.append(s.name)
                for alias in s.aliases:
                    if alias not in known_names:
                        known_names.append(alias)
            all_sightings.extend(sightings)

        if progress_callback:
            progress_callback("[cyan]Merging and deduplicating characters...[/cyan]")

        return self._merge_sightings(all_sightings)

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
        self, character: DiscoveredCharacter, passages: str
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
        prompt = (
            f"You are analysing the character \"{character.canonical_name}\" "
            f"({aliases_str}) from a story.{narrator_hint}\n\n"
            "Here are the relevant passages featuring this character:\n\n"
            f"{passages}\n\n"
            "Based ONLY on evidence in the text, infer the following voice attributes.\n"
            "Reply with a JSON object only — no explanation, no markdown fences.\n"
            "Keys:\n"
            '  "gender"               : "male" | "female" | "unknown"\n'
            '  "age_range"            : "child (0-12)" | "teen (13-17)" | '
            '"young_adult (18-30)" | "adult (31-55)" | "elder (55+)" | "unknown"\n'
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
            'If there is not enough evidence for a field, use "unknown".\n'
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
            return VoiceProfile(**data)
        except Exception as e:
            console.print(
                f"[yellow]Warning: Could not parse VoiceProfile for "
                f"{character.canonical_name}: {e}[/yellow]"
            )
            return VoiceProfile()

    def profile_characters(
        self,
        text: str,
        discovered: list[DiscoveredCharacter],
        progress_callback=None,
    ) -> list["Character"]:
        """
        Phase 2.2 — For each discovered character, extract relevant passages
        and query the LLM to produce a full VoiceProfile.
        Returns a list of complete Character records.
        """
        from src.models.schemas import Character

        lines = text.split("\n")
        characters: list[Character] = []

        for idx, disc in enumerate(discovered, 1):
            if progress_callback:
                progress_callback(
                    f"[cyan]Profiling {disc.canonical_name} "
                    f"({idx}/{len(discovered)})...[/cyan]"
                )
            passages = self._extract_relevant_passages(lines, disc)
            voice_profile = self._build_voice_profile(disc, passages)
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
