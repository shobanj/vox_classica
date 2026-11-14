import re
from src.llm import completion
from rich.console import Console

console = Console()

BATCH_SIZE = 200
OVERLAP = 50

class TextScrubber:
    def __init__(self, model_name: str):
        self.model_name = model_name

    def remove_page_numbers_and_headers(self, text: str) -> str:
        """Removes standalone page numbers and common header/footer patterns."""
        # Remove lines that are just numbers (e.g., 12, - 12 -)
        text = re.sub(r'(?m)^\s*-?\s*\d+\s*-?\s*$', '', text)
        # Remove lines like "Page 12" or "Page 12 of 30"
        text = re.sub(r'(?m)^\s*Page\s+\d+(?:\s+of\s+\d+)?\s*$', '', text, flags=re.IGNORECASE)
        return text

    def normalize_special_chars(self, text: str) -> str:
        """
        Replace typographic / smart quotes, em-dashes and other non-ASCII
        punctuation with clean ASCII equivalents.
        Works regardless of whether the source was Windows-1252 or UTF-8,
        because by this point the text has already been decoded correctly.
        """
        replacements = {
            '\u201c': '"',   # left double quotation mark "
            '\u201d': '"',   # right double quotation mark "
            '\u2018': "'",   # left single quotation mark '
            '\u2019': "'",   # right single quotation mark '
            '\u2014': '--',  # em dash —
            '\u2013': '-',   # en dash –
            '\u2026': '...', # ellipsis …
            '\u00e2\u0080\u009c': '"',   # UTF-8 bytes of " misread as latin-1
            '\u00e2\u0080\u009d': '"',   # UTF-8 bytes of " misread as latin-1
            '\u00e2\u0080\u0098': "'",   # UTF-8 bytes of ' misread as latin-1
            '\u00e2\u0080\u0099': "'",   # UTF-8 bytes of ' misread as latin-1
        }
        for old, new in replacements.items():
            text = text.replace(old, new)
        return text

    def _detect_start_line_in_chunk(self, chunk_lines: list, story_title: str) -> int:
        """
        Ask the LLM for the 1-indexed line number within the chunk where the
        specific story truly begins (after all preamble, TOC, and boilerplate).
        Returns -1 if the story start is not in this chunk.
        """
        numbered = '\n'.join(f"{i+1}: {line}" for i, line in enumerate(chunk_lines))
        prompt = (
            f"You are a strict data extraction system.\n"
            f"The following is a numbered text excerpt. You are looking for where the story "
            f"titled \"{story_title}\" TRULY begins.\n\n"
            f"{numbered}\n\n"
            "Rules:\n"
            f"- The true start is the heading line for \"{story_title}\" that immediately precedes its narrative prose.\n"
            "- Do NOT pick lines from a Table of Contents, index, or list of chapters.\n"
            "- Do NOT pick publisher metadata lines (e.g. 'Title: ...', 'Author: ...', 'Release date:', '***').\n"
            "- The correct line will be followed shortly after by the actual story prose (not another list of titles).\n"
            "- If the true start of this specific story is present in this excerpt, reply with ONLY the integer line number.\n"
            "- If the story start is NOT in this excerpt, reply with: NOT_FOUND"
        )
        response = completion(
            model=self.model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0
        )
        result = response.choices[0].message.content.strip()
        if "NOT_FOUND" in result:
            return -1
        try:
            return int(result)
        except ValueError:
            match = re.search(r'\d+', result)
            return int(match.group()) if match else -1

    def _detect_end_line_in_chunk(self, chunk_lines: list, story_title: str) -> int:
        """
        Ask the LLM for the 1-indexed line number within the chunk where the
        specific story truly ends (before any next story heading, postamble, or license).
        Returns -1 if the story end is not in this chunk.
        """
        numbered = '\n'.join(f"{i+1}: {line}" for i, line in enumerate(chunk_lines))
        prompt = (
            f"You are a strict data extraction system.\n"
            f"The following is a numbered text excerpt containing the end region of the story "
            f"\"{story_title}\" and possibly the beginning of the next story or publisher postamble.\n\n"
            f"{numbered}\n\n"
            "Rules:\n"
            f"- Find the LAST line that belongs to \"{story_title}\" before the next story heading, "
            "publisher license, or any non-story content begins.\n"
            "- If this excerpt contains the story's final line, reply with ONLY the integer line number of that last story line.\n"
            "- If this excerpt is entirely within the story body (no ending boundary here), reply with: NOT_FOUND\n"
            "- If this excerpt is entirely postamble/license with no story content, reply with: NOT_FOUND"
        )
        response = completion(
            model=self.model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0
        )
        result = response.choices[0].message.content.strip()
        if "NOT_FOUND" in result:
            return -1
        try:
            return int(result)
        except ValueError:
            match = re.search(r'\d+', result)
            return int(match.group()) if match else -1

    def _find_start(self, lines: list, story_title: str, progress_callback=None) -> int:
        """
        Slide forward through the document in overlapping windows until the
        story start line is found. Returns the absolute 0-indexed line number.
        """
        step = BATCH_SIZE - OVERLAP
        for i in range(0, len(lines), step):
            chunk = lines[i : i + BATCH_SIZE]
            if progress_callback:
                progress_callback(f"[cyan]Searching for \"{story_title}\" start (lines {i}–{i + len(chunk)})...[/cyan]")
            try:
                local_line = self._detect_start_line_in_chunk(chunk, story_title)
                if local_line != -1:
                    return i + local_line - 1
            except Exception as e:
                msg = f"[red]Error during start detection: {e}[/red]"
                if progress_callback: progress_callback(msg)
                else: console.print(msg)
        return -1

    def _find_end(self, lines: list, story_title: str, progress_callback=None) -> int:
        """
        Slide backward through the document in overlapping windows until the
        story end line is found. Returns the absolute 0-indexed line number.
        """
        step = BATCH_SIZE - OVERLAP
        total = len(lines)
        for i in range(total, 0, -step):
            start_i = max(0, i - BATCH_SIZE)
            chunk = lines[start_i : i]
            if progress_callback:
                progress_callback(f"[cyan]Searching for \"{story_title}\" end (lines {start_i}–{i})...[/cyan]")
            try:
                local_line = self._detect_end_line_in_chunk(chunk, story_title)
                if local_line != -1:
                    # Convert 1-indexed local line to 0-indexed absolute line
                    return start_i + local_line - 1
            except Exception as e:
                msg = f"[red]Error during end detection: {e}[/red]"
                if progress_callback: progress_callback(msg)
                else: console.print(msg)
        return -1

    def identify_boundaries_with_llm(self, text: str, story_title: str, progress_callback=None) -> str:
        """
        Slide through the document to find the exact start and end line of the
        target story, then slice the text between those boundaries.
        """
        lines = text.split('\n')
        if len(lines) < 20:
            return text

        # --- Find Start ---
        start_line = self._find_start(lines, story_title, progress_callback=progress_callback)
        if start_line != -1:
            lines = lines[start_line:]
            text = '\n'.join(lines)
        else:
            msg = f"[yellow]Warning: Could not find start of \"{story_title}\"; keeping original.[/yellow]"
            if progress_callback: progress_callback(msg)
            else: console.print(msg)

        # --- Find End (search in the already-trimmed text) ---
        lines = text.split('\n')
        end_line = self._find_end(lines, story_title, progress_callback=progress_callback)
        if end_line != -1:
            text = '\n'.join(lines[:end_line + 1])
        else:
            msg = f"[yellow]Warning: Could not find end of \"{story_title}\"; keeping to end of file.[/yellow]"
            if progress_callback: progress_callback(msg)
            else: console.print(msg)

        return text

    def phase_1_clean(self, raw_text: str, story_title: str = "", progress_callback=None) -> str:
        """
        Phase 1: Extract the target story and remove surrounding preambles,
        postambles, page numbers, TOC, and other story content.
        Uses a sliding-window line-number detection strategy for robustness.
        """
        # Step 0: Normalize smart quotes, em-dashes, and other typographic characters
        cleaned_text = self.normalize_special_chars(raw_text)

        # Step 1: Remove page numbers and isolated headers
        cleaned_text = self.remove_page_numbers_and_headers(cleaned_text)

        # Step 2: Sliding window LLM boundary detection
        cleaned_text = self.identify_boundaries_with_llm(
            cleaned_text,
            story_title=story_title,
            progress_callback=progress_callback
        )

        # Step 3: Remove excessive blank lines
        cleaned_text = re.sub(r'\n{3,}', '\n\n', cleaned_text)

        return cleaned_text.strip()
