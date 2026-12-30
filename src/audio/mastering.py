"""
Final mastering and delivery: loudness-normalise the finished mix, then write the MP3 with tags, chapters and cover art.

Loudness follows the common spoken-word target of -16 LUFS integrated with a -1.5 dB true-peak ceiling (ffmpeg
loudnorm, measured first and then applied linearly, so the dynamics are not squashed). Every part of a book therefore
plays at the same level. Knobs (.env or the project file): MASTER=0 to skip, MASTER_LUFS (default -16), MASTER_TP
(default -1.5), MASTER_LRA (default 11).
"""
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime

MASTER = os.getenv("MASTER", "1") != "0"
LUFS = float(os.getenv("MASTER_LUFS", "-16"))
TRUE_PEAK = float(os.getenv("MASTER_TP", "-1.5"))
LRA = float(os.getenv("MASTER_LRA", "11"))


def _run(cmd: list[str]) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-400:])
    return r.stderr


def master(ffmpeg: str, in_wav: str, out_wav: str, sample_rate: int) -> dict:
    """Measure, then apply loudness normalisation. Returns {"before": LUFS, "after": LUFS, "true_peak": dBTP}."""
    base = f"loudnorm=I={LUFS}:TP={TRUE_PEAK}:LRA={LRA}"
    first = _run([ffmpeg, "-hide_banner", "-nostats", "-i", in_wav, "-af", base + ":print_format=json", "-f", "null", "-"])
    block = re.findall(r"\{[^{}]*\}", first)
    if not block:
        raise RuntimeError("loudnorm gave no measurement")
    m = json.loads(block[-1])
    second = (f"{base}:measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
              f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true:print_format=json")
    # loudnorm resamples to 192 kHz unless told otherwise
    out = _run([ffmpeg, "-hide_banner", "-nostats", "-y", "-i", in_wav, "-af", second, "-ar", str(sample_rate), out_wav])
    done = json.loads(re.findall(r"\{[^{}]*\}", out)[-1])
    return {"before": float(m["input_i"]), "after": float(done["output_i"]), "true_peak": float(done["output_tp"])}


def _esc(v: str) -> str:
    """ffmetadata escaping: = ; # \\ and newlines."""
    return re.sub(r"([=;#\\\n])", r"\\\1", str(v))


def write_ffmetadata(path: str, tags: dict, chapters: list[tuple[int, int, str]]) -> None:
    lines = [";FFMETADATA1"] + [f"{k}={_esc(v)}" for k, v in tags.items() if v not in (None, "")]
    for start, end, title in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(start)}", f"END={int(max(end, start + 1))}",
                  f"title={_esc(title)}"]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def encode_mp3(ffmpeg: str, in_wav: str, out_mp3: str, tags: dict, chapters: list[tuple[int, int, str]],
               cover: str = "", bitrate: str = "192k") -> None:
    """MP3 with ID3 tags, chapter markers and (optionally) cover art."""
    with tempfile.TemporaryDirectory() as d:
        meta = os.path.join(d, "meta.txt")
        write_ffmetadata(meta, tags, chapters)
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", in_wav, "-i", meta]
        if cover and os.path.exists(cover):
            cmd += ["-i", cover, "-map", "0:a", "-map", "2:v", "-c:v", "mjpeg", "-disposition:v", "attached_pic",
                    "-metadata:s:v", "title=Cover", "-metadata:s:v", "comment=Cover (front)"]
        else:
            cmd += ["-map", "0:a"]
        cmd += ["-map_metadata", "1", "-map_chapters", "1", "-c:a", "libmp3lame", "-b:a", bitrate,
                "-id3v2_version", "3", "-write_id3v1", "1", out_mp3]
        _run(cmd)


def tags_for(unit_title: str, book_title: str, author: str, part: int = 0, parts: int = 0, comment: str = "") -> dict:
    """ID3 tags: one album per book, one track per part."""
    return {
        "title": unit_title, "artist": author, "album_artist": author, "album": book_title,
        "track": f"{part}/{parts}" if part and parts else "", "genre": "Audiobook",
        "date": str(datetime.now().year), "comment": comment,
    }


def chapters_for(nodes: list, spans: dict[int, tuple[int, int]], total_ms: int, sheet: dict | None) -> list[tuple[int, int, str]]:
    """Chapter markers: one per scene (titled by its place) when there is a scene sheet, else one per chapter start."""
    marks: list[tuple[int, str]] = []
    if sheet and sheet.get("scenes"):
        for s in sheet["scenes"]:
            first = next((n for n in range(s["start"], s["end"] + 1) if n in spans), None)
            if first is None:
                continue
            place = (s.get("place") or "").strip()
            when = (s.get("time") or "").strip()
            title = (place[:1].upper() + place[1:]) if place else f"Scene {s.get('id', len(marks) + 1)}"
            if when and place:
                title += f", {when}"
            marks.append((spans[first][0], title))
    else:
        for n in nodes:
            if getattr(n, "is_chapter_start", False) and n.node_index in spans:
                marks.append((spans[n.node_index][0], f"Section {len(marks) + 1}"))
    if not marks:
        return []
    marks[0] = (0, marks[0][1])                    # the first chapter starts at the very beginning
    return [(start, marks[i + 1][0] if i + 1 < len(marks) else total_ms, title)
            for i, (start, title) in enumerate(marks)]
