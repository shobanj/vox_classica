import os
from typing import Optional
import imageio_ffmpeg
import pydub
from pydub import AudioSegment

pydub.AudioSegment.converter = imageio_ffmpeg.get_ffmpeg_exe()


class DuckingEngine:
    """
    Overlays voice dialogue tracks with background music or ambience,
    automatically lowering the music volume (ducking) when voices are speaking.
    """

    def __init__(self, ducking_db: float = -14.0, fade_duration_ms: int = 400):
        self.ducking_db = ducking_db          # How much to attenuate music during speech (e.g. -14dB)
        self.fade_duration_ms = fade_duration_ms

    def apply_ducking(
        self,
        voice_audio: AudioSegment,
        music_audio: AudioSegment,
        base_music_db: float = -8.0,
    ) -> AudioSegment:
        """
        Ducks the music under voice audio and returns the mixed AudioSegment.
        Loops music if it is shorter than voice audio.
        """
        voice_len = len(voice_audio)

        # Loop background music if shorter than the speech track
        if len(music_audio) < voice_len:
            repeat_count = (voice_len // len(music_audio)) + 1
            music_audio = music_audio * repeat_count

        # Trim music to match voice length
        music_audio = music_audio[:voice_len]

        # Apply base volume adjustment to music
        music_audio = music_audio + base_music_db

        # Apply ducking attenuation during voice
        ducked_music = music_audio + self.ducking_db

        # Smooth fade in and fade out on the music track
        if len(ducked_music) > self.fade_duration_ms * 2:
            ducked_music = ducked_music.fade_in(self.fade_duration_ms).fade_out(self.fade_duration_ms)

        # Overlay voice on top of ducked music
        return ducked_music.overlay(voice_audio)
