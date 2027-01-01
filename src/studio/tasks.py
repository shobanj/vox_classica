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
    # someone who speaks with another's voice gets it by that other character getting one
    by = {c.tag: c for c in cast}
    sources = [by[c.base_voice_profile.same_voice_as] for c in want if c.base_voice_profile.same_voice_as in by]
    want = [c for c in want if c.base_voice_profile.same_voice_as not in by]
    want += [s for s in sources if s not in want and not book.voice_file(s)]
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


def design_all(job, book: Book, payload: dict, job_id: int) -> None:
    """Design an ElevenLabs voice for everyone who matters and has no designed or locked one."""
    from src.audio.voice_designer import VoiceDesigner
    from src.extractors import profile_filler
    _step(job, job_id, "Designing voices")
    cast = book.cast()
    want = book.wanting_design(cast, book.mentions(cast), MAIN_MENTIONS)
    if not want:
        return
    if profile_filler.needs_filling(want):          # a voice designed for the wrong gender or age is money wasted
        with job.report.task("Inferring unstated gender, age and accent...") as (bar, task):
            if profile_filler.fill(want, [], job.model, book.text()[:1800], title=book.project["title"],
                                   log=job.report.log, progress=job.report.updater(bar, task)):
                book.save_cast(cast)
    batch = [c.model_copy(deep=True) for c in want]
    for c in batch:
        c.base_voice_profile.same_voice_as = ""
    with job.report.task("Designing voices...") as (bar, task):
        VoiceDesigner(book.slug, reuse_existing=True).design_cast(
            batch, log=job.report.log, story_text=book.text(), model_name=job.model,
            progress=job.report.updater(bar, task, "Designing voices: "))
    by_tag = {c.tag: c for c in cast}
    for made in batch:
        owner = by_tag[made.tag]
        for x in [owner] + [x for x in cast if x.base_voice_profile.same_voice_as == owner.tag and x is not owner]:
            x.base_voice_profile.reference_audio_path = made.base_voice_profile.reference_audio_path
            x.base_voice_profile.seed_dialogue = made.base_voice_profile.seed_dialogue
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


def audition(book: Book, term: str) -> None:
    """Record a word's sample sentence with its current respelling, in the voice of whoever says it."""
    from src import pronunciation
    from src.audio.tts_driver import FishAudioTTSDriver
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


def record_words(job, book: Book) -> None:
    """Record every suggested pronunciation, so each can be played at once. A word that cannot be recorded can still
    be recorded from the screen, so failures do not stop the job."""
    todo = [t for t, e in book.words().items()
            if e.get("status") != "rejected" and not os.path.exists(book.audition_path(t))]
    if not todo:
        return
    failures = 0
    with job.report.task("Recording pronunciations...", total=len(todo)) as (bar, task):
        for done, term in enumerate(todo):
            job.report.check()
            bar.update(task, completed=done, description=f"Recording pronunciations: {term}")
            try:
                audition(book, term)
                failures = 0
            except Exception as e:
                job.report.log(f"Could not record {term}: {type(e).__name__}: {str(e)[:150]}")
                failures += 1
                if failures == 3:                   # the speech service is not answering
                    job.report.log("Leaving the other recordings to be made from the Pronunciation screen.")
                    return


def hear(job, book: Book, payload: dict, job_id: int) -> None:
    """Record one word on request. It is about to be played, so it counts as heard."""
    term = payload["term"]
    _step(job, job_id, f"Recording “{term}”")
    audition(book, term)
    book.mark_heard(term)


def _part_job(job, book: Book, number: int):
    """Point the pipeline job at one part, using the parts analysis made."""
    from src.studio.script import Part
    part = Part(book, number)
    job.plan, job.part = part.plan, number
    return part


# the activities of writing a part, and how each one's progress messages begin
WRITING = [("Split the text into speakers", r"^Tagging paragraphs"),
           ("Check who speaks", r"^Checking who speaks"),
           ("Direct the dialogue", r"^Enriching dialogue"),
           ("Direct the narration", r"^Directing "),
           ("Plan the scenes", r"^Scene sheet \("),
           ("Find sounds", r"^Finding sounds")]


def script(job, book: Book, payload: dict, job_id: int) -> None:
    """Write the script, scene sheet and sounds of one part, or of every part. What is already up to date is not
    done again, and writing a script again keeps the user's line changes."""
    from src import pipeline
    from src.studio.run_job import Checklist
    from src.studio.script import plan
    every = bool(payload.get("all"))
    numbers = [p["n"] for p in plan(book)] if every else [payload["part"]]
    job.args.rescript = bool(payload.get("again"))
    for finished, number in enumerate(numbers):
        part = _part_job(job, book, number)
        overall = {"label": "Parts finished", "state": "running", "done": finished,
                   "total": len(numbers)} if every else None
        checklist = job.report.bar.checklist = Checklist(WRITING, overall)
        if not os.getenv("FREESOUND_API_KEY"):
            checklist.skip(5, "no Freesound key")
        _step(job, job_id, f"Part {number} of {len(numbers)}" if every else f"Writing part {number}")
        checklist.at(0)
        job.report.bar.show()

        before = os.path.getmtime(part.script_path) if part.exists() else 0
        pipeline.script(job)
        if part.exists() and os.path.getmtime(part.script_path) != before:
            lost = part.reapply_edits()
            if lost:
                job.report.log(f"{lost} of your changes have no matching line in the new script")
        for index, activity in ((4, pipeline.scenes), (5, pipeline.sounds)):
            checklist.at(index)
            job.report.bar.show()
            activity(job)
        checklist.at(len(WRITING))
        if overall:
            overall["done"] = finished + 1
        job.report.bar.show()


RENDERING = [("Prepare sounds and voices", r"^Rendering audio drama"),
             ("Speak the lines", r"^Synthesizing (\d+)/(\d+)"),
             ("Mix and master", r"^Stitching ")]


def render(job, book: Book, payload: dict, job_id: int) -> None:
    """Make the audio of one part, or of every written part. Parts already up to date are left alone."""
    from src import pipeline
    from src.studio.run_job import Checklist
    from src.studio.script import Part, plan
    every = bool(payload.get("all"))
    numbers = [p["n"] for p in plan(book) if Part(book, p["n"]).exists()] if every else [payload["part"]]
    for finished, number in enumerate(numbers):
        _part_job(job, book, number)
        overall = {"label": "Parts finished", "state": "running", "done": finished,
                   "total": len(numbers)} if every else None
        checklist = job.report.bar.checklist = Checklist(RENDERING, overall)
        _step(job, job_id, f"Making the audio of part {number}")
        checklist.at(0)
        job.report.bar.show()
        pipeline.sounds(job)                 # anything added since the script was written
        pipeline.narrators_step(job)
        pipeline.render(job)
        checklist.at(len(RENDERING))
        if overall:
            overall["done"] = finished + 1
        job.report.bar.show()


def boundary(job, book: Book, payload: dict, job_id: int) -> None:
    """Move the break between two parts."""
    from src.studio.boundary import move
    _step(job, job_id, "Moving the part break")
    move(book, payload["part"], payload["line_id"], payload["direction"])


def start_afresh(job, book: Book, payload: dict, job_id: int) -> None:
    from src.studio.reset import reset
    _step(job, job_id, "Starting afresh")
    reset(job, book, payload["target"], book.project["id"])


def preview(job, book: Book, payload: dict, job_id: int) -> None:
    """Voice one line as a render would, so it can be heard."""
    from src import pipeline, pronunciation
    from src.audio.stitcher import AudioStitcher
    part = _part_job(job, book, payload["part"])
    _step(job, job_id, "Recording the line")
    nodes = part.nodes()
    node = part._node(nodes, payload["line_id"])
    signature = part.signature(node)
    speaking = node.model_copy()
    everyone = book.cast()
    pipeline.narrators_step(job)                       # a letter is read by its writer
    pipeline._narrated(job, nodes, everyone)
    speaking = next(n for n in nodes if n.line_id == node.line_id)
    cast = pipeline._speaking_cast(job, [speaking], everyone)
    stitcher = AudioStitcher(pipeline._driver(job, [speaking]))
    voices = stitcher._resolve_character_voices(cast)
    path, _ = stitcher.line_clip(speaking, voices, pronunciation.active(book.words()),
                                 output_dir=book.path("output"), force=bool(payload.get("again")))
    previews = book._json(part.previews_path(), {})
    previews[node.line_id] = {"file": path.replace("\\", "/"), "signature": signature}
    book._write(part.previews_path(), json.dumps(previews))


def sound(job, book: Book, payload: dict, job_id: int) -> None:
    """Offer other sounds for a cue or a background: from the library, or generated."""
    from src.audio.sound_library import SoundLibrary
    part = _part_job(job, book, payload["part"])
    target, sheet = payload["target"], part.sheet()
    kind, *rest = target.split("-")
    if kind == "effect":
        effect = part._effect(sheet, rest[0])
        phrase, current = effect["sound"], effect.get("file")
    else:
        scene, index = part._scene(sheet, int(rest[0])), int(rest[1])
        files = scene.get("ambience_files") or []
        phrase, current = scene["ambience"][index], files[index] if index < len(files) else None
    _step(job, job_id, f"Looking for “{phrase}”")
    library = SoundLibrary()
    seen = {current} | {o["file"] for o in part.offers(target)}
    if payload.get("generate"):
        made = library._generate(phrase, kind, suffix=f"_{job_id}")
        found = [made] if made else []
    else:
        found = library.alternatives(phrase, kind, seen)
    if not found:
        raise BookError("No other sound was found. Try different words.")
    offers = [{"file": f["file"], "name": f["name"], "by": f["username"]} for f in found]
    book._write(f"{part.offer_dir(target)}/offers.json", json.dumps(offers))


KINDS = {"render": render, "boundary": boundary, "reset": start_afresh, "script": script, "preview": preview, "sound": sound, "fill": fill, "match": match, "design_all": design_all, "another": another, "design": design, "hear": hear}
# jobs that rewrite the cast: the screens do not edit it while one is waiting or running
REWRITE_CAST = ("analyse", "fill", "match", "design_all", "script", "render", "boundary", "reset")
