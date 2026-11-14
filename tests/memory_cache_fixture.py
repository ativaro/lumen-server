"""Test helper for the private vector cache that `rust/src/memory_model.rs` prepares and the
native worker's encoder (`rust/src/worker/encoder.rs`) fills. Same schema and digest."""
import hashlib
from pathlib import Path
import sqlite3


MODEL_VERSION = "minilm-multilingual-e8f8c211-avx2-int8-mean-v1"
BUNDLE_FILES = ("model/model.onnx", "model/tokenizer.json", "runtime/libonnxruntime.so.1.30.0")


def cache_path(data, boundary, project):
    key = hashlib.sha256((boundary + "\0" + project).encode()).hexdigest()
    return Path(data).resolve() / "memory-index/accounts" / boundary / (key + ".sqlite3")


class Index:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=2)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS records (
              id TEXT PRIMARY KEY, revision TEXT NOT NULL, digest TEXT NOT NULL, complete INT NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS vectors (
              id TEXT REFERENCES records(id) ON DELETE CASCADE, position INT, vector BLOB NOT NULL,
              PRIMARY KEY(id,position));
        """)

    @staticmethod
    def digest(entry):
        return hashlib.sha256((MODEL_VERSION + "\0" + entry.boundary + "\0" + entry.project + "\0"
                               + entry.title + "\n" + entry.text).encode()).hexdigest()

    def prepare(self, entries, boundary, project=""):
        with self.db:
            self.db.execute("DELETE FROM records")
            self.db.executemany("INSERT INTO records(id,revision,digest) VALUES (?,?,?)",
                                [(e.id, str(e.revision), self.digest(e)) for e in eligible(entries, boundary, project)])

    def status(self):
        ready, total = self.db.execute("SELECT coalesce(sum(complete),0),count(*) FROM records").fetchone()
        return {"ready": ready, "total": total, "mode": "hybrid" if ready == total else "indexing"}

    def close(self):
        self.db.close()


def eligible(entries, boundary, project=''):
    """Current, permitted and not superseded records of one boundary (the native retrieval rule)."""
    permitted = [e for e in entries if e.boundary == boundary and e.allowed
                 and (not e.project or e.project == project)]
    replaced = {e.supersedes for e in permitted if e.status == 'active' and e.supersedes}
    return [e for e in permitted if e.status == 'active' and e.id not in replaced]
