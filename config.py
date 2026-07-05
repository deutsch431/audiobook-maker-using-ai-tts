import os
from pathlib import Path

# Paths
BASE_DIR = Path(__file__).resolve().parent
PROJECTS_DIR = BASE_DIR / "book_projects"

# Ensure root projects directory exists
PROJECTS_DIR.mkdir(parents=True, exist_ok=True)

# Load local .env file if it exists (dependency-free parsing)
env_path = BASE_DIR / ".env"
if env_path.exists():
    with open(env_path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                key, val = line.split('=', 1)
                os.environ[key.strip()] = val.strip().strip('"\'')

# API Keys
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# Voices definitions
EDGE_TTS_VOICES = [
    {"id": "en-US-AriaNeural", "name": "Aria (Female) - English (US)"},
    {"id": "en-US-GuyNeural", "name": "Guy (Male) - English (US)"},
    {"id": "en-US-AndrewNeural", "name": "Andrew (Male) - English (US)"},
    {"id": "en-US-EmmaNeural", "name": "Emma (Female) - English (US)"},
    {"id": "en-GB-SoniaNeural", "name": "Sonia (Female) - English (UK)"},
    {"id": "en-GB-RyanNeural", "name": "Ryan (Male) - English (UK)"},
    {"id": "es-ES-ElviraNeural", "name": "Elvira (Female) - Spanish (Spain)"},
    {"id": "es-ES-AlvaroNeural", "name": "Alvaro (Male) - Spanish (Spain)"},
    {"id": "fr-FR-DeniseNeural", "name": "Denise (Female) - French (France)"},
    {"id": "fr-FR-HenriNeural", "name": "Henri (Male) - French (France)"},
    {"id": "de-DE-KatjaNeural", "name": "Katja (Female) - German (Germany)"},
    {"id": "de-DE-ConradNeural", "name": "Conrad (Male) - German (Germany)"},
]

OPENAI_VOICES = [
    {"id": "alloy", "name": "Alloy (Neutral)"},
    {"id": "echo", "name": "Echo (Male)"},
    {"id": "fable", "name": "Fable (Neutral)"},
    {"id": "onyx", "name": "Onyx (Male)"},
    {"id": "nova", "name": "Nova (Female)"},
    {"id": "shimmer", "name": "Shimmer (Female)"},
]

ELEVENLABS_VOICES = [
    {"id": "21m00Tcm4TlvDq8ikWAM", "name": "Rachel (Female)"},
    {"id": "AZnzlk1XvdvUeBnXmlld", "name": "Domi (Female)"},
    {"id": "EXAVITQu4vr4xnSDxMaL", "name": "Bella (Female)"},
    {"id": "ErXwobaYiN019PkySvjV", "name": "Antoni (Male)"},
    {"id": "IKne3meq5aSn9XLyUdCD", "name": "Charlie (Male)"},
    {"id": "LcfcDJN38StjKZ8ZjcJ2", "name": "Daniel (Male)"},
    {"id": "pNInz6obpgfr9F9EOCrT", "name": "Adam (Male)"},
]

GEMINI_VOICES = [
    {"id": "Puck", "name": "Puck (Male - Energetic/Friendly)"},
    {"id": "Charon", "name": "Charon (Male - Calm/Narrator)"},
    {"id": "Kore", "name": "Kore (Female - Clear/Professional)"},
    {"id": "Fenrir", "name": "Fenrir (Male - Warm/Deep)"},
    {"id": "Aoede", "name": "Aoede (Female - Expressive)"},
]

def get_project_dirs(book_id: str) -> dict:
    """Helper to get directories for a book ID and ensure they exist."""
    book_dir = PROJECTS_DIR / book_id
    dirs = {
        "root": book_dir,
        "source": book_dir / "source",
        "text": book_dir / "text",
        "audio": book_dir / "audio",
        "chunks": book_dir / "audio" / "chunks",
        "final": book_dir / "audio" / "final",
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    return dirs
