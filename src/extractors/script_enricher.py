import json
import os
import re
from typing import Callable, Optional
from src.llm import completion
from rich.console import Console
from src.models.schemas import ScriptNode

console = Console()

# Narration is read neutrally by default; set ENRICH_NARRATION=1 to give narration mood tags again
ENRICH_NARRATION = os.getenv("ENRICH_NARRATION", "0") == "1"

# Supported Fish Audio & emotional expressiveness tags
COMMON_EMOTIONS = [
    "angry", "sad", "happy", "nervous", "terrified", "whispering",
    "shouting", "sarcastic", "tender", "solemn", "playful", "neutral"
]

# Moods for narration passages (prefixed as a bracketed tag so the narrator reads with feeling)
NARRATION_MOODS = ["warm", "wistful", "sad", "solemn", "tense", "happy", "tender", "nervous", "neutral"]

COMMON_VOICE_TAGS = [
    "[sigh]", "[laugh]", "[laughter]", "[chuckle]", "[gasp]",
    "[pant]", "[pause]", "[groan]", "[sob]", "[yawn]"
]


def _words(text: str) -> list[str]:
    """Words only: bracketed tags, punctuation and case ignored."""
    return re.findall(r"[a-z0-9']+", re.sub(r"\[[^\]]*\]", " ", text.lower()))


def _words_unchanged(original: str, directed: str) -> bool:
    return _words(original) == _words(directed)


class ScriptEnricher:
    """
    Enriches parsed ScriptNodes by detecting emotional tone and vocal expressions
    (e.g., [sigh], [laugh], [angry], [whispering]) from dialogue and surrounding narration.
    """

    def __init__(self, model_name: str):
        self.model_name = model_name

    def enrich_script(
        self,
        nodes: list[ScriptNode],
        batch_size: int = 15,
        progress_callback: Optional[Callable[[str, int, int], None]] = None,
    ) -> list[ScriptNode]:
        """
        Iterates through script nodes and identifies emotion and acoustic tags for dialogue nodes.
        Preserves original verbatim text while populating `tts_text`, `emotion`, and `voice_tags`.
        """
        # Find all dialogue nodes and their surrounding context
        dialogue_indices = [i for i, n in enumerate(nodes) if n.node_type == "dialogue"]
        total_dialogues = len(dialogue_indices)

        if total_dialogues == 0:
            return self._enrich_narration(nodes, progress_callback) if ENRICH_NARRATION else nodes

        # Process in batches
        for start_idx in range(0, total_dialogues, batch_size):
            batch_slice = dialogue_indices[start_idx : start_idx + batch_size]
            current_count = min(start_idx + batch_size, total_dialogues)

            if progress_callback:
                progress_callback(
                    f"Enriching dialogue prosody ({current_count}/{total_dialogues})...",
                    current_count,
                    total_dialogues,
                )

            # Build batch context
            batch_items = []
            for d_idx in batch_slice:
                d_node = nodes[d_idx]

                # Previous context (narrative or preceding speaker)
                prev_ctx = ""
                if d_idx > 0:
                    prev_node = nodes[d_idx - 1]
                    prev_ctx = f"[{prev_node.speaker_name}]: {prev_node.text}"

                # Next context (narrative speech tags or reaction)
                next_ctx = ""
                if d_idx + 1 < len(nodes):
                    next_node = nodes[d_idx + 1]
                    next_ctx = f"[{next_node.speaker_name}]: {next_node.text}"

                batch_items.append({
                    "node_index": d_node.node_index,
                    "speaker": d_node.speaker_name,
                    "dialogue": d_node.text,
                    "preceding_context": prev_ctx,
                    "following_context": next_ctx,
                })

            enriched_data = self._call_enricher_llm(batch_items)

            # Map enriched data back to nodes
            enrichment_map = {item["node_index"]: item for item in enriched_data if "node_index" in item}
            for d_idx in batch_slice:
                node = nodes[d_idx]
                if node.node_index in enrichment_map:
                    data = enrichment_map[node.node_index]
                    node.emotion = data.get("emotion") or "neutral"
                    node.voice_tags = data.get("voice_tags", [])
                    tts_text = data.get("tts_text")
                    if tts_text and tts_text.strip() and _words_unchanged(node.text, tts_text):
                        node.tts_text = tts_text.strip()
                    else:
                        # the model altered the words (or returned nothing): keep the words, drop its markup
                        node.tts_text = node.text
                else:
                    # Fallback to verbatim
                    node.emotion = "neutral"
                    node.tts_text = node.text

        return self._enrich_narration(nodes, progress_callback) if ENRICH_NARRATION else nodes

    def _enrich_narration(
        self,
        nodes: list[ScriptNode],
        progress_callback: Optional[Callable[[str, int, int], None]] = None,
        batch_size: int = 20,
    ) -> list[ScriptNode]:
        """Give narration lines a short direction tag (e.g. '[quietly wistful] ...') chosen from the story context."""
        def _is_title(t: str) -> bool:   # e.g. "The Retreat, By Deepa Shoban": a short line with no sentence ending
            return len(t.split()) < 10 and not re.search(r"[.!?\"']$", t.strip()) and bool(re.search(r"\bby\b", t, re.I))

        idxs = [i for i, n in enumerate(nodes)
                if n.node_type == "narration" and len(n.text.split()) >= 4 and not _is_title(n.text)]
        for start in range(0, len(idxs), batch_size):
            batch = idxs[start : start + batch_size]
            done = min(start + batch_size, len(idxs))
            if progress_callback:
                progress_callback(f"Enriching narration mood ({done}/{len(idxs)})...", done, len(idxs))
            blocks = []
            for i in batch:
                prev = nodes[i - 1].text[:160] if i > 0 else "None"
                nxt = nodes[i + 1].text[:160] if i + 1 < len(nodes) else "None"
                blocks.append(
                    f"NODE_INDEX: {nodes[i].node_index}\n"
                    f"PRECEDING: {prev}\n"
                    f"NARRATION: {nodes[i].text}\n"
                    f"FOLLOWING: {nxt}"
                )
            prompt = (
                "You direct the narrator of an audio drama. A text-to-speech model performs each passage and "
                "accepts a short free-form direction in brackets before it. For each NARRATION passage give the "
                "direction the narrator should read it with: 1 to 4 words, with an INTENSITY where the moment "
                'warrants it, e.g. "quietly wistful", "heavy with grief", "warm and tender", "tense, hushed", '
                '"gently amused", "ominous", "trembling with anger", "bright and joyful", "slow and solemn". '
                "Be expressive and dramatic: let the narrator feel the story, and match what is happening in this "
                'passage and its neighbours. Use "neutral" only for plain scene-setting with no feeling.\n'
                'Reply with a JSON array only, one element per passage: {"node_index": <int>, "mood": "<direction>"}.\n\n'
                + "\n\n---\n\n".join(blocks)
            )
            try:
                resp = completion(model=self.model_name, messages=[{"role": "user", "content": prompt}], temperature=0.0)
                raw = resp.choices[0].message.content.strip()
                raw = re.sub(r"^```[a-z]*\s*", "", raw)
                raw = re.sub(r"\s*```$", "", raw)
                moods = {int(m["node_index"]): str(m.get("mood", "neutral")).lower().strip() for m in json.loads(raw)}
            except Exception as e:
                print(f"  [enricher] narration batch skipped, no mood tags: {type(e).__name__}: {str(e)[:150]}")
                continue
            by_index = {nodes[i].node_index: nodes[i] for i in batch}
            for ni, mood in moods.items():
                node = by_index.get(ni)
                if node is None or mood == "neutral" or not re.fullmatch(r"[a-z ,'-]{3,40}", mood):
                    continue
                node.emotion = mood
                node.tts_text = f"[{mood}] {node.tts_text or node.text}"
        return nodes

    def _call_enricher_llm(self, items: list[dict]) -> list[dict]:
        """Calls the LLM to analyze dialogue cues and inject appropriate tags."""
        prompt_items = []
        for it in items:
            prompt_items.append(
                f"NODE_INDEX: {it['node_index']}\n"
                f"SPEAKER: {it['speaker']}\n"
                f"PRECEDING: {it['preceding_context'] or 'None'}\n"
                f"SPOKEN_DIALOGUE: {it['dialogue']}\n"
                f"FOLLOWING: {it['following_context'] or 'None'}"
            )
        formatted_input = "\n\n---\n\n".join(prompt_items)

        prompt = (
            "You are an expert audio drama director. A text-to-speech model will perform each line, and it takes "
            "inline bracketed direction tags in free-form natural language. Your job is to make the performance "
            "DRAMATIC and emotionally committed, the way a stage actor would play it, not a flat reading.\n"
            "Read each dialogue with its surrounding narrative cues (e.g. 'she whispered tearfully', 'groaned Jim').\n\n"
            "HOW TO DIRECT (this is what makes the delivery strong):\n"
            "- Name the emotion with an INTENSITY: [slightly sad], [sad], [heartbroken], [very sad]; "
            "[annoyed], [angry], [furious], [extremely angry]; [excited], [overjoyed]; [anxious], [terrified]. "
            "Choose the strongest intensity the scene honestly supports; do not default to mild.\n"
            "- Pair a physical sound with the emotion so it is grounded: '[sigh][sad]', '[sobbing][heartbroken]', "
            "'[gasp][shocked]', '[exhale][relieved]', '[chuckling][amused]', '[scoffing][sarcastic]'.\n"
            "- Delivery tags are allowed too: [whispering voice], [trembling voice], [soft voice], [low voice], "
            "[loud voice], [shouting], [speaking slowly], [in a hurry tone], [hesitant].\n"
            "- Put [pause] or [long pause] BEFORE an emotional shift or a big line, and [emphasis] right before a key word.\n"
            "- In the spoken text you may use ellipses for trailing off or hesitation, em dashes for breaking off, "
            "and CAPITALISE one or two key words for stress. Never add, remove, or change any WORD.\n"
            "- Use ONE main emotion per sentence (at most 3 tags in a row). When a line shifts emotion, put the new "
            "tag where the shift happens.\n"
            "- Truly plain, neutral lines stay untagged. Everything with feeling gets directed.\n\n"
            "RULES:\n"
            "1. DO NOT change, delete, reorder, or rewrite any word of SPOKEN_DIALOGUE. Only add bracketed tags, "
            "ellipses, dashes, or capitalisation.\n"
            "2. 'tts_text' is the dialogue with your tags inserted. Return a JSON array only, no explanation, no markdown fences.\n"
            "Each element must have:\n"
            '  "node_index" : integer matching NODE_INDEX\n'
            '  "emotion"    : short string naming the main emotion (e.g. "furious", "heartbroken", "neutral")\n'
            '  "voice_tags" : list of the bracketed tags you used (e.g. ["[sobbing]", "[heartbroken]"])\n'
            '  "tts_text"   : the directed dialogue\n\n'
            f"INPUT DIALOGUES:\n\n{formatted_input}\n\n"
            "Output JSON array only:"
        )

        try:
            response = completion(
                model=self.model_name,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
            )
            raw = response.choices[0].message.content.strip()
            raw = re.sub(r"^```[a-z]*\n?", "", raw)
            raw = re.sub(r"\n?```$", "", raw)
            return json.loads(raw)
        except Exception as e:
            # Fallback gracefully without breaking the pipeline, but say why this batch got no emotion tags
            print(f"  [enricher] batch skipped, no emotion tags: {type(e).__name__}: {str(e)[:150]}")
            return []
