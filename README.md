# Audiobook Creator

A modern, local web application to convert PDFs and plain text files into structured audiobooks. It extracts and segments your text chapter-by-chapter and sentence-by-sentence, and utilizes powerful Text-to-Speech (TTS) models to generate high-quality audio files.

## Features

- **Multi-format Support**: Upload `.pdf` or `.txt` files.
- **Smart Text Segmentation**: Automatically segments book content into chapters and manageable sentence groups.
- **Multiple TTS Providers**:
  - **Google Gemini**: Uses the Gemini multimodal text-to-speech API (via `gemini-3.1-flash-tts-preview`).
  - **Edge-TTS**: Uses Microsoft Edge's free high-quality neural voice service.
  - **SAPI5 (Windows Fallback)**: Native offline Windows TTS.
- **Background Processing**: Heavy text parsing and sequential voice synthesis are handled using a background queue to ensure smooth UX.
- **Lossless Audio Concatenation**: Combines temporary audio chunks using FFmpeg (or a built-in wave joiner if FFmpeg is not installed).
- **Responsive Single Page App UI**: Interactive dashboard to view progress, adjust configurations, preview voices, and stream/download final audio files.

---

## Prerequisites

- **Python**: version 3.10 or higher.
- **FFmpeg** (Recommended): Required for high-quality audio merging and format conversions. Make sure it is installed and added to your system `PATH`.

---

## Installation

1. Clone or download this repository.
2. Install the required dependencies:
   ```bash
   pip install fastapi uvicorn httpx pypdf edge-tts aiolimiter pywin32 python-multipart
   ```

---

## Configuration

The application reads API keys from system environment variables or a local `.env` file.

1. Copy `.env.example` to `.env`:
   ```bash
   copy .env.example .env
   ```
2. Open `.env` and set your API keys:
   ```env
   GEMINI_API_KEY=your_gemini_api_key_here
   ```
   *(Note: API keys are securely read from the environment and are never stored in the database or sent over web UI requests).*

---

## Running the Application

### On Windows:
Double-click the `run.bat` file in the project folder. This will:
1. Open your web browser at `http://127.0.0.1:8000`.
2. Start the FastAPI backend server.

### Manual Command:
Alternatively, launch the server using your terminal:
```bash
python -m uvicorn main:app --reload
```
And navigate to `http://127.0.0.1:8000` in your browser.

---

## Project Structure

- `main.py`: FastAPI server configuration and REST API endpoints.
- `database.py`: SQLite database helper methods, tables initialization, and schema migrations.
- `worker.py`: Background worker loop processing synthesis and concatenation tasks.
- `config.py`: Application paths, local environment parsing, and voice configurations.
- `services/`:
  - `text_processing.py`: Parsing and regex chapter/sentence segmenter.
  - `tts_client.py`: Multi-provider TTS connector and rate-limiter.
  - `audio_manager.py`: WAV audio files operations and FFmpeg integrations.
- `static/`: Frontend dashboard UI (HTML, CSS, JS).
- `tests/`: Automated unit and integration tests.
