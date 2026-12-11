"""A single project index. Runtime operates on derived vectors/FTS, never a chat account."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import contextmanager
from functools import cached_property, lru_cache
from pathlib import Path

import numpy as np

DEFAULT_ENCODER = Path(__file__).resolve().parent / ".models/encoder"
STOP = set("a an and are as at be by can did do does for from how i in is it me my of on or our that the this to was we were what when which why with you".split())


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()[:32]


@lru_cache(maxsize=2)
def load_encoder(folder):
    if not folder.is_dir():
        raise ValueError(f"No offline encoder at {folder}; run the model setup in README.md.")
    from model2vec import StaticModel
    return StaticModel.from_pretrained(str(folder))


@lru_cache(maxsize=2)
def fingerprint(folder):
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        if p.is_file() and p.suffix in {".json", ".safetensors"}:
            h.update(str(p.relative_to(folder)).encode())
            with p.open("rb") as f:
                for block in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(block)
    return h.hexdigest()


def split_text(text, size=640):
    text = text.strip()
    while len(text) > size:
        cut = text.rfind(" ", size // 2, size + 1)
        cut = size if cut < 0 else cut
        yield text[:cut]
        # A small overlap preserves context across arbitrary message boundaries.
        text = text[cut - 64:].lstrip()
    if text:
        yield text


class Store:
    def __init__(self, state: Path, encoder=DEFAULT_ENCODER):
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = state / "memory.sqlite3"
        self.encoder = Path(encoder)
        with self.db() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS passage(
                    id TEXT UNIQUE NOT NULL, thread TEXT NOT NULL, speaker TEXT NOT NULL,
                    date TEXT NOT NULL, source TEXT NOT NULL, text TEXT NOT NULL, vector BLOB NOT NULL);
                CREATE INDEX IF NOT EXISTS by_thread ON passage(thread);
                CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(text, tokenize='porter unicode61');
                CREATE TRIGGER IF NOT EXISTS on_delete AFTER DELETE ON passage BEGIN
                    DELETE FROM terms WHERE rowid=old.rowid; END;
                CREATE TRIGGER IF NOT EXISTS on_insert AFTER INSERT ON passage BEGIN
                    INSERT INTO terms(rowid,text) VALUES (new.rowid,new.text); END;
                CREATE TABLE IF NOT EXISTS superseded(id TEXT PRIMARY KEY, replaced_by TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS imports(thread TEXT PRIMARY KEY, checksum TEXT NOT NULL);
            """)

    @contextmanager
    def db(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    @cached_property
    def model(self):
        return load_encoder(self.encoder)

    def vectors(self, c, texts):
        model = self.model  # Only load from disk when actually needed.
        version = fingerprint(self.encoder)
        c.execute("INSERT OR IGNORE INTO meta VALUES('encoder',?)", (version,))
        if c.execute("SELECT value FROM meta WHERE key='encoder'").fetchone()[0] != version:
            raise ValueError("Encoder changed; use the original encoder or rebuild the project index.")
        values = np.asarray(model.encode(texts), dtype="<f4")
        return values / np.maximum(np.linalg.norm(values, axis=1, keepdims=True), 1e-12)

    def insert(self, c, thread, rows):
        for start in range(0, len(rows), 128):
            batch = rows[start:start + 128]
            vecs = self.vectors(c, [r["text"] for r in batch])
            c.executemany("INSERT INTO passage(id,thread,speaker,date,source,text,vector) VALUES(?,?,?,?,?,?,?)",
                          [(r["id"], thread, r["speaker"], r["date"], r["source"], r["text"], v.tobytes())
                           for r, v in zip(batch, vecs, strict=True)])

    def replace_thread(self, thread, rows, checksum):
        with self.db() as c:
            c.execute("BEGIN IMMEDIATE")
            prev = c.execute("SELECT checksum FROM imports WHERE thread=?", (thread,)).fetchone()
            if prev and prev[0] == checksum:
                return False
            c.execute("DELETE FROM passage WHERE thread=?", (thread,))
            self.insert(c, thread, rows)
            c.execute("INSERT OR REPLACE INTO imports VALUES(?,?)", (thread, checksum))
            return True

    def save(self, text, source, speaker, date, replaces=None):
        text, source = text.strip(), source.strip()
        if not 1 <= len(text) <= 640 or not 1 <= len(source) <= 500:
            raise ValueError("Provide one decision (max 640 characters) and a source (max 500).")
        if speaker not in {"user", "assistant"}:
            raise ValueError("Attribute the decision to user or assistant.")
        row = dict(id="note-" + digest("\0".join([source, text, speaker, date])), text=text,
                   source=source, date=date, speaker=speaker)
        with self.db() as c:
            c.execute("BEGIN IMMEDIATE")
            if replaces:
                if replaces == row["id"] or not c.execute("SELECT 1 FROM passage WHERE id=?", (replaces,)).fetchone():
                    raise ValueError("Cannot supersede this passage.")
                old = c.execute("SELECT replaced_by FROM superseded WHERE id=?", (replaces,)).fetchone()
                if old and old[0] != row["id"]:
                    raise ValueError("Already superseded; update the current decision instead.")
                if c.execute("SELECT 1 FROM superseded WHERE id=?", (row["id"],)).fetchone():
                    raise ValueError("Cannot restore an obsolete note as its own successor.")
            if not c.execute("SELECT 1 FROM passage WHERE id=?", (row["id"],)).fetchone():
                self.insert(c, "notes", [row])
            if replaces:
                c.execute("INSERT OR IGNORE INTO superseded VALUES(?,?)", (replaces, row["id"]))
        return row["id"]

    def recall(self, query, limit=3):
        if not 0 < len(query.strip()) <= 1000 or not 1 <= limit <= 5:
            raise ValueError("Use a short query and a limit between 1 and 5.")
        tokens = [t for t in re.findall(r"\w+", query.lower()) if t not in STOP][:40]
        with self.db() as c:
            if not c.execute("SELECT 1 FROM passage LIMIT 1").fetchone():
                return []
            qvec = self.vectors(c, [query])[0]
            lex = {}
            if tokens:
                terms = " OR ".join(f'"{t}"' for t in dict.fromkeys(tokens))
                for i, r in enumerate(c.execute("""SELECT terms.rowid FROM terms JOIN passage p ON p.rowid=terms.rowid
                    WHERE terms MATCH ? AND NOT EXISTS(SELECT 1 FROM superseded WHERE id=p.id)
                    ORDER BY bm25(terms) LIMIT 30""", (terms,))):
                    lex[r[0]] = 1 / (1 + i)
            # Exact cosine scan is intentional for the single-project pilot.
            # This reads *vectors*, not messages. Only winning excerpts are fetched.
            import heapq
            def candidates():
                for r in c.execute("""SELECT rowid,vector FROM passage p
                        WHERE NOT EXISTS(SELECT 1 FROM superseded WHERE id=p.id)"""):
                    sem = float(np.frombuffer(r["vector"], dtype="<f4") @ qvec)
                    lexical = lex.get(r["rowid"], 0)
                    if sem >= .52 or lexical and sem >= .16:
                        yield (.78 * sem + .22 * lexical, r["rowid"])
            best = heapq.nlargest(limit, candidates())
            return [dict(c.execute("SELECT id,source,speaker,date,text FROM passage WHERE rowid=?", (rid,)).fetchone(),
                         score=round(score, 3)) for score, rid in best]

    def selected(self, ids, *, with_sources=False):
        if len(ids) > 3 or len(set(ids)) != len(ids):
            raise ValueError("Select up to three distinct excerpt IDs from recall.")
        with self.db() as c:
            rows = []
            for key in ids:
                fields = "id,text,source,speaker,date" if with_sources else "id,text"
                r = c.execute(f"""SELECT {fields} FROM passage p WHERE id=? AND NOT EXISTS
                              (SELECT 1 FROM superseded WHERE id=p.id)""", (key,)).fetchone()
                if not r:
                    raise ValueError("Unknown or superseded excerpt in this project.")
                rows.append(dict(r))
            return rows
