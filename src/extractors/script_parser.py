import json
import re
from src.llm import completion
from rich.console import Console
from src.models.schemas import ScriptNode, Character

console = Console()

PARA_BATCH = 20       # paragraphs sent to LLM per call (the tagging window)
PARA_CONTEXT = 3      # preceding paragraphs sent as context only (not re-tagged)

# Patterns that indicate a chapter or section heading
CHAPTER_PATTERNS = [
    re.compile(r'^\s*chapter\s+[\divxlc]+', re.IGNORECASE),  # "Chapter 1", "Chapter IV"
    re.compile(r'^\s*[IVXLC]+\.\s*$'),                        # "I.", "II.", standalone Roman numerals
    re.compile(r'^\s*PART\s+[\divxlc]+', re.IGNORECASE),      # "Part 1", "Part II"
    re.compile(r'^\s*[IVX]+\.\s+[A-Z]'),                      # "I. A SCANDAL IN BOHEMIA"
    re.compile(r'^\s*\d+\.\s*$'),                              # "1.", "2." standalone
]


def _is_chapter_heading(para: str) -> bool:
    """Return True if the paragraph looks like a chapter or section heading."""
    stripped = para.strip()
    if len(stripped) > 120:          # headings are short
        return False
    if '\n' in stripped:             # headings are a single line
        return False
    return any(p.match(stripped) for p in CHAPTER_PATTERNS)


class ScriptParser:
    def __init__(self, model_name: str):
        self.model_name = model_name

    # ------------------------------------------------------------------ #
    #  Helpers                                                            #
    # ------------------------------------------------------------------ #

    def _split_paragraphs(self, text: str) -> list[str]:
        """Split cleaned text on blank lines, discarding empty results."""
        paras = re.split(r'\n{2,}', text.strip())
        return [p.strip() for p in paras if p.strip()]

    def _detect_chapter_boundaries(self, paragraphs: list[str]) -> dict[int, int]:
        """
        Pre-scan paragraphs to find chapter headings.
        Returns a dict mapping paragraph_index → chapter_index.
        Chapter headings themselves are skipped (not added to script nodes);
        the chapter_index increments and is propagated to subsequent paragraphs.
        """
        para_to_chapter: dict[int, int] = {}
        chapter_idx = 0
        for i, para in enumerate(paragraphs):
            if _is_chapter_heading(para):
                chapter_idx += 1
            para_to_chapter[i] = chapter_idx
        return para_to_chapter

    def _build_character_roster(self, characters: list[Character]) -> str:
        """Format the character list into a compact string for LLM prompts."""
        lines = []
        for c in characters:
            aliases = ", ".join(c.aliases) if c.aliases else "none"
            lines.append(
                f"  {c.tag} = {c.canonical_name} (aliases: {aliases}, role: {c.role})"
            )
        return "\n".join(lines)

    def _parse_batch(
        self,
        paragraphs: list[str],
        para_indices: list[int],
        context_paragraphs: list[str],
        characters: list[Character],
        node_offset: int,
        para_to_chapter: dict[int, int],
    ) -> list[ScriptNode]:
        """
        Ask the LLM to tag a batch of paragraphs with speaker tags.
        `context_paragraphs` are provided for continuity but NOT tagged.
        Returns a list of ScriptNodes with full structural metadata.
        """
        roster = self._build_character_roster(characters)

        context_block = ""
        if context_paragraphs:
            context_block = (
                "PRECEDING CONTEXT (do NOT tag these — for continuity only):\n"
                + "\n\n".join(
                    f"[CTX-{i+1}] {p}" for i, p in enumerate(context_paragraphs)
                )
                + "\n\n"
            )

        numbered_paras = "\n\n".join(
            f"[P{i+1}] {p}" for i, p in enumerate(paragraphs)
        )

        prompt = (
            "You are a strict script tagging system for a story.\n\n"
            "CHARACTER ROSTER:\n"
            f"{roster}\n\n"
            f"{context_block}"
            "PARAGRAPHS TO TAG:\n"
            f"{numbered_paras}\n\n"
            "Instructions:\n"
            "1. Tag each [P#] paragraph. A single paragraph may contain MULTIPLE speakers "
            "(e.g. dialogue interrupted by narration). Split it into separate nodes.\n"
            "2. CRITICAL — Embedded Speech Tags:\n"
            "   When dialogue is interrupted by narration (e.g. \"If Jim doesn't kill me,\" she said to herself, \"before he takes a second look...\"), "
            "you MUST split it into separate nodes:\n"
            '   - Node 1 (dialogue, CHARACTER_1): "If Jim doesn\'t kill me,"\n'
            '   - Node 2 (narration, NARRATOR): she said to herself,\n'
            '   - Node 3 (dialogue, CHARACTER_1): "before he takes a second look..."\n'
            "   NEVER include speech tags like 'she said', 'said Della', 'asked Jim' inside a dialogue node. Dialogue nodes contain ONLY the spoken words.\n"
            "   A letter, note or message belongs to its writer: tag all of it with the writer, including the "
            "greeting and the signature, even though it has no quotation marks.\n"
            "3. For each node output:\n"
            '   "para_ref"    : the [P#] label this node came from (e.g. "P1", "P3")\n'
            '   "speaker_tag" : one of the CHARACTER tags above, or NARRATOR\n'
            '   "node_type"   : "dialogue" if spoken aloud, otherwise "narration"\n'
            '   "text"        : the verbatim text with all punctuation intact\n'
            "4. Every [P#] must produce at least one node. Do not skip any.\n"
            "5. Reply with a JSON array only — no explanation, no markdown fences.\n"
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

        nodes: list[ScriptNode] = []
        tag_to_name = {c.tag: c.canonical_name for c in characters}

        def _split_embedded_speech_tags(item: dict) -> list[dict]:
            """Ensure embedded narrative speech tags inside dialogue nodes are split out."""
            raw_text = " ".join(item.get("text", "").split())
            node_type = item.get("node_type", "narration")
            speaker_tag = item.get("speaker_tag", "NARRATOR")
            para_ref = item.get("para_ref", "P1")

            if node_type != "dialogue":
                return [{"para_ref": para_ref, "speaker_tag": speaker_tag, "node_type": node_type, "text": raw_text}]

            # Check for: "dialogue," speech tag, "dialogue"
            mid_split = re.compile(
                r'^("[^"]+")\s*([^"]*?\b(?:said|asked|cried|replied|whispered|remarked|thought|answered|shouted|exclaimed)\b[^"]*?[,.]?)\s*("[^"]+")$',
                re.IGNORECASE
            )
            m = mid_split.match(raw_text)
            if m:
                return [
                    {"para_ref": para_ref, "speaker_tag": speaker_tag, "node_type": "dialogue", "text": m.group(1).strip()},
                    {"para_ref": para_ref, "speaker_tag": "NARRATOR", "node_type": "narration", "text": m.group(2).strip()},
                    {"para_ref": para_ref, "speaker_tag": speaker_tag, "node_type": "dialogue", "text": m.group(3).strip()},
                ]

            # Check for: "dialogue," speech tag.
            end_split = re.compile(
                r'^("[^"]+")\s*([^"]*?\b(?:said|asked|cried|replied|whispered|remarked|thought|answered|shouted|exclaimed)\b[^"]*?[,.]?)$',
                re.IGNORECASE
            )
            m2 = end_split.match(raw_text)
            if m2:
                return [
                    {"para_ref": para_ref, "speaker_tag": speaker_tag, "node_type": "dialogue", "text": m2.group(1).strip()},
                    {"para_ref": para_ref, "speaker_tag": "NARRATOR", "node_type": "narration", "text": m2.group(2).strip()},
                ]

            return [{"para_ref": para_ref, "speaker_tag": speaker_tag, "node_type": node_type, "text": raw_text}]

        try:
            raw_data = json.loads(raw)
            # Expand items through splitting helper
            processed_data = []
            for raw_item in raw_data:
                processed_data.extend(_split_embedded_speech_tags(raw_item))

            for item in processed_data:
                tag = item.get("speaker_tag", "NARRATOR")
                para_ref_str = item.get("para_ref", "P1").lstrip("P")
                try:
                    local_idx = int(para_ref_str) - 1   # 0-indexed within batch
                except ValueError:
                    local_idx = 0
                local_idx = max(0, min(local_idx, len(para_indices) - 1))
                abs_para_idx = para_indices[local_idx]
                chapter_idx = para_to_chapter.get(abs_para_idx, 0)

                clean_text = " ".join(item.get("text", "").split())
                if not clean_text:
                    continue

                nodes.append(
                    ScriptNode(
                        node_index=node_offset + len(nodes),
                        speaker_tag=tag,
                        speaker_name=tag_to_name.get(tag, tag),
                        node_type=item.get("node_type", "narration"),
                        text=clean_text,
                        paragraph_index=abs_para_idx,
                        is_paragraph_start=False,  # Computed cleanly in post-processing
                        is_paragraph_end=False,    # Computed cleanly in post-processing
                        chapter_index=chapter_idx,
                        is_chapter_start=False,    # Computed cleanly in post-processing
                    )
                )
        except Exception as e:
            console.print(f"[yellow]Warning: Could not parse script batch: {e}[/yellow]")
            # Fallback: treat the whole batch as narration nodes
            for local_i, (para, abs_idx) in enumerate(zip(paragraphs, para_indices)):
                chapter_idx = para_to_chapter.get(abs_idx, 0)
                clean_text = " ".join(para.split())
                nodes.append(
                    ScriptNode(
                        node_index=node_offset + local_i,
                        speaker_tag="NARRATOR",
                        speaker_name="NARRATOR",
                        node_type="narration",
                        text=clean_text,
                        paragraph_index=abs_idx,
                        is_paragraph_start=False,
                        is_paragraph_end=False,
                        chapter_index=chapter_idx,
                        is_chapter_start=False,
                    )
                )
        return nodes

    # ------------------------------------------------------------------ #
    #  Phase 3 — Script Parsing                                           #
    # ------------------------------------------------------------------ #

    def parse(
        self,
        text: str,
        characters: list[Character],
        progress_callback=None,
    ) -> list[ScriptNode]:
        """
        Phase 3 — Convert cleaned story text into a flat list of speaker-tagged
        ScriptNodes with full structural metadata (paragraph and chapter boundaries).
        """
        all_paragraphs = self._split_paragraphs(text)
        para_to_chapter = self._detect_chapter_boundaries(all_paragraphs)

        # Filter out chapter heading paragraphs — they set the chapter counter
        # but produce no audio nodes themselves
        content_paragraphs: list[tuple[int, str]] = [
            (i, p) for i, p in enumerate(all_paragraphs)
            if not _is_chapter_heading(p)
        ]

        total = len(content_paragraphs)
        all_nodes: list[ScriptNode] = []
        batch_num = 0
        total_batches = (total + PARA_BATCH - 1) // PARA_BATCH

        for batch_start in range(0, total, PARA_BATCH):
            batch_num += 1
            batch_entries = content_paragraphs[batch_start : batch_start + PARA_BATCH]
            para_indices = [e[0] for e in batch_entries]
            paragraphs = [e[1] for e in batch_entries]

            # Context: preceding content paragraphs (text only, for LLM continuity)
            ctx_entries = content_paragraphs[max(0, batch_start - PARA_CONTEXT) : batch_start]
            context_paras = [e[1] for e in ctx_entries]

            if progress_callback:
                progress_callback(
                    f"[cyan]Tagging paragraphs {batch_start+1}–{min(batch_start+PARA_BATCH, total)} "
                    f"of {total} (batch {batch_num}/{total_batches})...[/cyan]", batch_num - 1, total_batches
                )

            nodes = self._parse_batch(
                paragraphs=paragraphs,
                para_indices=para_indices,
                context_paragraphs=context_paras,
                characters=characters,
                node_offset=len(all_nodes),
                para_to_chapter=para_to_chapter,
            )
            all_nodes.extend(nodes)

        # Re-index to ensure sequential node_index and determine structural boundaries
        for idx, node in enumerate(all_nodes):
            node.node_index = idx
            node.is_paragraph_start = (idx == 0 or all_nodes[idx - 1].paragraph_index != node.paragraph_index)
            node.is_paragraph_end = (idx == len(all_nodes) - 1 or all_nodes[idx + 1].paragraph_index != node.paragraph_index)
            node.is_chapter_start = (idx == 0 or all_nodes[idx - 1].chapter_index != node.chapter_index)

        return all_nodes
