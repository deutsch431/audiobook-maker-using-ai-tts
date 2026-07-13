import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
import os
import config

if os.environ.get("TESTING") == "True":
    DB_PATH = config.BASE_DIR / "audiobooks_test.db"
else:
    DB_PATH = config.BASE_DIR / "audiobooks.db"

DB_LOCK = threading.RLock()

@contextmanager
def get_db():
    with DB_LOCK:
        conn = sqlite3.connect(str(DB_PATH), timeout=60.0)
        conn.row_factory = sqlite3.Row
        # Enable WAL mode for concurrency
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        # Enable foreign keys
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

def init_db():
    with get_db() as conn:
        # Check if table books exists and has openai_key column to run migration
        cursor = conn.execute("PRAGMA table_info(books)")
        columns = [row[1] for row in cursor.fetchall()]
        
        if columns and "openai_key" in columns:
            # Need migration: rewrite table without openai_key, elevenlabs_key, gemini_key
            conn.execute("PRAGMA foreign_keys=OFF;")
            
            conn.execute("""
            CREATE TABLE IF NOT EXISTS books_new (
                book_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                filename TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL,
                chunk_size INTEGER NOT NULL,
                provider TEXT NOT NULL,
                voice TEXT NOT NULL,
                chunk_word_limit INTEGER DEFAULT 150
            );
            """)
            
            # Copy data from books to books_new
            conn.execute("""
            INSERT INTO books_new (book_id, title, filename, created_at, status, chunk_size, provider, voice, chunk_word_limit)
            SELECT book_id, title, filename, created_at, status, chunk_size, provider, voice, chunk_word_limit
            FROM books;
            """)
            
            # Drop old table
            conn.execute("DROP TABLE books;")
            # Rename new table
            conn.execute("ALTER TABLE books_new RENAME TO books;")
            
            # Re-enable foreign keys
            conn.execute("PRAGMA foreign_keys=ON;")
            run_vacuum = True
        else:
            run_vacuum = False

        conn.execute("""
        CREATE TABLE IF NOT EXISTS books (
            book_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            filename TEXT NOT NULL,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL,
            chunk_size INTEGER NOT NULL,
            provider TEXT NOT NULL,
            voice TEXT NOT NULL,
            chunk_word_limit INTEGER DEFAULT 150
        );
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id TEXT NOT NULL,
            chunk_id TEXT NOT NULL,
            start_index INTEGER NOT NULL,
            end_index INTEGER NOT NULL,
            status TEXT NOT NULL,
            error TEXT,
            FOREIGN KEY(book_id) REFERENCES books(book_id) ON DELETE CASCADE
        );
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS sentences (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id TEXT NOT NULL,
            sentence_index INTEGER NOT NULL,
            text TEXT NOT NULL,
            chapter TEXT NOT NULL,
            page INTEGER,
            paragraph_end INTEGER DEFAULT 0,
            FOREIGN KEY(book_id) REFERENCES books(book_id) ON DELETE CASCADE
        );
        """)
        # Safe migrations for existing databases
        try:
            conn.execute("ALTER TABLE sentences ADD COLUMN paragraph_end INTEGER DEFAULT 0;")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE books ADD COLUMN chunk_word_limit INTEGER DEFAULT 150;")
        except sqlite3.OperationalError:
            pass
        conn.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            task_id TEXT PRIMARY KEY,
            book_id TEXT NOT NULL,
            task_type TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            error TEXT,
            FOREIGN KEY(book_id) REFERENCES books(book_id) ON DELETE CASCADE
        );
        """)
        
    if run_vacuum:
        with DB_LOCK:
            conn = sqlite3.connect(str(DB_PATH), timeout=60.0)
            conn.isolation_level = None
            try:
                conn.execute("VACUUM;")
            finally:
                conn.close()

def db_get_book(book_id: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM books WHERE book_id = ?", (book_id,)).fetchone()
        return dict(row) if row else None

def db_get_book_chunks(book_id: str) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM chunks WHERE book_id = ? ORDER BY id ASC", (book_id,)).fetchall()
        return [dict(r) for r in rows]

def db_get_book_sentences(book_id: str) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM sentences WHERE book_id = ? ORDER BY sentence_index ASC", (book_id,)).fetchall()
        return [dict(r) for r in rows]

def db_list_books() -> list[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM books ORDER BY created_at DESC").fetchall()
        books = []
        for r in rows:
            book_id = r["book_id"]
            book = db_get_book_full(book_id)
            if book:
                books.append(book)
        return books

def db_create_book(book_id: str, title: str, filename: str, created_at: str) -> dict:
    with get_db() as conn:
        conn.execute("""
            INSERT INTO books (book_id, title, filename, created_at, status, chunk_size, provider, voice, chunk_word_limit)
            VALUES (?, ?, ?, ?, 'pending', 10, 'gemini', 'Puck', 150)
        """, (book_id, title, filename, created_at))
    return db_get_book_full(book_id)

def db_insert_sentences(book_id: str, sentences: list[dict]):
    with get_db() as conn:
        conn.executemany("""
            INSERT INTO sentences (book_id, sentence_index, text, chapter, page, paragraph_end)
            VALUES (?, ?, ?, ?, ?, ?)
        """, [(book_id, s["sentence_index"], s["text"], s["chapter"], s.get("page"), s.get("paragraph_end", 0)) for s in sentences])

def db_update_book_status(book_id: str, status: str):
    with get_db() as conn:
        conn.execute("UPDATE books SET status = ? WHERE book_id = ?", (status, book_id))

def db_update_chunk_status(book_id: str, chunk_id: str, status: str, error: str = None):
    with get_db() as conn:
        conn.execute("UPDATE chunks SET status = ?, error = ? WHERE book_id = ? AND chunk_id = ?", (status, error, book_id, chunk_id))

def db_get_chunk(book_id: str, chunk_id: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM chunks WHERE book_id = ? AND chunk_id = ?", (book_id, chunk_id)).fetchone()
        return dict(row) if row else None

def db_update_book_config(book_id: str, chunk_size: int, provider: str, voice: str, chunk_word_limit: int = 150) -> dict:
    with get_db() as conn:
        # Get old config to check if chunking boundaries changed
        old_book = conn.execute("SELECT chunk_size, provider, voice, chunk_word_limit FROM books WHERE book_id = ?", (book_id,)).fetchone()
        
        config_changed = True
        if old_book:
            config_changed = (
                old_book["chunk_size"] != chunk_size or
                old_book["provider"] != provider or
                old_book["voice"] != voice or
                old_book["chunk_word_limit"] != chunk_word_limit
            )
            
        conn.execute("""
            UPDATE books
            SET chunk_size = ?, provider = ?, voice = ?, chunk_word_limit = ?
            WHERE book_id = ?
        """, (chunk_size, provider, voice, chunk_word_limit, book_id))
        
        # Check if chunks table is empty or config changed
        chunks_count = conn.execute("SELECT COUNT(*) FROM chunks WHERE book_id = ?", (book_id,)).fetchone()[0]
        
        if config_changed or chunks_count == 0:
            # Delete existing chunks
            conn.execute("DELETE FROM chunks WHERE book_id = ?", (book_id,))
            
            # Fetch all sentences to chunk them, including chapter and paragraph endings
            sentences_rows = conn.execute("SELECT sentence_index, chapter, paragraph_end, text FROM sentences WHERE book_id = ? ORDER BY sentence_index ASC", (book_id,)).fetchall()
            total_sentences = len(sentences_rows)
            
            if total_sentences > 0:
                chunks_to_insert = []
                i = 0
                while i < total_sentences:
                    start_idx = i
                    current_chapter = sentences_rows[start_idx]["chapter"]
                    
                    chunk_sentences_count = 0
                    chunk_words_count = 0
                    split_idx = start_idx
                    
                    for j in range(start_idx, total_sentences):
                        if sentences_rows[j]["chapter"] != current_chapter:
                            break
                            
                        chunk_sentences_count += 1
                        sentence_words = len(sentences_rows[j]["text"].split()) if sentences_rows[j]["text"] else 0
                        chunk_words_count += sentence_words
                        split_idx = j
                        
                        if chunk_sentences_count >= chunk_size and chunk_words_count >= chunk_word_limit:
                            break
                    
                    # Search for paragraph break to split cleanly if not at chapter/book boundary
                    chapter_ends_next = (split_idx + 1 < total_sentences) and (sentences_rows[split_idx + 1]["chapter"] != current_chapter)
                    book_ends = (split_idx == total_sentences - 1)
                    
                    if not (chapter_ends_next or book_ends):
                        if sentences_rows[split_idx]["paragraph_end"]:
                            pass
                        else:
                            # Look back
                            look_back_limit = max(start_idx, split_idx - chunk_size // 2)
                            found_back = False
                            for j in range(split_idx, look_back_limit - 1, -1):
                                if sentences_rows[j]["paragraph_end"] and sentences_rows[j]["chapter"] == current_chapter:
                                    split_idx = j
                                    found_back = True
                                    break
                            
                            if not found_back:
                                # Look forward
                                look_forward_limit = min(total_sentences - 1, split_idx + chunk_size // 2)
                                for j in range(split_idx + 1, look_forward_limit + 1):
                                    if sentences_rows[j]["chapter"] != current_chapter:
                                        split_idx = j - 1
                                        break
                                    if sentences_rows[j]["paragraph_end"]:
                                        split_idx = j
                                        break
                                        
                    split_idx = max(start_idx, split_idx)
                    
                    c_id = f"{start_idx+1:04d}-{split_idx+1:04d}"
                    chunks_to_insert.append((book_id, c_id, start_idx, split_idx, 'pending'))
                    
                    i = split_idx + 1
                
                conn.executemany("""
                    INSERT INTO chunks (book_id, chunk_id, start_index, end_index, status)
                    VALUES (?, ?, ?, ?, ?)
                """, chunks_to_insert)
            
            # Set book status back to pending
            conn.execute("UPDATE books SET status = 'pending' WHERE book_id = ?", (book_id,))
            
    return db_get_book_full(book_id)

def db_get_book_full(book_id: str) -> dict | None:
    book = db_get_book(book_id)
    if not book:
        return None
    
    chunks = db_get_book_chunks(book_id)
    sentences = db_get_book_sentences(book_id)
    
    book_dict = dict(book)
    book_dict["chunks"] = chunks
    book_dict["config"] = {
        "chunk_size": book["chunk_size"],
        "provider": book["provider"],
        "voice": book["voice"],
        "chunk_word_limit": book["chunk_word_limit"] if "chunk_word_limit" in dict(book) else 150
    }
    book_dict["stats"] = {
        "filename": book["filename"],
        "total_sentences": len(sentences),
        "total_chapters": len(set(s["chapter"] for s in sentences)),
        "estimated_words": sum(len(s["text"].split()) for s in sentences)
    }
    return book_dict

def db_reset_stuck_books():
    """Resets books and chunks that were left in processing/generating states."""
    with get_db() as conn:
        conn.execute("UPDATE books SET status = 'paused' WHERE status = 'processing'")
        conn.execute("UPDATE chunks SET status = 'pending' WHERE status = 'generating'")
        conn.execute("UPDATE tasks SET status = 'pending' WHERE status = 'running'")

def db_enqueue_task(book_id: str, task_type: str) -> str:
    import uuid
    import datetime
    task_id = str(uuid.uuid4())
    created_at = datetime.datetime.now().isoformat()
    with get_db() as conn:
        conn.execute("""
            INSERT INTO tasks (task_id, book_id, task_type, status, created_at)
            VALUES (?, ?, ?, 'pending', ?)
        """, (task_id, book_id, task_type, created_at))
    return task_id

def db_poll_next_task() -> dict | None:
    """Fetch next pending task atomically and set status to running."""
    with get_db() as conn:
        row = conn.execute("""
            SELECT * FROM tasks 
            WHERE status = 'pending' 
            ORDER BY created_at ASC 
            LIMIT 1
        """).fetchone()
        
        if row:
            task = dict(row)
            conn.execute("UPDATE tasks SET status = 'running' WHERE task_id = ?", (task["task_id"],))
            return task
        return None

def db_update_task_status(task_id: str, status: str, error: str = None):
    with get_db() as conn:
        conn.execute("UPDATE tasks SET status = ?, error = ? WHERE task_id = ?", (status, error, task_id))

def db_get_task(task_id: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

def db_get_active_task_for_book(book_id: str, task_type: str) -> dict | None:
    """Check if there is already an active (pending or running) task of a given type for this book."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM tasks WHERE book_id = ? AND task_type = ? AND status IN ('pending', 'running')",
            (book_id, task_type)
        ).fetchone()
        return dict(row) if row else None

