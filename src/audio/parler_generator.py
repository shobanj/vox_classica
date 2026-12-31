import os
import time
from typing import Optional, Callable
import soundfile as sf
from rich.console import Console
from src.paths import DATA
from src.models.schemas import Character

console = Console()


class ParlerVoiceGenerator:
    """
    Synthesizes custom reference seed voice audio files locally using Parler-TTS.
    Generated seed audio is used for zero-shot character voice cloning in Fish Audio.
    """

    def __init__(self, model_name: str = "parler-tts/parler-tts-mini-v1", device: Optional[str] = None):
        self.model_name = model_name
        self._device = device
        self._model = None
        self._tokenizer = None

    def _ensure_loaded(self):
        """Lazy load the Parler-TTS model into memory."""
        if self._model is not None:
            return

        import torch
        from parler_tts import ParlerTTSForConditionalGeneration
        from transformers import AutoTokenizer

        if self._device is None:
            self._device = "cuda:0" if torch.cuda.is_available() else "cpu"

        console.print(f"  [dim]Loading Parler-TTS model ({self.model_name}) on {self._device}...[/dim]")
        t0 = time.time()
        self._model = ParlerTTSForConditionalGeneration.from_pretrained(self.model_name).to(self._device)
        self._tokenizer = AutoTokenizer.from_pretrained(self.model_name)
        console.print(f"  [dim]Parler-TTS model loaded in {time.time() - t0:.2f}s.[/dim]")

    def generate_seed_audio(self, description: str, text: str, output_path: str) -> float:
        """
        Synthesizes a short reference audio file from a voice description and sample text.
        Returns the duration of the audio in seconds.
        """
        import torch

        self._ensure_loaded()
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

        input_ids = self._tokenizer(description, return_tensors="pt").input_ids.to(self._device)
        prompt_input_ids = self._tokenizer(text, return_tensors="pt").input_ids.to(self._device)

        with torch.no_grad():
            generation = self._model.generate(
                input_ids=input_ids,
                prompt_input_ids=prompt_input_ids,
                do_sample=True,
                temperature=1.0,
            )

        audio_arr = generation.cpu().numpy().squeeze()
        sample_rate = self._model.config.sampling_rate
        sf.write(output_path, audio_arr, sample_rate)
        duration = len(audio_arr) / sample_rate
        return duration

    def generate_cast_seeds(
        self,
        characters: list[Character],
        story_name: str,
        output_dir: str = f"{DATA}/references",
        progress_callback: Optional[Callable[[str, int, int], None]] = None,
        force: bool = False,
    ) -> list[Character]:
        """
        Generates reference seed audio for every character in the cast.
        Updates each character's reference_audio_path in-place.
        """
        ref_dir = os.path.join(output_dir, story_name)
        os.makedirs(ref_dir, exist_ok=True)
        total = len(characters)

        for idx, char in enumerate(characters, 1):
            vp = char.base_voice_profile
            ref_path = os.path.join(ref_dir, f"{char.tag.lower()}.wav")

            # Fallback prompt descriptions if LLM did not provide one
            description = vp.parler_description
            if not description:
                gender = vp.gender if vp.gender in ("male", "female") else "male"
                tone = vp.temperament or "calm"
                accent = vp.accent or "American neutral"
                description = (
                    f"A {gender} speaker with a {tone} tone and {accent} accent speaks clearly. "
                    "The recording is high quality and very clean in a quiet room."
                )
                vp.parler_description = description

            # Fallback seed text
            text = vp.seed_dialogue
            if not text:
                if char.is_narrator:
                    text = f"Once upon a time in the tale of {story_name.replace('_', ' ').title()}."
                else:
                    text = f"Hello, my name is {char.canonical_name}, and this is how I speak."
                vp.seed_dialogue = text

            # Check if reference file already exists and is non-empty
            if not force and os.path.exists(ref_path) and os.path.getsize(ref_path) > 0:
                vp.reference_audio_path = ref_path
                if progress_callback:
                    progress_callback(
                        f"Skipped {char.canonical_name} (seed exists)", idx, total
                    )
                continue

            if progress_callback:
                progress_callback(
                    f"Generating seed voice for {char.canonical_name} ({idx}/{total})...", idx, total
                )

            duration = self.generate_seed_audio(description, text, ref_path)
            vp.reference_audio_path = ref_path
            console.print(
                f"  [green]Generated seed voice for[/green] [bold]{char.canonical_name}[/bold] "
                f"({duration:.1f}s) -> [dim]{ref_path}[/dim]"
            )

        return characters
