"""Request receipts and exact final answers in the explicitly bound task journal."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


def _key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_:.~-]{0,159}", value):
        raise ValueError("Invalid handoff request ID.")
    return value


@contextmanager
def _journal(state, write=False):
    binding = state / "peer-task.json"
    if not binding.exists():
        raise ValueError("No task journal is bound to this project.")
    cfg = json.loads(binding.read_text())
    task = cfg["task"]
    uri = Path(cfg["db"]).resolve(strict=True).as_uri() + ("?mode=rw" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if not db.execute("SELECT 1 FROM tasks WHERE id=?", (task,)).fetchone():
            raise ValueError("Bound journal task no longer exists.")
        if write:
            db.execute("""CREATE TABLE IF NOT EXISTS same_chat_replies(
                task_id INTEGER NOT NULL REFERENCES tasks(id), request_id TEXT NOT NULL,
                input_hash TEXT, status TEXT NOT NULL, detail TEXT, update_id INTEGER REFERENCES updates(id),
                PRIMARY KEY(task_id, request_id))""")
        yield db, task


def _get(db, task, key=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='same_chat_replies'").fetchone():
        return None
    sql = """SELECT r.request_id,r.status,r.detail,r.input_hash,r.update_id,u.author,u.body,u.created_at
        FROM same_chat_replies r LEFT JOIN updates u ON u.id=r.update_id AND u.task_id=r.task_id
        WHERE r.task_id=? """
    return db.execute(sql + ("AND r.request_id=?" if key else
                             "AND r.status='completed' ORDER BY r.update_id DESC LIMIT 1"),
                      (task, key) if key else (task,)).fetchone()


def _view(row, task, key):
    if row is None:
        return {"status": "not_found", "request_id": key}
    out = {"status": row["status"], "request_id": row["request_id"]}
    if row["status"] == "completed":
        if row["body"] is None:
            raise ValueError("Journal receipt no longer points to a reply.")
        out.update(answer=row["body"], author=row["author"], date=row["created_at"],
                   source=f"bridge:task/{task}/update/{row['update_id']}")
    elif row["detail"]:
        out["detail"] = row["detail"]
    return out


def result(state, request_id=None):
    """Without an ID, return the newest *reply*, never an outgoing handoff or a similar note."""
    if request_id is not None:
        _key(request_id)
    if not (state / "peer-task.json").exists():
        return {"status": "unbound", "request_id": request_id}
    with _journal(state) as (db, task):
        return _view(_get(db, task, request_id), task, request_id)


def claim(state, request_id, inputs):
    _key(request_id)
    fingerprint = hashlib.sha256(json.dumps(inputs, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    with _journal(state, True) as (db, task):
        row = _get(db, task, request_id)
        if row is not None:
            if row["input_hash"] != fingerprint:
                raise ValueError("Request ID already used for a different handoff.")
            return _view(row, task, request_id)
        db.execute("INSERT INTO same_chat_replies(task_id,request_id,input_hash,status) VALUES(?,?,?,'running')",
                   (task, request_id, fingerprint))
    return None


def uncertain(state, request_id, detail):
    with _journal(state, True) as (db, task):
        db.execute("""UPDATE same_chat_replies SET status='unconfirmed',detail=?
            WHERE task_id=? AND request_id=? AND status='running'""", (detail[:300], task, _key(request_id)))
        return _view(_get(db, task, request_id), task, request_id)


def publish(state: Path, request_id: str, answer: str, author="codex"):
    """Publish exactly once atomically with the peer-visible update. Caller supplies project and authorship."""
    _key(request_id)
    if not isinstance(answer, str) or not answer.strip() or len(answer.encode()) > 128 * 1024:
        raise ValueError("Expected a nonempty final answer of at most 128 KiB.")
    if author not in {"codex", "cursor", "assistant"}:
        raise ValueError("Unknown reply origin.")
    with _journal(state, True) as (db, task):
        row = _get(db, task, request_id)
        if row is not None and row["status"] == "completed":
            if row["body"] != answer or row["author"] != author:
                raise ValueError("A different answer already owns this request ID.")
        else:
            revision = db.execute("INSERT INTO updates(task_id,author,body) VALUES(?,?,?)",
                                  (task, author, answer)).lastrowid
            db.execute("""INSERT INTO same_chat_replies(task_id,request_id,status,update_id) VALUES(?,?,'completed',?)
                    ON CONFLICT(task_id,request_id) DO UPDATE SET status='completed',detail=NULL,update_id=excluded.update_id""",
                       (task, request_id, revision))
        return _view(_get(db, task, request_id), task, request_id)
