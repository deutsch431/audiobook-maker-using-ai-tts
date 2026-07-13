import os
from pathlib import Path

# Paths
BASE_DIR = Path(__file__).resolve().parent
if os.environ.get("TESTING") == "True":
    PROJECTS_DIR = BASE_DIR / "book_projects_test"
else:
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
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

GEMINI_VOICES = [
    {"id": "Puck", "name": "Puck (Male - Energetic/Friendly)"},
    {"id": "Charon", "name": "Charon (Male - Calm/Narrator)"},
    {"id": "Kore", "name": "Kore (Female - Clear/Professional)"},
    {"id": "Fenrir", "name": "Fenrir (Male - Warm/Deep)"},
    {"id": "Aoede", "name": "Aoede (Female - Expressive)"},
]

EDGE_TTS_VOICES = [
    {"id": "en-US-AriaNeural", "name": "Aria (Female - US)"},
    {"id": "en-US-GuyNeural", "name": "Guy (Male - US)"},
    {"id": "en-US-JennyNeural", "name": "Jenny (Female - US)"},
    {"id": "en-GB-SoniaNeural", "name": "Sonia (Female - UK)"},
    {"id": "en-GB-RyanNeural", "name": "Ryan (Male - UK)"},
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
