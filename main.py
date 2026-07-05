import os
import re
import json
import shutil
import logging
import datetime
import traceback
import unicodedata
from pathlib import Path
from typing import Optional, Set
from fastapi import FastAPI, UploadFile, File, Form, BackgroundTasks, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import config
from services import text_processing, tts_client, audio_manager

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("main")

app = FastAPI(title="Audiobook Creator API")

def get_audio_ext(provider: str) -> str:
    return "ogg" if provider == "gemini" else "mp3"

# Allow CORS for development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Active states tracking
running_books: Set[str] = set()
paused_books: Set[str] = set()

# Models
class ConfigModel(BaseModel):
    chunk_size: int
    provider: str
    voice: str
    openai_key: Optional[str] = ""
    elevenlabs_key: Optional[str] = ""
    gemini_key: Optional[str] = ""

def save_json(path: Path, data: dict):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def slugify(value: str) -> str:
    """Convert string to a clean URL-friendly/filename-friendly identifier."""
    value = unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode('ascii')
    value = re.sub(r'[^\w\s-]', '', value).strip().lower()
    return re.sub(r'[-\s]+', '_', value)

async def run_generation_task(book_id: str):
    logger.info(f"Starting background generation task for book: {book_id}")
    running_books.add(book_id)
    if book_id in paused_books:
        paused_books.remove(book_id)
        
    try:
        dirs = config.get_project_dirs(book_id)
        meta_path = dirs["root"] / "meta.json"
        
        # Read sentences
        with open(dirs["text"] / "sentences.json", 'r', encoding='utf-8') as f:
            sentences = json.load(f)
            
        # Read meta
        with open(meta_path, 'r', encoding='utf-8') as f:
            meta = json.load(f)
            
        provider = meta["config"]["provider"]
        voice = meta["config"]["voice"]
        openai_key = meta["config"].get("openai_key") or config.OPENAI_API_KEY
        elevenlabs_key = meta["config"].get("elevenlabs_key") or config.ELEVENLABS_API_KEY
        gemini_key = meta["config"].get("gemini_key") or config.GEMINI_API_KEY
        
        if provider == "openai":
            api_key = openai_key
        elif provider == "elevenlabs":
            api_key = elevenlabs_key
        elif provider == "gemini":
            api_key = gemini_key
        else:
            api_key = ""
            
        ext = get_audio_ext(provider)
        
        # Mark book status as processing
        meta["status"] = "processing"
        save_json(meta_path, meta)
        
        for chunk in meta["chunks"]:
            # Check for pause
            if book_id in paused_books:
                logger.info(f"Generation paused for book {book_id}")
                break
                
            chunk_file = dirs["chunks"] / f"{chunk['chunk_id']}.{ext}"
            if chunk["status"] == "done":
                # Check if file actually exists
                if chunk_file.exists():
                    continue
                    
            chunk["status"] = "generating"
            chunk["error"] = None
            save_json(meta_path, meta)
            
            # Extract text range
            start_idx = chunk["start_index"]
            end_idx = chunk["end_index"]
            chunk_sentences = [s["text"] for s in sentences[start_idx : end_idx + 1]]
            chunk_text = " ".join(chunk_sentences)
            
            chunk_file = dirs["chunks"] / f"{chunk['chunk_id']}.{ext}"
            
            try:
                await tts_client.call_tts_with_retry(
                    provider=provider,
                    text=chunk_text,
                    voice=voice,
                    api_key=api_key,
                    output_path=chunk_file
                )
                chunk["status"] = "done"
            except Exception as e:
                logger.error(f"Error generating chunk {chunk['chunk_id']}: {e}")
                chunk["status"] = "failed"
                chunk["error"] = str(e)
                # Break loop on failure to let user pause and fix settings
                break
                
            save_json(meta_path, meta)
            
        # Update overall status
        all_done = all(c["status"] == "done" for c in meta["chunks"])
        # Reload meta in case of parallel updates
        with open(meta_path, 'r', encoding='utf-8') as f:
            meta = json.load(f)
            
        if all_done:
            meta["status"] = "ready_to_concat"
        elif book_id in paused_books:
            meta["status"] = "paused"
        else:
            meta["status"] = "failed"
            
        save_json(meta_path, meta)
        
    except Exception as e:
        logger.error(f"Error in background task for book {book_id}: {e}\n{traceback.format_exc()}")
        try:
            with open(meta_path, 'r', encoding='utf-8') as f:
                meta = json.load(f)
            meta["status"] = "failed"
            save_json(meta_path, meta)
        except Exception:
            pass
    finally:
        running_books.discard(book_id)
        paused_books.discard(book_id)
        logger.info(f"Finished background generation task for book: {book_id}")


# REST Endpoints

@app.get("/api/voices")
def get_voices():
    """Return lists of available voices and environment variables configuration status."""
    return {
        "edge": config.EDGE_TTS_VOICES,
        "openai": config.OPENAI_VOICES,
        "elevenlabs": config.ELEVENLABS_VOICES,
        "gemini": config.GEMINI_VOICES,
        "keys_configured": {
            "openai": bool(config.OPENAI_API_KEY),
            "elevenlabs": bool(config.ELEVENLABS_API_KEY),
            "gemini": bool(config.GEMINI_API_KEY)
        }
    }

@app.get("/api/books")
def list_books():
    """List all book projects in the workspace."""
    books = []
    if config.PROJECTS_DIR.exists():
        for item in config.PROJECTS_DIR.iterdir():
            if item.is_dir():
                meta_path = item / "meta.json"
                if meta_path.exists():
                    try:
                        with open(meta_path, 'r', encoding='utf-8') as f:
                            meta = json.load(f)
                        # Add running flag
                        meta["is_running"] = item.name in running_books
                        books.append(meta)
                    except Exception as e:
                        logger.error(f"Error reading meta.json for {item.name}: {e}")
    books.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return books

@app.post("/api/upload")
async def upload_book(file: UploadFile = File(...)):
    """Upload a text/PDF file, extract and segment it, and initialize metadata."""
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
        stats = text_processing.process_book_file(source_path, dirs["text"] / "sentences.json")
    except Exception as e:
        logger.error(f"Failed to process book file: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=400, detail=f"Failed to process text layout: {e}")
        
    meta = {
        "book_id": book_id,
        "title": clean_name,
        "filename": filename,
        "created_at": datetime.datetime.now().isoformat(),
        "status": "pending",
        "config": {
            "chunk_size": 10,
            "provider": "edge-tts",
            "voice": "en-US-AriaNeural",
            "openai_key": "",
            "elevenlabs_key": ""
        },
        "stats": stats,
        "chunks": []
    }
    
    save_json(dirs["root"] / "meta.json", meta)
    return meta

@app.get("/api/books/{book_id}")
def get_book_details(book_id: str):
    """Retrieve metadata details and chunks status for a single book."""
    dirs = config.get_project_dirs(book_id)
    meta_path = dirs["root"] / "meta.json"
    
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Book project not found")
        
    with open(meta_path, 'r', encoding='utf-8') as f:
        meta = json.load(f)
    meta["is_running"] = book_id in running_books
    return meta

@app.post("/api/books/{book_id}/configure")
def configure_book(book_id: str, cfg: ConfigModel):
    """Set voice, provider, api keys, and group sentences into chunks."""
    dirs = config.get_project_dirs(book_id)
    meta_path = dirs["root"] / "meta.json"
    
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Book project not found")
        
    with open(meta_path, 'r', encoding='utf-8') as f:
        meta = json.load(f)
        
    # Read sentences to chunk them
    with open(dirs["text"] / "sentences.json", 'r', encoding='utf-8') as f:
        sentences = json.load(f)
        
    total_sentences = len(sentences)
    
    old_config = meta.get("config", {})
    config_changed = (
        old_config.get("chunk_size") != cfg.chunk_size or
        old_config.get("provider") != cfg.provider or
        old_config.get("voice") != cfg.voice
    )
    
    meta["config"] = {
        "chunk_size": cfg.chunk_size,
        "provider": cfg.provider,
        "voice": cfg.voice,
        "openai_key": cfg.openai_key,
        "elevenlabs_key": cfg.elevenlabs_key,
        "gemini_key": cfg.gemini_key
    }
    
    if config_changed or not meta.get("chunks"):
        # Build chunks list
        chunks = []
        for i in range(0, total_sentences, cfg.chunk_size):
            end_idx = min(i + cfg.chunk_size - 1, total_sentences - 1)
            chunk_id = f"{i+1:04d}-{end_idx+1:04d}"
            chunks.append({
                "chunk_id": chunk_id,
                "start_index": i,
                "end_index": end_idx,
                "status": "pending",
                "error": None
            })
        meta["chunks"] = chunks
        meta["status"] = "pending"
        
        # Clean existing chunk files if chunk boundaries changed
        if dirs["chunks"].exists():
            for f in dirs["chunks"].iterdir():
                if f.is_file():
                    f.unlink()
    
    save_json(meta_path, meta)
    return meta

@app.post("/api/books/{book_id}/preview")
async def generate_preview(book_id: str):
    """Generate audio preview for the first few sentences using the active configuration."""
    dirs = config.get_project_dirs(book_id)
    meta_path = dirs["root"] / "meta.json"
    
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Book project not found")
        
    with open(meta_path, 'r', encoding='utf-8') as f:
        meta = json.load(f)
        
    with open(dirs["text"] / "sentences.json", 'r', encoding='utf-8') as f:
        sentences = json.load(f)
        
    if not sentences:
        raise HTTPException(status_code=400, detail="Book contains no sentences")
        
    # Take first 2 sentences
    preview_sentences = [s["text"] for s in sentences[:2]]
    preview_text = " ".join(preview_sentences)
    
    provider = meta["config"]["provider"]
    voice = meta["config"]["voice"]
    openai_key = meta["config"].get("openai_key") or config.OPENAI_API_KEY
    elevenlabs_key = meta["config"].get("elevenlabs_key") or config.ELEVENLABS_API_KEY
    gemini_key = meta["config"].get("gemini_key") or config.GEMINI_API_KEY
    
    if provider == "openai":
        api_key = openai_key
    elif provider == "elevenlabs":
        api_key = elevenlabs_key
    elif provider == "gemini":
        api_key = gemini_key
    else:
        api_key = ""
        
    ext = get_audio_ext(provider)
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
    
    if ogg_file.exists():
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
    
    if ogg_file.exists():
        return FileResponse(str(ogg_file), media_type="audio/ogg")
    elif mp3_file.exists():
        return FileResponse(str(mp3_file), media_type="audio/mpeg")
    else:
        raise HTTPException(status_code=404, detail="Chunk audio not found")

@app.post("/api/books/{book_id}/generate")
def start_generation(book_id: str, background_tasks: BackgroundTasks):
    """Triggers background tasks for loop generation."""
    dirs = config.get_project_dirs(book_id)
    meta_path = dirs["root"] / "meta.json"
    
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Book project not found")
        
    if book_id in running_books:
        return {"status": "already_running"}
        
    background_tasks.add_task(run_generation_task, book_id)
    return {"status": "started"}

@app.post("/api/books/{book_id}/pause")
def pause_generation(book_id: str):
    """Pause generation execution."""
    if book_id in running_books:
        paused_books.add(book_id)
        return {"status": "pausing"}
    return {"status": "not_running"}

@app.post("/api/books/{book_id}/generate/chunk/{chunk_id}")
async def generate_single_chunk(book_id: str, chunk_id: str):
    """Manually regenerate/generate a specific chunk."""
    dirs = config.get_project_dirs(book_id)
    meta_path = dirs["root"] / "meta.json"
    
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Book project not found")
        
    with open(meta_path, 'r', encoding='utf-8') as f:
        meta = json.load(f)
        
    chunk = next((c for c in meta["chunks"] if c["chunk_id"] == chunk_id), None)
    if not chunk:
        raise HTTPException(status_code=404, detail="Chunk metadata not found")
        
    with open(dirs["text"] / "sentences.json", 'r', encoding='utf-8') as f:
        sentences = json.load(f)
        
    provider = meta["config"]["provider"]
    voice = meta["config"]["voice"]
    openai_key = meta["config"].get("openai_key") or config.OPENAI_API_KEY
    elevenlabs_key = meta["config"].get("elevenlabs_key") or config.ELEVENLABS_API_KEY
    gemini_key = meta["config"].get("gemini_key") or config.GEMINI_API_KEY
    
    if provider == "openai":
        api_key = openai_key
    elif provider == "elevenlabs":
        api_key = elevenlabs_key
    elif provider == "gemini":
        api_key = gemini_key
    else:
        api_key = ""
        
    ext = get_audio_ext(provider)
    chunk_file = dirs["chunks"] / f"{chunk_id}.{ext}"
    
    chunk["status"] = "generating"
    chunk["error"] = None
    save_json(meta_path, meta)
    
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
        chunk["status"] = "done"
        
        # Check if all chunks are done to update overall status
        all_done = all(c["status"] == "done" for c in meta["chunks"])
        if all_done:
            meta["status"] = "ready_to_concat"
            
        save_json(meta_path, meta)
        return chunk
    except Exception as e:
        logger.error(f"Single chunk generation failed: {e}")
        chunk["status"] = "failed"
        chunk["error"] = str(e)
        save_json(meta_path, meta)
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/books/{book_id}/concatenate")
def concatenate_audio(book_id: str):
    """Concatenate all completed chunk files into the final audiobook file."""
    dirs = config.get_project_dirs(book_id)
    meta_path = dirs["root"] / "meta.json"
    
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Book project not found")
        
    with open(meta_path, 'r', encoding='utf-8') as f:
        meta = json.load(f)
        
    # Check that all chunks are done
    undone = [c["chunk_id"] for c in meta["chunks"] if c["status"] != "done"]
    if undone:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot concatenate. Chunks not completed: {', '.join(undone)}"
        )
        
    # Retrieve all files
    chunk_files = []
    provider = meta["config"]["provider"]
    ext = get_audio_ext(provider)
    
    for chunk in meta["chunks"]:
        f_path = dirs["chunks"] / f"{chunk['chunk_id']}.{ext}"
        if not f_path.exists():
            raise HTTPException(status_code=500, detail=f"Audio file for chunk {chunk['chunk_id']} was not found")
        chunk_files.append(f_path)
        
    final_output = dirs["final"] / f"book_full.{ext}"
    
    try:
        audio_manager.concatenate_audio_files(chunk_files, final_output)
        meta["status"] = "completed"
        save_json(meta_path, meta)
        return {"status": "completed", "filename": final_output.name}
    except Exception as e:
        logger.error(f"Concatenation task failed: {e}")
        raise HTTPException(status_code=500, detail=f"Concatenation failed: {e}")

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

# Serve UI from static folder
app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/")
def read_root():
    return FileResponse("static/index.html")
