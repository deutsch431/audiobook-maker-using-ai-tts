import os
import re
import json
import shutil
import logging
import datetime
import traceback
import unicodedata
import asyncio
from pathlib import Path
from typing import Optional
from contextlib import asynccontextmanager
from fastapi import FastAPI, UploadFile, File, BackgroundTasks, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import config
import database
import worker
from services import text_processing, tts_client, audio_manager

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("main")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    import sys
    if sys.platform == 'win32':
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            hStdIn = kernel32.GetStdHandle(-10) # STD_INPUT_HANDLE = -10
            if hStdIn:
                mode = ctypes.c_ulong()
                if kernel32.GetConsoleMode(hStdIn, ctypes.byref(mode)):
                    new_mode = (mode.value & ~0x0040) | 0x0080
                    kernel32.SetConsoleMode(hStdIn, new_mode)
                    logger.info("Disabled Windows Console QuickEdit Mode to prevent freeze on mouse click.")
        except Exception as e:
            logger.warning(f"Failed to disable QuickEdit Mode: {e}")

    logger.info("Initializing database...")
    database.init_db()
    database.db_reset_stuck_books()
    
    logger.info("Starting background queue worker...")
    loop = asyncio.get_running_loop()
    worker.start_worker(loop)
    
    logger.info("Application startup complete.")
    yield
    # Shutdown
    logger.info("Stopping background queue worker...")
    await worker.stop_worker()
    logger.info("Application shutdown complete.")

app = FastAPI(title="Audiobook Creator API", lifespan=lifespan)

def get_audio_ext(provider: str) -> str:
    return "wav" if provider == "gemini" else "mp3"

# Allow CORS for development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Disable browser caching of static files during development
@app.middleware("http")
async def add_no_cache_headers(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

# Models
class ConfigModel(BaseModel):
    chunk_size: int
    provider: str
    voice: str
    chunk_word_limit: Optional[int] = 150

def slugify(value: str) -> str:
    """Convert string to a clean URL-friendly/filename-friendly identifier."""
    value = unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode('ascii')
    value = re.sub(r'[^\w\s-]', '', value).strip().lower()
    return re.sub(r'[-\s]+', '_', value)

# REST Endpoints

@app.get("/api/voices")
def get_voices():
    """Return lists of available voices and environment variables configuration status."""
    return {
        "gemini": config.GEMINI_VOICES,
        "edge-tts": config.EDGE_TTS_VOICES,
        "keys_configured": {
            "gemini": bool(config.GEMINI_API_KEY),
            "edge-tts": True
        }
    }

@app.get("/api/books")
def list_books():
    """List all book projects in the database."""
    books = database.db_list_books()
    for b in books:
        b["is_running"] = (b["status"] in ("processing", "merging"))
    return books

@app.post("/api/upload")
async def upload_book(file: UploadFile = File(...)):
    """Upload a text/PDF file, extract and segment it, and initialize metadata in DB."""
    filename = file.filename
    if not filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
        
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    clean_name = Path(filename).stem
    book_id = f"{slugify(clean_name)}_{timestamp}"
    
    dirs = config.get_project_dirs(book_id)
    source_path = dirs["source"] / filename
    
    try:
        with open(source_path, "wb") as f:
            shutil.copyfileobj(file.file, f)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save uploaded file: {e}")
        
    try:
        # Offload heavy parsing to thread pool to prevent blocking the Event Loop
        stats = await asyncio.to_thread(
            text_processing.process_book_file,
            source_path,
            dirs["text"] / "sentences.json"
        )
    except Exception as e:
        logger.error(f"Failed to process book file: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=400, detail=f"Failed to process text layout: {e}")
        
    try:
        with open(dirs["text"] / "sentences.json", 'r', encoding='utf-8') as f:
            sentences_data = json.load(f)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load processed sentences: {e}")
        
    # Store meta in DB
    created_at = datetime.datetime.now().isoformat()
    database.db_create_book(book_id, clean_name, filename, created_at)
    database.db_insert_sentences(book_id, sentences_data)
    
    full_book = database.db_get_book_full(book_id)
    full_book["is_running"] = False
    return full_book

@app.get("/api/books/{book_id}")
def get_book_details(book_id: str):
    """Retrieve metadata details and chunks status for a single book from DB."""
    book = database.db_get_book_full(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="Book project not found")
    book["is_running"] = (book["status"] in ("processing", "merging"))
    return book

@app.post("/api/books/{book_id}/configure")
def configure_book(book_id: str, cfg: ConfigModel):
    """Set voice, provider, api keys, and group sentences into chunks in DB."""
    book = database.db_get_book(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="Book project not found")
        
    updated_book = database.db_update_book_config(
        book_id=book_id,
        chunk_size=cfg.chunk_size,
        provider=cfg.provider,
        voice=cfg.voice,
        chunk_word_limit=cfg.chunk_word_limit
    )
    
    # Clean existing physical chunk files on disk
    dirs = config.get_project_dirs(book_id)
    if dirs["chunks"].exists():
        for f in dirs["chunks"].iterdir():
            if f.is_file():
                try:
                    f.unlink()
                except Exception:
                    pass
                    
    updated_book["is_running"] = False
    return updated_book

@app.post("/api/books/{book_id}/preview")
async def generate_preview(book_id: str):
    """Generate audio preview for the first few sentences using active configuration in DB."""
    book = database.db_get_book_full(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="Book project not found")
        
    sentences = database.db_get_book_sentences(book_id)
    if not sentences:
        raise HTTPException(status_code=400, detail="Book contains no sentences")
        
    preview_sentences = [s["text"] for s in sentences[:2]]
    preview_text = " ".join(preview_sentences)
    
    provider = book["config"]["provider"]
    voice = book["config"]["voice"]
    if provider == "gemini":
        api_key = config.GEMINI_API_KEY
    else:
        api_key = ""
        
    ext = get_audio_ext(provider)
    dirs = config.get_project_dirs(book_id)
    preview_file = dirs["audio"] / f"preview.{ext}"
    
    try:
        await tts_client.call_tts_with_retry(
            provider=provider,
            text=preview_text,
            voice=voice,
            api_key=api_key,
            output_path=preview_file,
            max_retries=2
        )
        return {"url": f"/api/books/{book_id}/audio/preview?t={datetime.datetime.now().timestamp()}"}
    except Exception as e:
        logger.error(f"Preview generation failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/books/{book_id}/audio/preview")
def get_preview_audio(book_id: str):
    """Stream preview audio file."""
    dirs = config.get_project_dirs(book_id)
    mp3_file = dirs["audio"] / "preview.mp3"
    ogg_file = dirs["audio"] / "preview.ogg"
    wav_file = dirs["audio"] / "preview.wav"
    
    if wav_file.exists():
        return FileResponse(str(wav_file), media_type="audio/wav")
    elif ogg_file.exists():
        return FileResponse(str(ogg_file), media_type="audio/ogg")
    elif mp3_file.exists():
        return FileResponse(str(mp3_file), media_type="audio/mpeg")
    else:
        raise HTTPException(status_code=404, detail="Audio preview not found")

@app.get("/api/books/{book_id}/audio/chunks/{chunk_id}")
def get_chunk_audio(book_id: str, chunk_id: str):
    """Stream generated chunk audio file."""
    dirs = config.get_project_dirs(book_id)
    mp3_file = dirs["chunks"] / f"{chunk_id}.mp3"
    ogg_file = dirs["chunks"] / f"{chunk_id}.ogg"
    wav_file = dirs["chunks"] / f"{chunk_id}.wav"
    
    if wav_file.exists():
        return FileResponse(str(wav_file), media_type="audio/wav")
    elif ogg_file.exists():
        return FileResponse(str(ogg_file), media_type="audio/ogg")
    elif mp3_file.exists():
        return FileResponse(str(mp3_file), media_type="audio/mpeg")
    else:
        raise HTTPException(status_code=404, detail="Chunk audio not found")

@app.post("/api/books/{book_id}/generate")
def start_generation(book_id: str):
    """Enqueues synthesis task in DB queue."""
    book = database.db_get_book(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="Book project not found")
        
    # Check if task is already running or pending in DB queue
    active_task = database.db_get_active_task_for_book(book_id, "synthesis")
    if active_task or book["status"] in ("processing", "merging"):
        return {"status": "already_running"}
        
    # Reset status to pending so it gets queued
    database.db_update_book_status(book_id, "pending")
    database.db_enqueue_task(book_id, "synthesis")
    return {"status": "started"}

@app.post("/api/books/{book_id}/pause")
def pause_generation(book_id: str):
    """Pause generation execution by setting status to paused in DB."""
    book = database.db_get_book(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="Book project not found")
        
    if book["status"] in ("processing", "pending"):
        database.db_update_book_status(book_id, "paused")
        return {"status": "pausing"}
    return {"status": "not_running"}

@app.post("/api/books/{book_id}/generate/chunk/{chunk_id}")
async def generate_single_chunk(book_id: str, chunk_id: str):
    """Manually regenerate/generate a specific chunk."""
    book = database.db_get_book_full(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="Book project not found")
        
    chunk = next((c for c in book["chunks"] if c["chunk_id"] == chunk_id), None)
    if not chunk:
        raise HTTPException(status_code=404, detail="Chunk metadata not found")
        
    sentences = database.db_get_book_sentences(book_id)
    
    provider = book["config"]["provider"]
    voice = book["config"]["voice"]
    
    if provider == "gemini":
        api_key = config.GEMINI_API_KEY
    else:
        api_key = ""
        
    ext = get_audio_ext(provider)
    dirs = config.get_project_dirs(book_id)
    chunk_file = dirs["chunks"] / f"{chunk_id}.{ext}"
    
    database.db_update_chunk_status(book_id, chunk_id, "generating")
    
    try:
        start_idx = chunk["start_index"]
        end_idx = chunk["end_index"]
        chunk_sentences = [s["text"] for s in sentences[start_idx : end_idx + 1]]
        chunk_text = " ".join(chunk_sentences)
        
        await tts_client.call_tts_with_retry(
            provider=provider,
            text=chunk_text,
            voice=voice,
            api_key=api_key,
            output_path=chunk_file
        )
        database.db_update_chunk_status(book_id, chunk_id, "done")
        
        # Check if all chunks are done to update overall status
        final_book = database.db_get_book_full(book_id)
        all_done = all(c["status"] == "done" for c in final_book["chunks"])
        if all_done:
            database.db_update_book_status(book_id, "ready_to_concat")
            
        return database.db_get_chunk(book_id, chunk_id)
    except Exception as e:
        logger.error(f"Single chunk generation failed: {e}")
        database.db_update_chunk_status(book_id, chunk_id, "failed", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/books/{book_id}/concatenate")
def concatenate_audio(book_id: str):
    """Enqueue audiobook concatenation task, returning immediately to prevent browser timeouts."""
    book = database.db_get_book_full(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="Book project not found")
        
    # Check that all chunks are done
    undone = [c["chunk_id"] for c in book["chunks"] if c["status"] != "done"]
    if undone:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot concatenate. Chunks not completed: {', '.join(undone)}"
        )
        
    # Check if task is already running or pending in DB queue
    active_task = database.db_get_active_task_for_book(book_id, "concatenation")
    if active_task or book["status"] == "merging":
        return {"status": "already_running"}
        
    # Reset status to pending so it gets queued
    database.db_update_book_status(book_id, "pending")
    database.db_enqueue_task(book_id, "concatenation")
    return {"status": "started"}

@app.get("/api/books/{book_id}/audio/final")
def get_final_audio(book_id: str):
    """Stream/download final integrated audiobook."""
    dirs = config.get_project_dirs(book_id)
    mp3_file = dirs["final"] / "book_full.mp3"
    ogg_file = dirs["final"] / "book_full.ogg"
    wav_file = dirs["final"] / "book_full.wav"
    
    if ogg_file.exists():
        return FileResponse(str(ogg_file), media_type="audio/ogg", filename=f"{book_id}_full.ogg")
    elif mp3_file.exists():
        return FileResponse(str(mp3_file), media_type="audio/mpeg", filename=f"{book_id}_full.mp3")
    elif wav_file.exists():
        return FileResponse(str(wav_file), media_type="audio/wav", filename=f"{book_id}_full.wav")
    else:
        raise HTTPException(status_code=404, detail="Final audiobook output file not found")

@app.get("/api/system/status")
def get_system_status():
    """Check system requirements (like FFmpeg availability)."""
    return {
        "ffmpeg_available": audio_manager.is_ffmpeg_available()
    }

# Serve UI from static folder
app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/")
def read_root():
    return FileResponse("static/index.html")
