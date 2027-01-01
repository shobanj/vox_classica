"""
What a render would do, for every part: `python -m src.studio.status <project id>` prints it as JSON.

A separate process, started with STUDIO_DATA set like a job, because whether audio is out of date depends on
settings that are read when the pipeline is imported. Nothing is fetched and nothing is spoken.
"""
import contextlib
import json
import os
import sys

from dotenv import load_dotenv

from src.studio import db
from src.studio.run_job import ROOT, build_job


def part_status(job, voice_map, stitcher, respell, unvoiced: set) -> dict:
    from src import lines, pipeline, stamps
    if not os.path.exists(job.script_path):
        return {"state": "unwritten", "lines": 0, "to_voice": 0, "characters": 0, "needs_voice": []}
    nodes = lines.load_script(job.script_path)
    pipeline.narrators_step(job)
    job.sheet = lines.load_sheet(job.scenes_path, nodes) if os.path.exists(job.scenes_path) else None
    spoken = lines.load_script(job.script_path)
    pipeline._narrated(job, spoken, job.characters())       # a letter is read by its writer

    to_voice, characters, waiting = 0, 0, set()
    for node in spoken:
        if not any(ch.isalnum() for ch in node.text):
            continue
        tag = node.speaker_tag if node.speaker_tag in voice_map or node.speaker_tag in unvoiced else "NARRATOR"
        if tag in unvoiced:
            waiting.add(node.speaker_name)
        elif tag in voice_map and os.path.exists(stitcher.clip_path(node, voice_map, respell)[0]):
            continue
        to_voice += 1
        characters += len(node.text)

    if not os.path.exists(job.wav_path):
        state = "not_made"
    elif not to_voice and stamps.get(job.unit, "render") == pipeline.render_inputs(job):
        state = "ready"
    else:
        state = "out_of_date"
    made = int(os.path.getmtime(job.wav_path)) if os.path.exists(job.wav_path) else 0
    return {"state": state, "made": made, "lines": len(spoken), "to_voice": to_voice, "characters": characters,
            "needs_voice": sorted(waiting), "designs": job.args.voices == "elevenlabs"}


def status(project_id: str) -> list[dict]:
    project = db.get_project(project_id)
    from src import config
    os.environ.update(config.load(f"{db.project_dir(project_id)}/project.yaml").env)
    load_dotenv(os.path.join(ROOT, ".env"))

    from src import pronunciation
    from src.audio.stitcher import AudioStitcher
    from src.studio.book import Book
    from src.studio.script import plan

    job = build_job(project, 0)
    book = Book(project)
    job.plan = plan(book)
    cast = job.characters()
    voiced = [c for c in cast if os.path.exists(c.base_voice_profile.reference_audio_path or "")]
    unvoiced = {c.tag for c in cast} - {c.tag for c in voiced}
    stitcher = AudioStitcher(pipeline_driver(job))
    voice_map = {}
    if voiced:
        settings = stitcher.tts_driver.assign_cast_voices(voiced) \
            if hasattr(stitcher.tts_driver, "assign_cast_voices") \
            else {c.tag: stitcher.tts_driver.resolve_voice(c) for c in voiced}
        voice_map = {tag: (None, s) for tag, s in settings.items()}
    respell = pronunciation.active(book.words())

    out = []
    for p in job.plan:
        job.part = p["n"]
        out.append({"n": p["n"], "minutes": p["minutes"], "label": p["label"],
                    **part_status(job, voice_map, stitcher, respell, unvoiced)})
    return out


def pipeline_driver(job):
    from src import pipeline
    return pipeline._driver(job, [])


if __name__ == "__main__":
    with contextlib.redirect_stdout(sys.stderr):            # the pipeline logs as it goes; only the answer is output
        answer = status(sys.argv[1])
    print(json.dumps(answer))
