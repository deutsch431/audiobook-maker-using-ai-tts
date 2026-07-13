import asyncio
import logging
import database
import config
from services import tts_client, audio_manager

logger = logging.getLogger("worker")

# Flag to signal worker to stop
_stop_event = asyncio.Event()
_worker_task = None

async def process_synthesis_task(task: dict):
    book_id = task["book_id"]
    task_id = task["task_id"]
    logger.info(f"Processing synthesis task {task_id} for book {book_id}")
    
    try:
        book = database.db_get_book_full(book_id)
        if not book:
            raise ValueError(f"Book project {book_id} not found")
            
        database.db_update_book_status(book_id, "processing")
        
        # Read API Keys & Configurations
        provider = book["config"]["provider"]
        voice = book["config"]["voice"]
        
        if provider == "gemini":
            api_key = config.GEMINI_API_KEY
        else:
            api_key = ""
        ext = "wav" if provider == "gemini" else "mp3"
        dirs = config.get_project_dirs(book_id)
        
        # Fetch sentences
        sentences = database.db_get_book_sentences(book_id)
        
        # Filter chunks that need generation
        chunks_to_process = [c for c in book["chunks"] if c["status"] != "done"]
        
        async def process_single_chunk(chunk):
            chunk_file = dirs["chunks"] / f"{chunk['chunk_id']}.{ext}"
            
            # Skip if already done and file exists
            if chunk["status"] == "done" and chunk_file.exists():
                return
                
            # Check for pause
            curr_book = database.db_get_book(book_id)
            if curr_book and curr_book["status"] == "paused":
                logger.info(f"Synthesis paused for book {book_id}")
                database.db_update_chunk_status(book_id, chunk["chunk_id"], "pending")
                return
            
            database.db_update_chunk_status(book_id, chunk["chunk_id"], "generating")
            
            # Reconstruct chunk text
            start_idx = chunk["start_index"]
            end_idx = chunk["end_index"]
            chunk_sentences = [s["text"] for s in sentences[start_idx : end_idx + 1]]
            chunk_text = " ".join(chunk_sentences)
            
            try:
                await tts_client.call_tts_with_retry(
                    provider=provider,
                    text=chunk_text,
                    voice=voice,
                    api_key=api_key,
                    output_path=chunk_file,
                    max_retries=15,
                    book_id=book_id
                )
                database.db_update_chunk_status(book_id, chunk["chunk_id"], "done")
            except Exception as e:
                curr_book = database.db_get_book(book_id)
                if curr_book and curr_book["status"] == "paused":
                    logger.info(f"Synthesis paused for book {book_id}")
                    database.db_update_chunk_status(book_id, chunk["chunk_id"], "pending")
                    return
                
                logger.error(f"Error generating chunk {chunk['chunk_id']}: {e}")
                err_msg = str(e) or e.__class__.__name__ or "Unknown synthesis error"
                database.db_update_chunk_status(book_id, chunk["chunk_id"], "failed", error=err_msg)
                raise
                
        # Process chunks sequentially to prevent rate limits and crashes, continuing on failure
        any_chunk_failed = False
        if chunks_to_process:
            for c in chunks_to_process:
                # Check for pause before starting the chunk
                curr_book = database.db_get_book(book_id)
                if curr_book and curr_book["status"] == "paused":
                    logger.info(f"Synthesis paused for book {book_id}, stopping sequential chunk processing.")
                    break
                
                try:
                    await process_single_chunk(c)
                except Exception as e:
                    logger.error(f"Error processing chunk {c['chunk_id']} sequentially: {e}")
                    any_chunk_failed = True
                    # Skip and continue to the next chunk
                    continue
            
        # Re-check book status and final chunks state
        final_book = database.db_get_book_full(book_id)
        all_done = all(c["status"] == "done" for c in final_book["chunks"])
        
        if all_done:
            database.db_update_book_status(book_id, "ready_to_concat")
            database.db_update_task_status(task_id, "completed")
            logger.info(f"Synthesis completed successfully for book {book_id}")
        else:
            # If not all chunks are done, check if it was due to pause
            curr_book = database.db_get_book(book_id)
            if curr_book and curr_book["status"] == "paused":
                database.db_update_task_status(task_id, "paused")
                logger.info(f"Synthesis task paused for book {book_id}")
            else:
                database.db_update_book_status(book_id, "failed")
                database.db_update_task_status(task_id, "failed", error="One or more chunks failed.")
                logger.info(f"Synthesis task failed for book {book_id}")
                
    except Exception as e:
        logger.error(f"Synthesis task failed with exception: {e}")
        database.db_update_book_status(book_id, "failed")
        err_msg = str(e) or e.__class__.__name__ or "Unknown synthesis exception"
        database.db_update_task_status(task_id, "failed", error=err_msg)

async def process_concat_task(task: dict):
    book_id = task["book_id"]
    task_id = task["task_id"]
    logger.info(f"Processing concatenation task {task_id} for book {book_id}")
    
    try:
        book = database.db_get_book_full(book_id)
        if not book:
            raise ValueError(f"Book project {book_id} not found")
            
        database.db_update_book_status(book_id, "merging")
        
        provider = book["config"]["provider"]
        ext = "wav" if provider == "gemini" else "mp3"
        dirs = config.get_project_dirs(book_id)
        
        chunk_files = []
        for chunk in book["chunks"]:
            f_path = dirs["chunks"] / f"{chunk['chunk_id']}.{ext}"
            if not f_path.exists():
                raise FileNotFoundError(f"Chunk file not found: {chunk['chunk_id']}")
            chunk_files.append(f_path)
            
        final_output = dirs["final"] / f"book_full.{ext}"
        
        # Run concatenation in thread pool to prevent blocking the event loop
        await asyncio.to_thread(audio_manager.concatenate_audio_files, chunk_files, final_output)
        
        # Cleanup individual chunk wav files to conserve disk space
        for f_path in chunk_files:
            try:
                if f_path.exists():
                    f_path.unlink()
            except Exception as cleanup_err:
                logger.warning(f"Failed to delete temporary chunk file {f_path}: {cleanup_err}")
                
        database.db_update_book_status(book_id, "completed")
        database.db_update_task_status(task_id, "completed")
        logger.info(f"Concatenation completed successfully for book {book_id}")
        
    except Exception as e:
        logger.error(f"Concatenation task failed with exception: {e}")
        database.db_update_book_status(book_id, "failed")
        err_msg = str(e) or e.__class__.__name__ or "Unknown concatenation exception"
        database.db_update_task_status(task_id, "failed", error=err_msg)

async def worker_loop():
    logger.info("Background worker loop started.")
    while not _stop_event.is_set():
        try:
            # Poll database atomically for the next task
            task = database.db_poll_next_task()
            if task:
                if task["task_type"] == "synthesis":
                    # Re-check book state, if paused, mark task as paused and don't run
                    book = database.db_get_book(task["book_id"])
                    if book and book["status"] == "paused":
                        database.db_update_task_status(task["task_id"], "paused")
                        continue
                    await process_synthesis_task(task)
                elif task["task_type"] == "concatenation":
                    await process_concat_task(task)
                else:
                    logger.error(f"Unknown task type: {task['task_type']}")
                    database.db_update_task_status(task["task_id"], "failed", error=f"Unknown task type: {task['task_type']}")
            else:
                # Sleep briefly if no pending tasks
                await asyncio.sleep(1.0)
        except Exception as e:
            logger.error(f"Error in worker loop: {e}")
            await asyncio.sleep(2.0)
    logger.info("Background worker loop stopped.")

def start_worker(loop):
    global _worker_task
    _stop_event.clear()
    _worker_task = loop.create_task(worker_loop())

async def stop_worker():
    if _worker_task:
        _stop_event.set()
        try:
            await _worker_task
        except asyncio.CancelledError:
            pass
