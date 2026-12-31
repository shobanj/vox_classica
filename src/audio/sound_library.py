"""
Sound library: turn a sound description ("wooden gate creaking open") into a local wav file.

Sounds come from freesound.org through its API and are cached under data/sounds/, so each phrase is fetched
once and reused by every story. Only the preview (an mp3 that needs just the API key) is downloaded, and it is
converted to a loudness-normalised 24 kHz mono wav, the same format as the voices.

Settings (.env):
  FREESOUND_API_KEY    required, from https://freesound.org/apiv2/apply
  FREESOUND_LICENSES   comma list of cc0 and/or by (default "cc0"); "by" needs attribution, which is
                       recorded in data/sounds/credits.json
"""
import hashlib
import json
import math
import os
import re
import subprocess
import time
from typing import Optional

import httpx

API = "https://freesound.org/apiv2"
KINDS = {
    # kind: (min seconds, max seconds, loudnorm target LUFS)
    "ambience": (20, 240, -26),     # a bed long enough to loop without an obvious repeat; sits under speech
    "effect": (0.3, 8, -20),        # short, one-shot
}
LICENSE_NAMES = {"cc0": "Creative Commons 0", "by": "Attribution"}
STOP = {"a", "an", "the", "of", "on", "in", "and", "with", "to", "from", "at", "being", "is"}


def _words(s: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", s.lower()) if w not in STOP]


def _license_ok(license_value: str, allowed: set[str]) -> bool:
    v = (license_value or "").lower()
    if "cc0" in allowed and ("zero" in v or "publicdomain" in v or "creative commons 0" in v):
        return True
    if "by" in allowed and ("/by/" in v or v.strip() == "attribution"):
        return True
    return False


def _queries(phrase: str) -> list[str]:
    """The phrase, then progressively looser searches (Freesound requires every word to match)."""
    ws = _words(phrase)
    out = [" ".join(ws)]
    if len(ws) > 3:
        out.append(" ".join(ws[:3]))
    if len(ws) > 2:
        out.append(" ".join(ws[:2]))
    seen, uniq = set(), []
    for q in out:
        if q and q not in seen:
            seen.add(q)
            uniq.append(q)
    return uniq


def _score(sound: dict, query_words: list[str]) -> float:
    text = " ".join([sound.get("name", ""), " ".join(sound.get("tags", [])), sound.get("description", "") or ""]).lower()
    overlap = sum(1 for w in query_words if w in text) / max(1, len(query_words))
    rating = (sound.get("avg_rating", 0) / 5) if sound.get("num_ratings", 0) >= 3 else 0.3
    pop = min(1.0, math.log1p(sound.get("num_downloads", 0)) / 8)
    return overlap * 3 + rating + pop * 0.5


class SoundLibrary:
    def __init__(self, root: str = "data/sounds", judge=None):
        """judge(phrase, kind, candidates) -> index of the best candidate or None; see llm_judge()."""
        self.judge = judge
        self.root = root
        self.index_path = os.path.join(root, "index.json")
        self.credits_path = os.path.join(root, "credits.json")
        os.makedirs(root, exist_ok=True)
        self.index: dict = {}
        if os.path.exists(self.index_path):
            with open(self.index_path, encoding="utf-8") as f:
                self.index = json.load(f)
        self.key = os.getenv("FREESOUND_API_KEY", "")
        lic = os.getenv("FREESOUND_LICENSES", "cc0")
        self.allowed = {x.strip().lower() for x in lic.split(",") if x.strip() in LICENSE_NAMES} or {"cc0"}
        self._last_call = 0.0
        self.generated = 0      # sounds generated this run (each costs ElevenLabs credits)

    # ---- public ---------------------------------------------------------------------------------------------
    def get(self, phrase: str, kind: str) -> Optional[dict]:
        """Return {file, id, name, license, username, url, query} for the phrase, or None if nothing suitable."""
        phrase = re.sub(r"\s+", " ", phrase.strip().lower())
        key = f"{kind}:{phrase}"
        hit = self.index.get(key)
        if hit is not None and not hit.get("miss") and os.path.exists(hit["file"]):
            return hit
        if hit is not None and hit.get("miss") and (hit.get("generated_tried") or not self._can_generate()):
            return None
        result = None
        if hit is None:
            if not self.key:
                raise RuntimeError("FREESOUND_API_KEY is not set in .env")
            result = self._find(phrase, kind)
        if result is None and self._can_generate():
            result = self._generate(phrase, kind)
            if result is None:
                self.index[key] = {"miss": True, "generated_tried": True}
                self._save()
                return None
        self.index[key] = result or {"miss": True}
        self._save()
        return result

    def alternatives(self, phrase: str, kind: str, exclude: set, count: int = 3) -> list[dict]:
        """Up to `count` library sounds for the phrase for a person to choose between, skipping file paths in
        `exclude`. Nothing is remembered as the answer for the phrase."""
        if not self.key:
            raise RuntimeError("FREESOUND_API_KEY is not set in .env")
        phrase = re.sub(r"\s+", " ", phrase.strip().lower())
        words, found = _words(phrase), []
        for q in _queries(phrase):
            results = [s for s in self._search(q, kind, True) if _license_ok(s.get("license", ""), self.allowed)]
            for sound in sorted(results, key=lambda s: _score(s, words), reverse=True):
                slug = re.sub(r"[^a-z0-9]+", "_", phrase)[:40].strip("_")
                path = os.path.join(self.root, kind, f"{slug}_{sound['id']}.wav").replace(os.sep, "/")
                if path in exclude or any(f["id"] == sound["id"] for f in found):
                    continue
                try:
                    found.append(self._download(sound, kind, phrase, q))
                except Exception as e:
                    print(f"  [sounds] download failed for {sound.get('id')}: {type(e).__name__}: {str(e)[:100]}")
                if len(found) >= count:
                    return found
        return found

    # ---- search + download ----------------------------------------------------------------------------------
    def _throttle(self):
        wait = 0.7 - (time.time() - self._last_call)    # stay well inside the burst limit
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.time()

    def _search(self, query: str, kind: str, with_license_filter: bool) -> list[dict]:
        lo, hi, _ = KINDS[kind]
        flt = f"duration:[{lo} TO {hi}]"
        if with_license_filter:
            names = " OR ".join(f'"{LICENSE_NAMES[a]}"' for a in sorted(self.allowed))
            flt = f"license:({names}) " + flt
        params = {"query": query, "filter": flt, "page_size": 30, "sort": "score",
                  "fields": "id,name,tags,description,username,license,previews,duration,avg_rating,num_ratings,num_downloads,url"}
        for attempt in range(4):
            self._throttle()
            r = httpx.get(f"{API}/search/", params=params, headers={"Authorization": f"Token {self.key}"}, timeout=30)
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code == 400 and with_license_filter:
                return self._search(query, kind, False)        # the licence filter was rejected: filter locally
            r.raise_for_status()
            return r.json().get("results", [])
        raise RuntimeError("Freesound rate limit: try again in a minute")

    def _find(self, phrase: str, kind: str) -> Optional[dict]:
        words = _words(phrase)
        for q in _queries(phrase):
            results = [s for s in self._search(q, kind, True) if _license_ok(s.get("license", ""), self.allowed)]
            if not results:
                continue
            top = sorted(results, key=lambda s: _score(s, words), reverse=True)[:8]
            best = self._judge(phrase, kind, top)
            if best is None:
                continue
            try:
                return self._download(best, kind, phrase, q)
            except Exception as e:
                print(f"  [sounds] download failed for {best.get('id')}: {type(e).__name__}: {str(e)[:100]}")
        return None

    def _judge(self, phrase: str, kind: str, candidates: list[dict]) -> Optional[dict]:
        """Pick the candidate that really is the wanted sound, or None. Uses the LLM when one is configured."""
        if self.judge is not None:
            idx = self.judge(phrase, kind, candidates)
            if idx != -2:
                return candidates[idx] if idx is not None and 0 <= idx < len(candidates) else None
        words = _words(phrase)
        best = candidates[0]
        text = " ".join([best.get("name", ""), " ".join(best.get("tags", []))]).lower()
        hits = sum(1 for w in words if w[:4] in text)
        return best if hits / max(1, len(words)) >= 0.67 else None

    def _download(self, sound: dict, kind: str, phrase: str, query: str) -> dict:
        import imageio_ffmpeg
        url = sound["previews"].get("preview-hq-mp3") or sound["previews"].get("preview-lq-mp3")
        slug = re.sub(r"[^a-z0-9]+", "_", phrase)[:40].strip("_")
        d = os.path.join(self.root, kind)
        os.makedirs(d, exist_ok=True)
        base = f"{slug}_{sound['id']}"
        mp3, wav = os.path.join(d, base + ".mp3"), os.path.join(d, base + ".wav")
        self._throttle()
        r = httpx.get(url, timeout=60, follow_redirects=True)
        r.raise_for_status()
        with open(mp3, "wb") as f:
            f.write(r.content)
        _, _, lufs = KINDS[kind]
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", mp3,
                        "-af", f"loudnorm=I={lufs}:TP=-2:LRA=11", "-ar", "24000", "-ac", "1", wav], check=True)
        os.remove(mp3)
        info = {"file": wav.replace(os.sep, "/"), "id": sound["id"], "name": sound.get("name", ""),
                "username": sound.get("username", ""), "license": sound.get("license", ""),
                "url": sound.get("url", ""), "duration": sound.get("duration"), "query": query}
        self._credit(info)
        return info

    # ---- generation fallback (ElevenLabs sound effects) ----------------------------------------------------
    def _can_generate(self) -> bool:
        return (bool(os.getenv("ELEVENLABS_API_KEY")) and os.getenv("SFX_GENERATE", "1") != "0"
                and self.generated < int(os.getenv("ELEVENLABS_SFX_MAX", "12")))

    def _generate(self, phrase: str, kind: str, suffix: str = "") -> Optional[dict]:
        """Generate the sound with ElevenLabs when the library has nothing suitable (costs credits)."""
        import imageio_ffmpeg
        body = {"text": phrase, "prompt_influence": 0.5}
        if kind == "ambience":
            body.update({"duration_seconds": 25, "loop": True})
        else:
            body.update({"duration_seconds": float(os.getenv("ELEVENLABS_SFX_SECONDS", "3"))})
        r = None
        for model in ("eleven_text_to_sound_v3", "eleven_text_to_sound_v2"):
            r = httpx.post("https://api.elevenlabs.io/v1/sound-generation",
                           params={"output_format": "mp3_44100_128"},
                           headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]},
                           json={**body, "model_id": model}, timeout=120)
            if r.status_code == 200:
                break
        if r is None or r.status_code != 200:
            print(f"  [sounds] generation failed for {phrase!r}: {r.status_code if r is not None else '?'} "
                  f"{(r.text[:140] if r is not None else '')}")
            return None
        self.generated += 1
        slug = re.sub(r"[^a-z0-9]+", "_", phrase)[:40].strip("_")
        d = os.path.join(self.root, kind)
        os.makedirs(d, exist_ok=True)
        mp3, wav = os.path.join(d, f"gen_{slug}{suffix}.mp3"), os.path.join(d, f"gen_{slug}{suffix}.wav")
        with open(mp3, "wb") as f:
            f.write(r.content)
        _, _, lufs = KINDS[kind]
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", mp3,
                        "-af", f"loudnorm=I={lufs}:TP=-2:LRA=11", "-ar", "24000", "-ac", "1", wav], check=True)
        os.remove(mp3)
        return {"file": wav.replace(os.sep, "/"), "id": f"gen:{slug}", "name": f"generated: {phrase}",
                "username": "ElevenLabs", "license": "generated (ElevenLabs)", "url": "", "duration": None,
                "query": phrase, "generated": True}

    # ---- bookkeeping ----------------------------------------------------------------------------------------
    def _credit(self, info: dict):
        credits = {}
        if os.path.exists(self.credits_path):
            with open(self.credits_path, encoding="utf-8") as f:
                credits = json.load(f)
        credits[str(info["id"])] = {k: info[k] for k in ("name", "username", "license", "url")}
        with open(self.credits_path, "w", encoding="utf-8") as f:
            json.dump(credits, f, indent=2, ensure_ascii=False)

    def _save(self):
        with open(self.index_path, "w", encoding="utf-8") as f:
            json.dump(self.index, f, indent=2, ensure_ascii=False)


def llm_judge(model_name: str):
    """A judge for SoundLibrary that asks the LLM which search result is the wanted sound (None if none fit)."""
    from src.llm import completion

    def judge(phrase: str, kind: str, candidates: list[dict]) -> Optional[int]:
        use = ("a steady background bed that plays quietly under dialogue for a whole scene"
               if kind == "ambience" else "a single short sound effect placed at one moment")
        lines = []
        for i, c in enumerate(candidates):
            desc = re.sub(r"\s+", " ", (c.get("description") or ""))[:100]
            lines.append(f"{i}: {c.get('name', '')} | tags: {', '.join(c.get('tags', [])[:8])} | "
                         f"{c.get('duration', 0):.0f}s | {desc}")
        prompt = (
            f"A sound designer needs: {phrase!r}, to be used as {use}.\n"
            "Below are search results from a sound library. Choose the ONE that best is that sound. Be strict: reject "
            "any that are a different sound, are dominated by unrelated noises (speech, music, toilets, insects, "
            "machinery), or are the wrong kind of sound. If none is good, answer null.\n\n"
            + "\n".join(lines) +
            '\n\nReply with JSON only: {"choice": <number or null>}'
        )
        try:
            resp = completion(model=model_name, messages=[{"role": "user", "content": prompt}], temperature=0.0)
            raw = re.sub(r"^```[a-z]*\s*|\s*```$", "", resp.choices[0].message.content.strip())
            choice = json.loads(raw).get("choice")
            return int(choice) if choice is not None else None
        except Exception as e:
            print(f"  [sounds] judge failed, using keyword match: {type(e).__name__}: {str(e)[:80]}")
            return -2     # sentinel: no verdict, fall back to the keyword match

    return judge


def resolve_sheet(sheet: dict, library: SoundLibrary, log=print, progress=None) -> dict:
    """Fill in 'ambience_files' on each scene and 'file' on each effect. Entries already resolved are kept."""
    total = sum(len(s.get("ambience", [])) for s in sheet["scenes"]) + len(sheet["effects"])
    done = 0

    def report(more: int = 0):
        nonlocal done
        done += more
        if progress:
            progress("Finding sounds...", done, total)

    report()
    for s in sheet["scenes"]:
        files = s.get("ambience_files")
        if files is not None and len(files) == len(s.get("ambience", [])) and all(f and os.path.exists(f) for f in files):
            report(len(files))
            continue
        s["ambience_files"] = []
        for phrase in s.get("ambience", []):
            hit = library.get(phrase, "ambience")
            log(f"  scene {s['id']} ambience {phrase!r}: " + (f"{hit['name']} (#{hit['id']})" if hit else "no match"))
            s["ambience_files"].append(hit["file"] if hit else None)
            report(1)
    for e in sheet["effects"]:
        if e.get("file") and os.path.exists(e["file"]):
            report(1)
            continue
        hit = library.get(e["sound"], "effect")
        log(f"  node {e['node']} effect {e['sound']!r}: " + (f"{hit['name']} (#{hit['id']})" if hit else "no match"))
        e["file"] = hit["file"] if hit else None
        report(1)
    return sheet
