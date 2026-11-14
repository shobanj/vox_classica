"""
Does Fish emotion tagging change delivery when the reference clip is flat read speech?
Renders the same lines with different tags using one character's reference clip and writes wavs to
data/auditions/emotion_test/, plus rough pitch/loudness variation numbers.

Usage: uv run python scripts/test_emotion.py [STORY] [TAG]   (defaults: the_retreat CHARACTER_1)
"""
import io, json, os, sys
import httpx, msgpack, numpy as np, soundfile as sf
from dotenv import load_dotenv

load_dotenv(".env")
story = sys.argv[1] if len(sys.argv) > 1 else "the_retreat"
tag = sys.argv[2] if len(sys.argv) > 2 else "CHARACTER_1"
key = os.getenv("FISH_AUDIO_API_KEY")
model = os.getenv("FISH_AUDIO_MODEL", "s2.1-pro-free")
speed = float(os.getenv("FISH_SPEED", "0.94"))

char = next(json.loads(l) for l in open(f"data/profiles/{story}.jsonl", encoding="utf-8") if json.loads(l)["tag"] == tag)
vp = char["base_voice_profile"]
ref = open(vp["reference_audio_path"], "rb").read()
ref_text = vp["seed_dialogue"]
print(f"{char['canonical_name']} - reference {vp['reference_audio_path']}")

LINE = "I can't believe you did this to me after everything I have done for this family."
CASES = {
    "plain": LINE,
    "angry": "[angry] " + LINE,
    "sad": "[sad] " + LINE,
    "tearful": "[sobbing] [sad] " + LINE,
    "whispering": "[whispering] " + LINE,
    "happy": "[happy] " + LINE.replace("I can't believe you did this to me", "I can't believe you did this for me"),
}
out_dir = "data/auditions/emotion_test"
os.makedirs(out_dir, exist_ok=True)


def f0_stats(x, sr):
    """Rough pitch (Hz) per voiced frame by autocorrelation -> (mean, std in semitones)."""
    x = x if x.ndim == 1 else x.mean(axis=1)
    fl, hop = int(0.04 * sr), int(0.01 * sr)
    f0 = []
    for i in range(0, len(x) - fl, hop):
        fr = x[i:i + fl] - x[i:i + fl].mean()
        if np.sqrt(np.mean(fr ** 2)) < 0.01:
            continue
        ac = np.correlate(fr, fr, "full")[fl - 1:]
        lo, hi = int(sr / 400), int(sr / 70)
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] > 0.4 * ac[0]:
            f0.append(sr / k)
    if len(f0) < 5:
        return 0.0, 0.0
    st = 12 * np.log2(np.array(f0) / np.median(f0))
    return float(np.median(f0)), float(np.std(st))


print(f"{'case':11} {'secs':>5} {'pitch Hz':>9} {'pitch var (st)':>15} {'loud var (dB)':>14}")
for name, text in CASES.items():
    payload = {"text": text, "references": [{"audio": ref, "text": ref_text}], "format": "wav",
               "prosody": {"speed": speed}}
    r = httpx.post("https://api.fish.audio/v1/tts", content=msgpack.packb(payload), timeout=120,
                   headers={"Authorization": f"Bearer {key}", "Content-Type": "application/msgpack", "model": model})
    if r.status_code != 200:
        print(f"{name:11} ERROR {r.status_code} {r.text[:120]}")
        continue
    path = os.path.join(out_dir, f"{tag.lower()}_{name}.wav")
    open(path, "wb").write(r.content)
    x, sr = sf.read(io.BytesIO(r.content), dtype="float32")
    m = x if x.ndim == 1 else x.mean(axis=1)
    fr = [20 * np.log10(np.sqrt(np.mean(m[i:i + 2400] ** 2)) + 1e-9) for i in range(0, len(m) - 2400, 2400)]
    fr = [v for v in fr if v > -45]
    hz, st = f0_stats(m, sr)
    print(f"{name:11} {len(m) / sr:5.1f} {hz:9.0f} {st:15.2f} {np.std(fr):14.2f}")
print("wavs in", out_dir)
