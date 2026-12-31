"""
A searchable index of one story's text, cached between runs.

The cleaned text is cut into passages (paragraphs, with long ones split at sentence ends) and each passage is
embedded. Two kinds of search are combined, because embeddings alone are weak at exact facts such as an age:
  - semantic: passages closest in meaning to a question ("How old is Paati?")
  - keyword:  passages containing a name or phrase (SQLite full-text search)

The index lives in data/index/<story>/ and is reused while the text and the embedding model are unchanged.
"""
import hashlib
import json
import os
import re
import sqlite3
from typing import Callable, Optional

import numpy as np

from src.paths import DATA
from src import embeddings

MAX_PASSAGE_CHARS = 700
INDEX_DIR = f"{DATA}/index"


def split_passages(text: str) -> list[dict]:
    passages: list[dict] = []
    for p_idx, para in enumerate(l.strip() for l in text.split("\n") if l.strip()):
        if len(para) <= MAX_PASSAGE_CHARS:
            chunks = [para]
        else:
            chunks, cur = [], ""
            for s in re.split(r"(?<=[.!?])\s+", para):
                if cur and len(cur) + len(s) + 1 > MAX_PASSAGE_CHARS:
                    chunks.append(cur)
                    cur = s
                else:
                    cur = f"{cur} {s}".strip()
            if cur:
                chunks.append(cur)
        for c in chunks:
            passages.append({"id": len(passages), "para": p_idx, "text": c})
    return passages


class StoryIndex:
    def __init__(self, passages: list[dict], vectors: np.ndarray, model: str):
        self.passages = passages
        self.vectors = vectors
        self.model = model
        self._fts = sqlite3.connect(":memory:")
        self._fts.execute("CREATE VIRTUAL TABLE p USING fts5(text)")
        self._fts.executemany("INSERT INTO p(rowid, text) VALUES (?, ?)", [(x["id"], x["text"]) for x in passages])

    # ---- build / load ---------------------------------------------------------------------------------------
    @classmethod
    def load_or_build(cls, text: str, story: str, root: str = INDEX_DIR,
                      log: Optional[Callable[[str], None]] = None) -> "StoryIndex":
        model = embeddings.model_name()
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
        d = os.path.join(root, story)
        meta_p, pass_p, vec_p = (os.path.join(d, n) for n in ("meta.json", "passages.json", "vectors.npy"))
        if all(os.path.exists(p) for p in (meta_p, pass_p, vec_p)):
            with open(meta_p, encoding="utf-8") as f:
                meta = json.load(f)
            if meta.get("hash") == digest and meta.get("model") == model:
                with open(pass_p, encoding="utf-8") as f:
                    passages = json.load(f)
                if log:
                    log(f"story index loaded from cache ({len(passages)} passages, {model})")
                return cls(passages, np.load(vec_p), model)
        passages = split_passages(text)
        if log:
            log(f"building story index: {len(passages)} passages with {model}...")
        vectors = embeddings.embed([p["text"] for p in passages], "document", model)
        os.makedirs(d, exist_ok=True)
        with open(pass_p, "w", encoding="utf-8") as f:
            json.dump(passages, f, ensure_ascii=False)
        np.save(vec_p, vectors)
        with open(meta_p, "w", encoding="utf-8") as f:
            json.dump({"hash": digest, "model": model, "passages": len(passages)}, f)
        return cls(passages, vectors, model)

    # ---- search ---------------------------------------------------------------------------------------------
    def semantic(self, question: str, k: int = 4) -> list[int]:
        q = embeddings.embed([question], "query", self.model)[0]
        scores = self.vectors @ q
        return [int(i) for i in np.argsort(-scores)[:k]]

    def keyword(self, terms: list[str], limit: int = 40) -> list[int]:
        """Passages containing any of the terms (names, phrases), in story order."""
        phrases = [t.replace('"', " ").strip() for t in terms if t and t.strip()]
        if not phrases:
            return []
        query = " OR ".join(f'"{p}"' for p in phrases)
        try:
            rows = self._fts.execute("SELECT rowid FROM p WHERE p MATCH ? ORDER BY rowid LIMIT ?", (query, limit)).fetchall()
        except sqlite3.OperationalError:
            return []
        return [r[0] for r in rows]

    def text(self, ids) -> str:
        ids = sorted(set(i for i in ids if 0 <= i < len(self.passages)))
        out, prev = [], None
        for i in ids:
            if prev is not None and i != prev + 1:
                out.append("...")
            out.append(self.passages[i]["text"])
            prev = i
        return "\n".join(out)

    def neighbours(self, ids, n: int = 1) -> set[int]:
        out: set[int] = set()
        for i in ids:
            out.update(range(max(0, i - n), min(len(self.passages), i + n + 1)))
        return out


QUESTIONS = [
    "How old is {n}? Stated age, years old, young, old, elderly, grandmother, born.",
    "Is {n} a man or a woman? He, him, his, she, her.",
    "Where is {n} from? Which language, region or accent does {n} speak with?",
    "What does {n}'s voice sound like? How does {n} speak: tone, manner, volume.",
    "Who is {n} related to? Mother, father, husband, wife, son, daughter, grandmother, family relationships.",
]


def evidence_for(index: StoryIndex, name: str, aliases: list[str], per_question: int = 4,
                 mention_cap: int = 16, max_chars: int = 7000) -> str:
    """Passages that answer questions about one character, plus passages that mention them by name."""
    label = name + (f" (also called {', '.join(aliases[:3])})" if aliases else "")
    semantic: set[int] = set()
    for q in QUESTIONS:
        semantic.update(index.semantic(q.format(n=label), per_question))
    # keyword search on names only: capitalised aliases ("Amma"), not generic words like "mother"
    names = [name] + [a for a in aliases if a[:1].isupper()]
    mentions = index.keyword(names, limit=200)
    if len(mentions) > mention_cap:                       # spread the sample over the whole story
        step = len(mentions) / mention_cap
        mentions = [mentions[int(i * step)] for i in range(mention_cap)]
    # semantic hits (with neighbours) come first; name mentions fill whatever room is left
    chosen = set(index.neighbours(semantic, 1))
    size = sum(len(index.passages[i]["text"]) for i in chosen)
    for i in mentions:
        if i in chosen:
            continue
        if size + len(index.passages[i]["text"]) > max_chars:
            break
        chosen.add(i)
        size += len(index.passages[i]["text"])
    return index.text(chosen)
