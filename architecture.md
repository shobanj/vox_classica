# ARCHITECTURE.md: Automated Multi-Speaker Audio Drama Engine

## 1. Project Overview & Scope
This project is an automated CLI and execution pipeline that ingests raw public domain books (e.g., Project Gutenberg `.txt` files), cleans and normalizes the text, extracts character demographics and voice profiles, converts chapters into structured script dialogue nodes, and renders full-cast dramatized audio using local open-source models and processing libraries.

---

## 2. Tech Stack & Environment
* **Primary Language:** Python 3.11+
* **LLM Engine:** Local Ollama / vLLM API running `qwen2.5:14b` or `llama3.3:70b`
* **Text Preprocessing:** `re` (regex), `pydantic` (schema validation), `rich` (CLI tracking)
* **Audio Processing:** `pydub`, `scipy`, `numpy`, `ffmpeg-python`
* **Local TTS Engines (Modular Drivers):** `IndexTTS-2` / `Fish Speech` / `CosyVoice 2` (or API fallback)
* **Storage Format:** Line-delimited JSON (`JSONL`) for intermediate data pipeline states

---

## 3. Directory & Folder Structure

```text
audio_drama_engine/
├── ARCHITECTURE.md            # System specification (This file)
├── requirements.txt           # Python dependencies
├── config.yaml                # Global pipeline parameters & paths
├── main.py                    # Pipeline orchestration CLI entry point
├── src/
│   ├── __init__.py
│   ├── scrubbers/
│   │   ├── __init__.py
│   │   └── text_scrubber.py   # Gutenberg & noise stripping
│   ├── extractors/
│   │   ├── __init__.py
│   │   ├── character_extractor.py # 2-Pass character profiling
│   │   ├── script_parser.py       # Chapter to speaker-tagged JSONL
│   │   └── script_enricher.py     # Phase 3.5: Emotion & prosody acoustic tagger
│   ├── audio/
│   │   ├── __init__.py
│   │   ├── tts_driver.py          # Abstract TTS wrapper
│   │   ├── ducking_engine.py      # Audio mixing & volume ducking
│   │   └── stitcher.py            # Segment concatenator & M4B builder
│   └── models/
│       ├── __init__.py
│       └── schemas.py             # Pydantic data models
└── data/
    ├── raw/                       # Source book .txt files
    ├── cleaned/                   # Scrubbed book text
    ├── profiles/                  # Extracted character JSONL files
    ├── scripts/                   # Parsed chapter dialogue JSONL files
    └── output/                    # Final WAV / M4B audio deliverables