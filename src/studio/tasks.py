"""
The jobs behind the setup screens: inferring missing details, and finding, designing and hearing voices. Each runs in
a job process (run_job.py), where STUDIO_DATA is the project's folder.
"""
import dataclasses
import json
import os
import shutil

from src.studio.book import Book, BookError

MAIN_MENTIONS = 5          # "everyone who matters": the narrator and characters named at least this often


def _step(job, job_id: int, label: str):
    from src.studio import db
    job.report.check()
    db.update_job(job_id, step=label, message="", done=0, total=0)


def fill(job, book: Book, payload: dict, job_id: int) -> None:
    """Gender, age and accent the text never states, inferred by the language model."""
    from src.extractors import profile_filler
    _step(job, job_id, "Filling in missing details")
    cast = book.cast()
    with job.report.task("Inferring unstated gender, age and accent...") as (bar, task):
        changed = profile_filler.fill(cast, [], job.model, book.text()[:1800], title=book.project["title"],
                                      log=job.report.log, progress=job.report.updater(bar, task))
    if changed:
        book.save_cast(cast)


def _offer(book: Book, tag: str, source: str, items: list[tuple[str, str]]) -> None:
    """Put candidate clips [(wav path, note)] in front of the user; nothing changes until one is chosen."""
    folder = book.pending_dir(tag)
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder, exist_ok=True)
    meta = []
    for n, (wav, note) in enumerate(items):
        shutil.copyfile(wav, f"{folder}/cand_{n}.wav")
        if os.path.exists(wav[:-4] + ".txt"):
            shutil.copyfile(wav[:-4] + ".txt", f"{folder}/cand_{n}.txt")
        meta.append({"n": n, "note": note})
    with open(f"{folder}/meta.json", "w", encoding="utf-8") as f:
        json.dump({"source": source, "items": meta}, f)


def match(job, book: Book, payload: dict, job_id: int) -> None:
    """Give a voice from the free library to everyone who matters and has none."""
    from src.audio.voice_matcher import VoiceMatcher
    _step(job, job_id, "Choosing voices from the library")
    cast = book.cast()
    counts = book.mentions(cast)
    want = [c for c in cast if not book.voice_file(c)
            and (c.tag == "NARRATOR" or c.is_narrator or counts[c.tag] >= MAIN_MENTIONS)]
    if not want:
        return
    matcher = VoiceMatcher()
    taken = {os.path.basename(os.path.dirname(c.base_voice_profile.reference_audio_path)).rsplit("_", 1)[-1]
             for c in cast if c.base_voice_profile.reference_audio_path}
    matcher.speakers = [s for s in matcher.speakers if s["id"] not in taken]
    batch = [c.model_copy(deep=True) for c in want]            # the matcher writes library paths into these
    matcher.match_cast(batch, log=job.report.log)
    by_tag = {c.tag: c for c in cast}
    for matched in batch:
        book.use_voice(cast, by_tag[matched.tag], matched.base_voice_profile.reference_audio_path)
    book.save_cast(cast)


def another(job, book: Book, payload: dict, job_id: int) -> None:
    """Offer three other library voices for one character."""
    from src.audio.voice_matcher import VoiceMatcher
    _step(job, job_id, "Looking for other voices")
    cast = book.cast()
    target = book._find(cast, payload["tag"])
    matcher = VoiceMatcher()
    seen_file = book.path("voices", "offered.json")
    seen = book._json(seen_file, {})
    found: list[tuple[str, str]] = []
    for n in range(3):
        job.report.check()
        excluded = set(seen.get(target.tag, []))
        probe = target.model_copy(deep=True)
        probe.base_voice_profile.same_voice_as = ""
        matcher.speakers = [s for s in matcher.speakers if s["id"] not in excluded]
        if not matcher.speakers:
            break
        matcher.match_cast([probe], log=job.report.log)
        wav = probe.base_voice_profile.reference_audio_path
        speaker = os.path.basename(os.path.dirname(wav)).rsplit("_", 1)[-1]
        seen.setdefault(target.tag, []).append(speaker)
        found.append((wav, os.path.basename(os.path.dirname(wav)).rsplit("_", 1)[0].replace("_", " ")))
    if not found:
        raise BookError("The library has no further voices to offer for this character.")
    book._write(seen_file, json.dumps(seen))
    _offer(book, target.tag, "library", found)


def design(job, book: Book, payload: dict, job_id: int) -> None:
    """Design a new voice with ElevenLabs from the description, and offer its candidates."""
    from src.audio.voice_designer import VoiceDesigner
    _step(job, job_id, "Designing a voice")
    target = book._find(book.cast(), payload["tag"])
    items = VoiceDesigner(book.slug).candidates(target, payload["description"],
                                                book.path("voices", "designs", target.tag.lower()),
                                                log=job.report.log)
    _offer(book, target.tag, "designed", items)


def hear(job, book: Book, payload: dict, job_id: int) -> None:
    """Record a word's sample sentence with its current respelling, in the voice of whoever says it."""
    from src import pronunciation
    from src.audio.tts_driver import FishAudioTTSDriver
    _step(job, job_id, f"Recording “{payload['term']}”")
    term = payload["term"]
    entry = book.words().get(term)
    if not entry:
        raise BookError("No such word.")
    respelling = entry["respelling"]
    path = book.audition_path(term)
    if not os.path.exists(path):
        cast = book.cast()
        by_tag = {c.tag: c for c in cast}
        speaker = by_tag.get(entry.get("speaker")) or by_tag.get("NARRATOR") or cast[0]
        driver = FishAudioTTSDriver()
        voice = driver.resolve_voice(speaker)
        text = pronunciation.apply(entry.get("sample") or term, {term: respelling})
        os.makedirs(os.path.dirname(path), exist_ok=True)
        driver.synthesize(text, dataclasses.replace(voice, speed=0.99), path + ".part.wav")
        os.replace(path + ".part.wav", path)
    table = book.words()                       # read again: the screen may have changed it while we recorded
    if term in table and table[term]["respelling"] == respelling:
        table[term]["auditioned"] = respelling
        book.save_words(table)


KINDS = {"fill": fill, "match": match, "another": another, "design": design, "hear": hear}
# jobs that rewrite the cast: the screens do not edit it while one is waiting or running
REWRITE_CAST = ("analyse", "fill", "match")
