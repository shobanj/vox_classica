"""
Pronunciation table: how the speech engine should be told to say non-English words and names.

data/pronunciations/<story>.json maps each term to a respelling in plain letters. The LLM proposes entries (with an IPA
reference from Wiktionary where one exists); a person corrects them and marks them approved. At synthesis time only
APPROVED respellings are substituted, in the text sent to the speech engine; the script itself is never changed.

    "Paati": {"respelling": "Paa-tee", "ipa": "/pɑːʈʈi/", "source": "wiktionary", "sample": "...", "speaker": "CHARACTER_4",
              "status": "proposed", "auditioned": ""}
"""
import json
import os
import re
from typing import Callable, Optional

import requests

from src.paths import DATA
from src.llm import completion

DIR = f"{DATA}/pronunciations"
CHUNK_CHARS = 5000
WIKTIONARY_MAX = 80


def path_for(story: str) -> str:
    return os.path.join(DIR, f"{story}.json")


def load(story: str) -> dict:
    p = path_for(story)
    if not os.path.exists(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save(story: str, table: dict) -> None:
    os.makedirs(DIR, exist_ok=True)
    with open(path_for(story), "w", encoding="utf-8") as f:
        json.dump(table, f, indent=2, ensure_ascii=False)


def active(table: dict) -> dict[str, str]:
    """term -> respelling, for approved entries that have a respelling."""
    return {t: e["respelling"].strip() for t, e in table.items()
            if e.get("status") == "approved" and (e.get("respelling") or "").strip()}


_TAG = re.compile(r"(\[[^\]]*\])")


def apply(text: str, mapping: dict[str, str]) -> str:
    """Replace whole-word terms (longest first), leaving [emotion tags] alone."""
    if not mapping:
        return text
    terms = sorted(mapping, key=len, reverse=True)
    pattern = re.compile(r"(?<![\w-])(" + "|".join(re.escape(t) for t in terms) + r")(?![\w-])")
    parts = _TAG.split(text)
    return "".join(p if _TAG.fullmatch(p) else pattern.sub(lambda m: mapping[m.group(1)], p) for p in parts)


def region_hint(story: str) -> str:
    """'Tamil, Tamil Nadu' from the region the voice designer inferred, if it has run."""
    try:
        with open(f"{DATA}/voices/designed/{story}/region.json", encoding="utf-8") as f:
            r = json.load(f)
        return ", ".join(x for x in (r.get("language"), r.get("place")) if x)
    except Exception:
        return ""


def status_line(table: dict) -> str:
    approved = sum(1 for e in table.values() if e.get("status") == "approved")
    stale = [t for t, e in table.items() if e.get("status") == "approved" and e.get("respelling") != e.get("auditioned")]
    s = f"{approved}/{len(table)} approved"
    waiting = sum(1 for e in table.values() if e.get("status") not in ("approved", "rejected"))
    if waiting:
        s += f", {waiting} waiting for review"
    if stale:
        s += f"; changed since last audition: {', '.join(stale[:6])}"
    return s


# ---- finding terms --------------------------------------------------------------------------------------------
def _json(raw: str):
    raw = re.sub(r"^```[a-z]*\s*", "", raw.strip())
    raw = re.sub(r"\s*```$", "", raw)
    return json.loads(raw)


def _ask(model: str, prompt: str):
    for attempt in range(2):                 # completion() already retries and falls back; this covers bad JSON
        try:
            r = completion(model=model, messages=[{"role": "user", "content": prompt}], temperature=0.0, fast=True)
            return _json(r.choices[0].message.content)
        except Exception as e:
            print(f"  [pronunciation] attempt {attempt + 1} failed: {type(e).__name__}: {str(e)[:90]}")
    return None


def _chunks(nodes) -> list[str]:
    out, cur = [], ""
    for n in nodes:
        if cur and len(cur) + len(n.text) > CHUNK_CHARS:
            out.append(cur)
            cur = ""
        cur += n.text + "\n"
    if cur:
        out.append(cur)
    return out


def find_terms(nodes, characters, model: str, region: str = "", log: Optional[Callable[[str], None]] = None,
               tick: Optional[Callable[..., None]] = None) -> list[str]:
    """Words and names an English speech engine might mispronounce, found by the LLM chunk by chunk."""
    found: dict[str, None] = {}
    for c in characters:                              # character names and capitalised aliases are always candidates
        if c.tag != "NARRATOR":
            for t in [c.canonical_name] + [a for a in c.aliases if a[:1].isupper()]:
                for w in re.findall(r"[A-Za-z][A-Za-z'’-]+", t):
                    if w not in ("Mr", "Mrs", "Ms", "Dr", "The", "Delivery", "man"):
                        found.setdefault(w)
    chunks = _chunks(nodes)
    if tick:
        tick(f"scanning for terms (0/{len(chunks)})", total=len(chunks))
    for i, chunk in enumerate(chunks, 1):
        if log:
            log(f"pronunciation scan {i}/{len(chunks)}...")
        data = _ask(model, (
            "List the words in this story excerpt that an English text-to-speech engine would likely mispronounce: "
            f"non-English words{f' (the story is set in {region})' if region else ''}, kinship terms, foods, "
            "places, and personal names. Skip ordinary English words and well-known place names. "
            "Return ONLY a JSON array of strings, each a single word exactly as spelt in the text.\n\n" + chunk))
        if isinstance(data, list):
            for w in data:
                if isinstance(w, str) and re.fullmatch(r"[A-Za-z][A-Za-z'’-]+", w.strip()):
                    found.setdefault(w.strip())
        if tick:
            tick(f"scanning for terms ({i}/{len(chunks)}), {len(found)} found", advance=1)
    # keep only terms that really occur in the script
    text = "\n".join(n.text for n in nodes)
    return [t for t in found if re.search(rf"(?<![\w-]){re.escape(t)}(?![\w-])", text)]


class WiktionaryBusy(Exception):
    """Wiktionary is rate-limiting us (HTTP 429): more lookups now only make it worse."""


def wiktionary_ipa(term: str) -> str:
    """Best-effort IPA from the English Wiktionary entry for the term, or ''."""
    for title in dict.fromkeys([term.lower(), term]):
        try:
            r = requests.get("https://en.wiktionary.org/w/api.php", timeout=8, params={
                "action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                "titles": title, "format": "json", "formatversion": 2}, headers={"User-Agent": "vox-classica/1.0"})
            if r.status_code == 429:
                raise WiktionaryBusy()
            pages = r.json().get("query", {}).get("pages", [])
            if not pages or pages[0].get("missing"):
                continue
            wt = pages[0]["revisions"][0]["slots"]["main"]["content"]
            m = re.search(r"\{\{IPA\|(?!en\b)([a-z-]+)\|(/[^|}]+/|\[[^|}]+\])", wt) or \
                re.search(r"\{\{IPA\|en\|(/[^|}]+/)", wt)
            if m:
                return m.group(2)
        except WiktionaryBusy:
            raise
        except Exception:
            continue
    return ""


def _sample(term: str, nodes) -> tuple[str, str]:
    """A short sentence from the story using the term, and who says it (the narrator if it is narration)."""
    rx = re.compile(rf"(?<![\w-]){re.escape(term)}(?![\w-])")
    cands = []                                         # (score, sentence, speaker)
    for n in nodes:
        if not rx.search(n.text):
            continue
        text = re.sub(r"\s*\[[^\]]*\]", "", n.text)    # drop bracketed notes
        for s in re.split(r"(?<!\bMr)(?<!\bMrs)(?<!\bMs)(?<!\bDr)(?<=[.!?])\s+", text):
            if not rx.search(s):
                continue
            words = len(s.split())
            score = (0 if 5 <= words <= 24 else 1, 0 if n.node_type == "dialogue" else 1, abs(words - 12))
            cands.append((score, s.strip(), n.speaker_tag))
    if not cands:
        return term, "NARRATOR"
    _, s, who = min(cands)
    if len(s.split()) > 30:
        s = " ".join(s.split()[:30])
    return s, who


def propose(story: str, nodes, characters, model: str, region: str = "",
            log: Optional[Callable[[str], None]] = None,
            progress: Optional[Callable[..., None]] = None) -> dict:
    """Add proposed entries for newly found terms. Existing entries (including hand edits) are never touched.
    progress(message, finished, total) reports a bar that covers the scan, the lookups and the respelling batches."""
    table = load(story)
    state = {"done": 0, "total": 0}

    def tick(msg: str, total: int = 0, advance: int = 0) -> None:
        state["total"] += total
        state["done"] += advance
        if progress:
            progress(msg, state["done"], state["total"])

    new = [t for t in find_terms(nodes, characters, model, region, log, tick) if t not in table]
    if not new:
        return table
    ipa = {}
    lookups = new[:WIKTIONARY_MAX]
    batches = (len(new) + 39) // 40
    tick(f"looking up {len(lookups)} terms on Wiktionary", total=len(lookups) + batches)
    for n_done, t in enumerate(lookups, 1):
        try:
            ipa[t] = wiktionary_ipa(t)
            tick(f"Wiktionary lookups ({n_done}/{len(lookups)})", advance=1)
        except WiktionaryBusy:
            tick("Wiktionary is rate-limiting; skipping the rest", advance=len(lookups) - n_done + 1)
            if log:
                log("Wiktionary is rate-limiting this machine (HTTP 429); skipping IPA lookups for now, "
                    "respellings will rest on the LLM alone")
            break
    if log:
        log(f"{len(new)} new terms; Wiktionary had IPA for {sum(1 for v in ipa.values() if v)}")
    samples = {t: _sample(t, nodes) for t in new}
    spelt: dict[str, str] = {}
    for i in range(0, len(new), 40):
        batch = new[i:i + 40]
        if log:
            log(f"respelling terms {i + 1}-{i + len(batch)} of {len(new)}")
        tick(f"respelling terms {i + 1}-{i + len(batch)} of {len(new)}")
        lines = "\n".join(f'- {t} | IPA: {ipa.get(t) or "unknown"} | in use: {samples[t][0][:160]}' for t in batch)
        data = _ask(model, (
            "For each term, write a respelling in plain English letters that makes an English text-to-speech engine "
            "say it as a native speaker would. Use hyphens between syllables and double vowels for long vowels "
            "(e.g. 'Paa-tee'). If the word is already read correctly by an English engine, repeat it unchanged. "
            "Use the IPA when given, and the sentence to know the language. "
            f"{('The story is set in ' + region + '. ') if region else ''}"
            "Return ONLY a JSON object mapping each term to its respelling.\n\n" + lines))
        if isinstance(data, dict):
            spelt.update({k: v for k, v in data.items() if isinstance(v, str)})
        tick(f"respelled {min(i + 40, len(new))} of {len(new)} terms", advance=1)
    for t in new:
        sample, speaker = samples[t]
        table[t] = {"respelling": spelt.get(t, t), "ipa": ipa.get(t, ""),
                    "source": "wiktionary+llm" if ipa.get(t) else "llm",
                    "sample": sample, "speaker": speaker, "status": "proposed", "auditioned": ""}
    save(story, table)
    return table
