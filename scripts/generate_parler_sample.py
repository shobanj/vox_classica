import os
import sys
import time
import torch
import soundfile as sf
from parler_tts import ParlerTTSForConditionalGeneration
from transformers import AutoTokenizer

def main():
    os.makedirs("data/auditions", exist_ok=True)
    output_path = "data/auditions/della_parler_sample.wav"

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    print(f"Using device: {device}")

    model_name = "parler-tts/parler-tts-mini-v1"
    print(f"Loading {model_name}...")
    t0 = time.time()
    model = ParlerTTSForConditionalGeneration.from_pretrained(model_name).to(device)
    tokenizer = AutoTokenizer.from_pretrained(model_name)
    print(f"Model loaded in {time.time() - t0:.2f}s")

    # Della's voice description tailored for Parler-TTS
    voice_description = (
        "A youthful female speaker speaks in an earnest, emotional, slightly breathy tone "
        "with a gentle American accent. The recording is high quality and very clean in a quiet room."
    )

    # Della's signature line from The Gift of the Magi
    dialogue_text = (
        "Jim, darling, don't look at me that way! I had my hair cut off and sold "
        "because I couldn't have lived through Christmas without giving you a present."
    )

    print(f"\nDescription: {voice_description}")
    print(f"Dialogue text: {dialogue_text}")
    print("\nSynthesizing voice sample...")

    t1 = time.time()
    input_ids = tokenizer(voice_description, return_tensors="pt").input_ids.to(device)
    prompt_input_ids = tokenizer(dialogue_text, return_tensors="pt").input_ids.to(device)

    with torch.no_grad():
        generation = model.generate(
            input_ids=input_ids,
            prompt_input_ids=prompt_input_ids,
            do_sample=True,
            temperature=1.0,
        )

    audio_arr = generation.cpu().numpy().squeeze()
    sf.write(output_path, audio_arr, model.config.sampling_rate)
    duration = len(audio_arr) / model.config.sampling_rate

    print(f"Done in {time.time() - t1:.2f}s!")
    print(f"Generated {duration:.2f}s audio sample -> {output_path}")

if __name__ == "__main__":
    main()
