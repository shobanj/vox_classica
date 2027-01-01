import json
import os
import re
from typing import Callable, Optional
from src.llm import completion
from rich.console import Console
from src.models.schemas import ScriptNode

console = Console()

# Narration direction: "selective" (default) tags only the passages that carry feeling, about a quarter of them, so
# scene-setting stays plain and the tagged lines stand out; "all" tags nearly every passage; "off" reads neutrally.
# (ENRICH_NARRATION=1 is accepted as "all", 0 as "off".)
_mode = os.getenv("ENRICH_NARRATION", "selective").strip().lower()
NARRATION_MODE = {"0": "off", "off": "off", "1": "all", "all": "all", "expressive": "expressive"}.get(_mode, "selective")
ENRICH_NARRATION = NARRATION_MODE != "off"
MAX_TAGGED_FRACTION = float(os.getenv("NARRATION_TAG_FRACTION", "0.3"))

#   "expressive": every passage is directed, with a mood at each sentence where the feeling changes (a restrained
#   palette: the narrator describes feeling, never shouts or sobs). The model only returns moods per sentence and the
#   code inserts the tags, so the words cannot change.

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


MAX_STACK = 2          # most mood cues in a row; more only blur each other

# Sounds that read as natural after the first clause or at the end of a sentence, not as its first word.
_MOVABLE = {"laugh", "laughing", "laughter", "chuckle", "chuckling", "scoff", "scoffing", "giggle", "giggling",
            "snort", "snorting", "smirk", "smirking", "snicker", "snickering"}


def polish(text: str) -> str:
    """Final pass on directed text: cap runs of mood cues at MAX_STACK, and move a leading laugh/scoff to where a
    person would make it (after the first clause, else at the end of the sentence). The words never change."""
    if not text or "[" not in text:
        return text
    cue = re.compile(r"\[[^\]]*\]")
    name = lambda c: c.strip("[] ").lower()
    keep_as_is = _MOVABLE | {"pause", "long pause", "emphasis"}

    def cap(m):
        cues = cue.findall(m.group(0))
        moods = [c for c in cues if name(c) not in keep_as_is][:MAX_STACK]
        others = [c for c in cues if name(c) in keep_as_is]
        return "".join(moods + others) + " "
    text = re.compile(r"(?:\[[^\]]*\]\s*){3,}").sub(cap, text)

    out = []
    for s in ScriptEnricher._sentences(text):
        lead = re.match(r"^(?:\[[^\]]*\]\s*)*", s).group(0)
        body = s[len(lead):]
        sound = next((c for c in cue.findall(lead) if name(c) in _MOVABLE), None)
        if sound and len(body.split()) >= 6:
            lead = lead.replace(sound, "", 1)
            cut = re.search(r"[,;:\u2014\u2013]\s|\.\.\.\s", body)
            if cut and cut.end() < len(body) - 1:
                body = body[:cut.end()].rstrip() + " " + sound + " " + body[cut.end():]
            else:
                body = body.rstrip() + " " + sound
            s = lead.strip() + " " + body
        out.append(s.strip())
    return " ".join(out)


# Sounds a person can make after their last word; any other cue there has no words left to act on.
_AFTERWARDS = _MOVABLE | {"sigh", "sniff", "sob", "sobbing", "crying", "gasp", "exhale", "shaky breath",
                          "breathing hard", "pause", "long pause"}


def tidy_tail(text: str) -> str:
    """Move directions left after the last word to the start of the last sentence, or drop them if it has its own."""
    end = re.search(r"(?:\s*\[[^\]]*\])+\s*$", text or "")
    if not end:
        return text
    cues = re.findall(r"\[[^\]]*\]", end.group(0))
    stranded = [c for c in cues if c.strip("[] ").lower() not in _AFTERWARDS]
    if not stranded:
        return text
    sentences = ScriptEnricher._sentences(text[:end.start()])
    if sentences and not sentences[-1].startswith("["):
        sentences[-1] = "".join(stranded[:MAX_STACK]) + " " + sentences[-1]
    return " ".join(sentences + [c for c in cues if c not in stranded])


def _brackets(tags) -> str:
    """Directions as adjacent bracket cues, the layering form Fish documents: [tense][hushed], not [tense, hushed]."""
    return "".join(f"[{t.strip()}]" for t in tags if t.strip())


def _words(text: str) -> list[str]:
    """Words only: bracketed tags, punctuation and case ignored."""
    return re.findall(r"[a-z0-9']+", re.sub(r"\[[^\]]*\]", " ", text.lower()))


def _words_unchanged(original: str, directed: str) -> bool:
    return _words(original) == _words(directed)


def lacks_directions(tts_text: str) -> bool:
    """True when the text carries no mood cue (only plain sound cues like [pause] or [sigh], or none at all)."""
    return not [b for b in re.findall(r"\[[^\]]*\]", tts_text or "") if b not in COMMON_VOICE_TAGS]


def apply_voice_tags(text: str, voice_tags) -> str:
    """Put the model's per-sentence directions into the original text, so the words can never change.
    One direction per sentence when the counts match; otherwise they are spread evenly over the sentences."""
    tags = [str(v).strip() for v in (voice_tags or []) if str(v).strip()]
    tags = [v if v.startswith("[") else _brackets(v.split(",")) for v in tags]
    sents = ScriptEnricher._sentences(text)
    if not tags or not sents:
        return text
    out, last = [], -1
    for i, s in enumerate(sents):
        j = min(len(tags) - 1, i * len(tags) // len(sents))
        out.append((tags[j] + " " + s) if j != last else s)
        last = j
    return " ".join(out)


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
        performed: Optional[set[int]] = None,
        only_performed: bool = False,
    ) -> list[ScriptNode]:
        """
        Iterates through script nodes and identifies emotion and acoustic tags for dialogue nodes.
        Preserves original verbatim text while populating `tts_text`, `emotion`, and `voice_tags`.

        `performed` holds node_index values of narration that a character writes or speaks themselves (a letter, a
        diary entry): it is directed like dialogue, with a mood per sentence, instead of the restrained narrator
        treatment. only_performed leaves the dialogue nodes alone and directs just those (and the other narration).
        """
        performed = performed or set()
        # Find all dialogue nodes (and performed narration) and their surrounding context
        dialogue_indices = [i for i, n in enumerate(nodes) if n.node_type == "dialogue" and not only_performed]
        total_dialogues = len(dialogue_indices)

        if total_dialogues == 0:
            return self._finish(nodes, progress_callback, performed)

        # Process in batches
        for start_idx in range(0, total_dialogues, batch_size):
            batch_slice = dialogue_indices[start_idx : start_idx + batch_size]
            current_count = min(start_idx + batch_size, total_dialogues)

            if progress_callback:
                progress_callback(
                    f"Enriching dialogue prosody ({current_count}/{total_dialogues})...",
                    start_idx,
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
                        if node.voice_tags and lacks_directions(node.tts_text):     # listed but never inserted
                            node.tts_text = apply_voice_tags(node.tts_text, node.voice_tags)
                    else:
                        # the model altered the words (or returned nothing): keep its directions, not its rewrite
                        node.tts_text = apply_voice_tags(node.text, node.voice_tags)
                    node.tts_text = tidy_tail(node.tts_text)
                else:
                    # Fallback to verbatim
                    node.emotion = "neutral"
                    node.tts_text = node.text

        return self._finish(nodes, progress_callback, performed)

    def _finish(self, nodes: list[ScriptNode], progress_callback, performed: set[int]) -> list[ScriptNode]:
        """Direct what a character writes (their letters and diary), then the narrator's own narration."""
        mine = [i for i, n in enumerate(nodes)
                if n.node_index in performed and n.node_type == "narration" and len(n.text.split()) >= 4]
        if mine:
            self._direct_by_sentence(nodes, mine, "character", progress_callback)
        return self._enrich_narration(nodes, progress_callback, skip=performed) if ENRICH_NARRATION else nodes

    @staticmethod
    def _sentences(text: str) -> list[str]:
        """Split into sentences without losing a word; "Mr." and friends do not end one."""
        parts = re.split(r"(?<=[.!?…])\s+|(?<=[.!?…][\"”’)])\s+", text.strip())
        out: list[str] = []
        for p in parts:
            if out and re.search(r"\b(Mr|Mrs|Ms|Dr|St|Prof|Capt|No)\.$", out[-1]):
                out[-1] += " " + p
            else:
                out.append(p)
        return [s for s in out if s]

    @staticmethod
    def _clauses(sentence: str) -> list[str]:
        """Split a sentence where a speaker would shift feeling: after a comma, semicolon, colon, dash or ellipsis.
        Fragments under three words stay with their neighbour. No word is lost."""
        parts = re.split(r"(?<=[,;:—–])\s+|(?<=\.\.\.)\s+", sentence.strip())
        out: list[str] = []
        for p in parts:
            if out and (len(p.split()) < 3 or len(out[-1].split()) < 3):
                out[-1] += " " + p
            else:
                out.append(p)
        return [c for c in out if c]

    def _direct_by_sentence(self, nodes: list[ScriptNode], idxs: list[int], palette: str,
                            progress_callback=None, batch_size: int = 12) -> None:
        """Give passages a mood per sentence. The model sees numbered sentences and returns only moods for the
        sentences where the feeling changes; the code inserts the tags, so no word of the text can change.

        palette "narrator": restrained, never shouting or sobbing. "character": a person's own letters or diary,
        a full emotional range with intensity and small sounds."""
        if palette == "narrator":
            rules = (
                "You direct the NARRATOR of an audio drama: a storyteller who feels the scene but never acts it out. "
                "Give sentence 1 of a passage a mood unless the passage is plain scene-setting; add a mood to a later "
                "sentence only where the feeling changes (the tag holds until the next one). Most sentences carry "
                "no tag. Each mood is 1 to 3 natural words, restrained, e.g. hushed, wry, tense, tender, warm, grave, "
                "wistful, dread, quietly amused, heavy, relieved, resigned. Never shouting, sobbing or screaming. "
                "Use the nearby dialogue emotions to follow what is happening.\n")
        else:
            rules = (
                "These passages are a character's OWN letter or diary, so they are performed as that person, "
                "emotionally committed like a stage actor, not read. Give sentence 1 a mood and add one wherever the "
                "feeling shifts (a tag holds until the next one). Each mood is up to 3 comma-separated words and may "
                "use intensity and small sounds, e.g. \"slightly weary, chuckling\", \"longing, dreamy, soft\", "
                "\"anxious, hushed\", \"overjoyed\", \"sigh, sad\". Plain headings, dates and sign-offs stay untagged. "
                "Use the nearby dialogue emotions to follow what is happening.\n")

        def near(i: int) -> str:
            lo, hi = max(0, i - 3), min(len(nodes), i + 3)
            moods = [f"{nodes[j].speaker_name}: {nodes[j].emotion}" for j in range(lo, hi)
                     if nodes[j].node_type == "dialogue" and nodes[j].emotion and nodes[j].emotion != "neutral"]
            return ", ".join(moods[:4]) or "none"

        for start in range(0, len(idxs), batch_size):
            batch = idxs[start:start + batch_size]
            if progress_callback:
                what = "narration" if palette == "narrator" else "letters and diary"
                progress_callback(f"Directing {what} by sentence ({min(start + batch_size, len(idxs))}/{len(idxs)})...",
                                  start, len(idxs))
            sents = {nodes[i].node_index: self._sentences(nodes[i].text) for i in batch}
            blocks = []
            for i in batch:
                lines = []
                for k, s in enumerate(sents[nodes[i].node_index], 1):
                    cl = self._clauses(s)
                    lines.append(f"  {k}. " + (s if len(cl) < 2 else
                                                 " ".join(f"({chr(96 + c)}) {x}" for c, x in enumerate(cl, 1))))
                numbered = "\n".join(lines)
                blocks.append(f"PASSAGE {nodes[i].node_index} (nearby dialogue emotions: {near(i)})\n{numbered}")
            prompt = (rules + "Place each mood where the feeling actually begins. A sentence split into lettered clauses "
                      "(a), (b)... may change feeling at a clause: key \"3\" tags the start of sentence 3, key \"3b\" "
                      "tags clause (b) of sentence 3 (\"I had hoped to see you, (b) but you are gone\": the regret "
                      "belongs at (b)). Do not tag the start of a sentence when the feeling only arrives later in it. "
                      'Reply with a JSON array only: [{"passage": <number>, "moods": {"1": "hushed", "4b": '
                      '"tense"}}]. Leave a passage out entirely if it stays plain.\n\n'
                      + "\n\n".join(blocks))
            try:
                resp = completion(model=self.model_name, messages=[{"role": "user", "content": prompt}], temperature=0.0)
                raw = resp.choices[0].message.content.strip()
                raw = re.sub(r"^```[a-z]*\s*", "", raw)
                raw = re.sub(r"\s*```$", "", raw)
                answers = {int(a["passage"]): a.get("moods", {}) for a in json.loads(raw) if isinstance(a, dict)}
            except Exception as e:
                print(f"  [enricher] {palette} direction skipped for a batch: {type(e).__name__}: {str(e)[:150]}")
                continue
            for i in batch:
                node, parts = nodes[i], sents[nodes[i].node_index]
                moods = answers.get(node.node_index) or {}
                first = None
                out = []
                def cue(key: str) -> str:
                    nonlocal first
                    mood = str(moods.get(key, "")).lower().strip()
                    if palette == "narrator" and re.search(r"shout|scream|sob|wail|yell|manic|hysteric|vehement|frantic", mood):
                        return ""                       # the narrator describes feeling; it does not act it out loudly
                    if mood and mood != "neutral" and re.fullmatch(r"[a-z][a-z ,'-]{2,40}", mood):
                        tags = [t.strip() for t in mood.split(",") if t.strip()][:MAX_STACK]
                        first = first or tags[0]
                        return _brackets(tags) + " "
                    return ""

                for k, s in enumerate(parts, 1):
                    cl = self._clauses(s)
                    pieces = [cue(str(k)) + cl[0]] + [cue(f"{k}{chr(96 + c)}") + x for c, x in enumerate(cl[1:], 2)]
                    out.append(" ".join(pieces))
                if first:
                    node.tts_text, node.emotion = " ".join(out), first

    def _enrich_narration(
        self,
        nodes: list[ScriptNode],
        progress_callback: Optional[Callable[[str, int, int], None]] = None,
        batch_size: int = 16,
        skip: Optional[set[int]] = None,
    ) -> list[ScriptNode]:
        """Direct the narrator: give a short mood tag to the narration passages that carry feeling.

        Each passage is shown with its neighbours, including the emotion of nearby dialogue, so the narrator follows
        what is happening. In "selective" mode the model must pick only passages that deserve a direction and rate their
        strength; the strongest are kept, up to MAX_TAGGED_FRACTION of the batch."""
        def _is_title(t: str) -> bool:   # e.g. "The Retreat, By Jane Doe": a short line with no sentence ending
            return len(t.split()) < 10 and not re.search(r"[.!?\"']$", t.strip()) and bool(re.search(r"\bby\b", t, re.I))

        selective = NARRATION_MODE == "selective"
        skip = skip or set()                                # narration a character performs is directed as dialogue
        for n in nodes:                                     # idempotent: drop tags from an earlier pass
            if n.node_type == "narration" and n.node_index not in skip and n.tts_text and n.tts_text != n.text:
                n.tts_text, n.emotion = n.text, "neutral"
        idxs = [i for i, n in enumerate(nodes)
                if n.node_type == "narration" and n.node_index not in skip
                and len(n.text.split()) >= 4 and not _is_title(n.text)]
        if NARRATION_MODE == "expressive":
            self._direct_by_sentence(nodes, idxs, "narrator", progress_callback)
            return nodes

        def near(i: int) -> str:
            lo, hi = max(0, i - 3), min(len(nodes), i + 3)
            moods = [f"{nodes[j].speaker_name}: {nodes[j].emotion}" for j in range(lo, hi)
                     if nodes[j].node_type == "dialogue" and nodes[j].emotion and nodes[j].emotion != "neutral"]
            return ", ".join(moods[:4]) or "none"

        for start in range(0, len(idxs), batch_size):
            batch = idxs[start : start + batch_size]
            done = min(start + batch_size, len(idxs))
            if progress_callback:
                progress_callback(f"Directing narration ({done}/{len(idxs)})...", start, len(idxs))
            blocks = []
            for i in batch:
                before = " / ".join(nodes[j].text[:140] for j in range(max(0, i - 2), i)) or "None"
                after = " / ".join(nodes[j].text[:140] for j in range(i + 1, min(len(nodes), i + 3))) or "None"
                blocks.append(
                    f"NODE_INDEX: {nodes[i].node_index}\n"
                    f"BEFORE: {before}\n"
                    f"NEARBY DIALOGUE EMOTIONS: {near(i)}\n"
                    f"NARRATION: {nodes[i].text}\n"
                    f"AFTER: {after}"
                )
            if selective:
                rules = (
                    "Most narration is scene-setting or plain action and must stay UNTAGGED: leave it out of your reply. "
                    "Only include a passage when the narrator should audibly feel something: a confrontation, a quiet "
                    "or tender moment, dread, shame, a joke, a turning point, a parting. At most about one passage in "
                    "four. For each one you include give a direction of 1 to 3 words, and a strength from 1 (a light "
                    "colouring) to 3 (a strong moment). Keep directions natural and restrained, e.g. \"softly\", "
                    "\"wry\", \"tense, hushed\", \"tender\", \"dryly amused\", \"heavy\", \"quietly stern\". "
                    "Never use shouting, sobbing or screaming for narration.\n"
                )
            else:
                rules = ("Give every passage a direction of 1 to 4 words with an intensity where warranted; use "
                         "\"neutral\" only for plain scene-setting with no feeling.\n")
            prompt = (
                "You direct the narrator of an audio drama. A text-to-speech model performs each passage and accepts "
                "a short free-form direction in brackets before it. The narrator is a storyteller who follows the "
                "mood of the scene, not a documentary voice.\n" + rules +
                'Reply with a JSON array only: {"node_index": <int>, "mood": "<direction>", "strength": <1-3>}.\n\n'
                + "\n\n---\n\n".join(blocks)
            )
            try:
                resp = completion(model=self.model_name, messages=[{"role": "user", "content": prompt}], temperature=0.0)
                raw = resp.choices[0].message.content.strip()
                raw = re.sub(r"^```[a-z]*\s*", "", raw)
                raw = re.sub(r"\s*```$", "", raw)
                picks = []
                for m in json.loads(raw):
                    mood = str(m.get("mood", "neutral")).lower().strip()
                    if mood != "neutral" and re.fullmatch(r"[a-z ,'-]{3,40}", mood):
                        picks.append((int(m.get("strength", 2) or 2), int(m["node_index"]), mood))
            except Exception as e:
                print(f"  [enricher] narration batch skipped, no mood tags: {type(e).__name__}: {str(e)[:150]}")
                continue
            if selective:
                picks.sort(key=lambda x: -x[0])
                picks = picks[: max(1, int(len(batch) * MAX_TAGGED_FRACTION))]
            by_index = {nodes[i].node_index: nodes[i] for i in batch}
            for _, ni, mood in picks:
                node = by_index.get(ni)
                if node is not None:
                    node.emotion = mood
                    node.tts_text = f"{_brackets(mood.split(','))} {node.text}"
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
            "'[gasp][shocked]', '[exhale][relieved]'. Put LAUGHS and SCOFFS where a person would make them: after "
            "the first clause or at the end of the sentence, e.g. 'Well, [chuckling] I never expected that' or "
            "'You cannot be serious. [scoffing]', not as the first thing in the sentence.\n"
            "- Delivery tags are allowed too: [whispering voice], [trembling voice], [soft voice], [low voice], "
            "[loud voice], [shouting], [speaking slowly], [in a hurry tone], [hesitant].\n"
            "- Put [pause] or [long pause] BEFORE an emotional shift or a big line, and [emphasis] right before a key word.\n"
            "- In the spoken text you may use ellipses for trailing off or hesitation, em dashes for breaking off, "
            "and CAPITALISE one or two key words for stress. Never add, remove, or change any WORD.\n"
            "- PLACE each tag immediately before the word or clause where that feeling begins, as an actor would shift "
            "there, not automatically at the start of the sentence: 'I waited all night, [bitter] and you never "
            "came.' / 'Oh, [relieved] thank God you are safe.' Tag the start of a sentence only when the feeling "
            "starts there.\n"
            "- Use ONE main emotion per sentence (at most 2 tags in a row). When a line shifts emotion, put the new "
            "tag where the shift happens.\n"
            "- Truly plain, neutral lines stay untagged. Everything with feeling gets directed.\n\n"
            "EMOTIONAL PEAKS (a parting, a quarrel, grief, shock, a confession, a reunion):\n"
            "- The dialogues below are in story order, so judge each line by the whole scene around it, not by its own "
            "words. A short, simple line said at such a moment is not a calm one.\n"
            "- Direct what the VOICE DOES, not just the mood's name: [voice breaking], [crying], [sobbing], "
            "[choked up], [sniff], [shaky breath], [trembling voice], [whispering voice], [shouting].\n"
            "- Let it build across a speech, changing the direction at the sentence where it turns, e.g. 'I trusted "
            "you with everything. [sniff] [voice breaking] Every secret. [crying] And you used it against me. "
            "[sobbing] How could you do that to me.'\n"
            "- Never use a mild label such as [thoughtful], [factual] or [fond] at a peak.\n"
            "- Keep these for the moments that earn them, so that they stand out from ordinary conversation.\n\n"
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
