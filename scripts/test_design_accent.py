"""A/B test ways of getting a South Indian accent out of ElevenLabs Voice Design.

For each character it writes the first preview of each variant to data/auditions/accent_test/ so they can be
compared by ear (these are the designed voices themselves, before Fish clones them):

  A_baseline   current description, model v2, default guidance
  B_tamil_v2   explicit "native Tamil speaker" wording, v2, high guidance
  C_tamil_v3   same wording on the v3 design model, high guidance
  D_ref_v3     v3 + a real Indian reference clip from the Common Voice library steering the accent

    uv run python scripts/test_design_accent.py the_scandal CHARACTER_1,CHARACTER_3
"""
import base64
import json
import os
import subprocess
import sys

import httpx
import imageio_ffmpeg

sys.path.insert(0, os.getcwd())
from dotenv import load_dotenv

load_dotenv(".env")
from src.models.schemas import Character
from src.audio.voice_designer import describe

story = sys.argv[1] if len(sys.argv) > 1 else "the_scandal"
tags = (sys.argv[2] if len(sys.argv) > 2 else "CHARACTER_1,CHARACTER_3").split(",")
key = os.environ["ELEVENLABS_API_KEY"]
ff = imageio_ffmpeg.get_ffmpeg_exe()
out = "data/auditions/accent_test"
os.makedirs(out, exist_ok=True)
chars = {c.tag: c for c in (Character(**json.loads(l)) for l in open(f"data/profiles/{story}.jsonl", encoding="utf-8"))}


def tamil_description(c: Character) -> str:
    base = describe(c, "")
    # swap the generic accent clause for an explicit regional one, with the native-language framing the guide suggests
    lead = base.split(".")[0]
    return ("Native Tamil speaker from Chennai, speaking English with a thick South Indian (Tamil) accent. " + lead +
            ". " + ". ".join(base.split(".")[1:]).strip())


def design(desc, model, guidance, ref=None, strength=None):
    body = {"voice_description": desc[:1000], "auto_generate_text": True, "model_id": model, "guidance_scale": guidance,
            "seed": 4242}
    if ref:
        body["reference_audio_base64"] = base64.b64encode(open(ref, "rb").read()).decode()
        body["prompt_strength"] = strength
    r = httpx.post("https://api.elevenlabs.io/v1/text-to-voice/design", headers={"xi-api-key": key}, json=body, timeout=240)
    if r.status_code != 200:
        print("   failed:", r.status_code, r.text[:200])
        return None
    return r.json()


def save(data, path):
    mp3 = path[:-4] + ".mp3"
    open(mp3, "wb").write(base64.b64decode(data["previews"][0]["audio_base_64"]))
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", mp3, "-af", "loudnorm=I=-23:TP=-2:LRA=11", "-ar", "24000",
                    "-ac", "1", path], check=True)
    os.remove(mp3)


for tag in tags:
    c = chars[tag]
    ref = c.base_voice_profile.reference_audio_path
    acc = c.base_voice_profile.accent or "indian_english"
    plain, tamil = describe(c, acc), tamil_description(c)
    print(f"\n{tag} {c.canonical_name}\n  A: {plain}\n  B/C/D: {tamil}")
    variants = [
        ("A_baseline", plain, "eleven_multilingual_ttv_v2", 5, None, None),
        ("B_tamil_v2", tamil, "eleven_multilingual_ttv_v2", 25, None, None),
        ("C_tamil_v3", tamil, "eleven_ttv_v3", 25, None, None),
        ("D_ref_v3", tamil, "eleven_ttv_v3", 25, ref if ref and os.path.exists(ref) else None, 0.4),
    ]
    for name, desc, model, g, r, strength in variants:
        if name.startswith("D") and not r:
            print("  D skipped (no reference clip)")
            continue
        data = design(desc, model, g, r, strength)
        if data:
            path = f"{out}/{tag}_{c.canonical_name.replace(' ', '_')}_{name}.wav"
            save(data, path)
            print(f"  wrote {path}  | sample: {data.get('text', '')[:70]}")
