import os
import msgpack
import httpx
from dotenv import load_dotenv

load_dotenv()

api_key = os.getenv("FISH_AUDIO_API_KEY")
model_name = os.getenv("FISH_AUDIO_MODEL", "s2.1-pro-free")

with open("data/auditions/della_parler_sample.wav", "rb") as f:
    sample_bytes = f.read()

reference_transcript = (
    "Jim, darling, don't look at me that way! I had my hair cut off and sold "
    "because I couldn't have lived through Christmas without giving you a present."
)

target_dialogue = (
    "Maybe the hairs on my head were numbered, but nobody could ever count my love for you."
)

payload = {
    "text": target_dialogue,
    "references": [
        {
            "audio": sample_bytes,
            "text": reference_transcript,
        }
    ],
    "format": "mp3",
}

packed = msgpack.packb(payload)
headers = {
    "Authorization": f"Bearer {api_key}",
    "Content-Type": "application/msgpack",
    "model": model_name,
}

print(f"Calling Fish Audio with reference sample ({len(sample_bytes)} bytes)...")
with httpx.Client(timeout=60.0) as client:
    resp = client.post("https://api.fish.audio/v1/tts", content=packed, headers=headers)
    print(f"Status: {resp.status_code}")
    if resp.status_code == 200:
        output_file = "data/auditions/della_fish_cloned_from_parler.mp3"
        with open(output_file, "wb") as f:
            f.write(resp.content)
        print(f"Success! Generated cloned dialogue: {output_file} ({len(resp.content)} bytes)")
    else:
        print(f"Error {resp.status_code}: {resp.text}")
