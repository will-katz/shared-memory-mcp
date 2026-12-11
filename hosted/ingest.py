"""Chunk chats into the hosted shared-memory corpus (semantic merge happens server-side)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(ROOT))

from memory import split_text  # noqa: E402
from importer import conversations, rows_for, thread_id  # noqa: E402

STATE_PATH = Path.home() / ".config/same-chat-handoffs/ingest-state.json"
DEFAULT_MAX_CHUNKS = 5000
DEFAULT_DAYS = 90
SOURCE_MAX = 350
TEXT_MAX = 1500


def load_env(path: Path) -> dict[str, str]:
    values = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def clamp_source(source: str) -> str:
    source = source.strip()
    return source if len(source) <= SOURCE_MAX else source[: SOURCE_MAX - 1] + "…"


def clamp_text(text: str) -> str:
    text = text.strip()
    if len(text) <= TEXT_MAX:
        return text
    return text[: TEXT_MAX - 1] + "…"


def parse_iso(value: str | None) -> datetime | None:
    if not value or value == "unknown":
        return None
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def within_window(date: str | None, since: datetime | None) -> bool:
    if since is None:
        return True
    dt = parse_iso(date)
    if dt is None:
        return True
    return dt >= since


def load_state() -> dict:
    if not STATE_PATH.is_file():
        return {"files": {}}
    try:
        data = json.loads(STATE_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return {"files": {}}
    if not isinstance(data, dict):
        return {"files": {}}
    files = data.get("files")
    if not isinstance(files, dict):
        data["files"] = {}
    return data


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_PATH)


def save_remote(source: str, text: str) -> dict:
    # Imported after env is loaded into os.environ.
    from connector import call
    return call("save", {"source": clamp_source(source), "text": clamp_text(text)})


def _retryable(exc: BaseException) -> bool:
    msg = str(exc)
    return any(token in msg for token in ("HTTP 503", "HTTP 429", "1102", "1016", "timeout", "Timeout"))


def save_remote_retry(source: str, text: str, *, attempts: int = 5) -> dict:
    last: BaseException | None = None
    for i in range(attempts):
        try:
            return save_remote(source, text)
        except Exception as exc:  # noqa: BLE001 — surface after retries
            last = exc
            if not _retryable(exc) or i == attempts - 1:
                raise
            time.sleep(min(30.0, 0.4 * (2 ** i)))
    assert last is not None
    raise last


def upload(chunks: list[tuple[str, str]], *, dry_run: bool) -> dict[str, int]:
    counts = {"saved": 0, "merged": 0, "ignored": 0, "indexing": 0, "errors": 0, "planned": len(chunks)}
    for source, text in chunks:
        if dry_run:
            continue
        try:
            result = save_remote_retry(source, text)
            state = str(result.get("state") or "saved")
            if state not in counts:
                counts[state] = 0
            counts[state] += 1
            time.sleep(0.12)
        except Exception:
            counts["errors"] += 1
            time.sleep(0.4)
    return counts


def chatgpt_chunks(path: Path, since: datetime | None, limit: int) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for chat in conversations(path):
        tid = thread_id(chat)
        for row in rows_for(chat):
            if not within_window(row.get("date"), since):
                continue
            source = clamp_source(f"chatgpt:{tid}:{row.get('id', 'msg')}")
            text = clamp_text(row["text"])
            if not text:
                continue
            out.append((source, text))
            if len(out) >= limit:
                return out
    return out


def extract_codex_texts(path: Path) -> list[tuple[str, str]]:
    """Yield (date_iso_or_empty, text) from a Codex rollout jsonl."""
    rows: list[tuple[str, str]] = []
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = obj.get("timestamp") or ""
        pl = obj.get("payload") or {}
        texts: list[str] = []
        if obj.get("type") == "response_item" and pl.get("type") == "message":
            role = pl.get("role")
            if role not in {"user", "assistant"}:
                continue
            for part in pl.get("content") or []:
                if not isinstance(part, dict):
                    continue
                text = part.get("text") or part.get("output_text") or ""
                if isinstance(text, str) and text.strip():
                    texts.append(text.strip())
        elif obj.get("type") == "event_msg" and pl.get("type") == "agent_message":
            msg = pl.get("message")
            if isinstance(msg, str) and msg.strip() and not msg.startswith("[external_agent_tool_call"):
                texts.append(msg.strip())
        for text in texts:
            # Skip giant tool dumps / system scaffolding.
            if text.startswith(">>>") or text.startswith("The following is") or "RETAINED USER" in text:
                continue
            if len(text) < 40:
                continue
            rows.append((str(ts), text))
    return rows


def session_chunks(
    roots: list[Path],
    *,
    prefix: str,
    since: datetime | None,
    limit: int,
    state: dict | None = None,
    force: bool = False,
) -> tuple[list[tuple[str, str]], list[str]]:
    out: list[tuple[str, str]] = []
    touched: list[str] = []
    files_state = (state or {}).setdefault("files", {})
    paths: list[Path] = []
    for root in roots:
        if root.is_file() and root.suffix == ".jsonl":
            paths.append(root)
        elif root.is_dir():
            paths.extend(sorted(root.rglob("*.jsonl")))
    for path in paths:
        key = str(path.resolve())
        mtime = path.stat().st_mtime
        prev = files_state.get(key)
        if not force and isinstance(prev, dict) and prev.get("mtime") == mtime:
            continue
        stem = path.stem[:80]
        for index, (ts, text) in enumerate(extract_codex_texts(path)):
            if not within_window(ts.replace("Z", "+00:00") if ts else None, since):
                # Codex timestamps are ISO; also accept epoch-less by file mtime window.
                file_dt = datetime.fromtimestamp(mtime, timezone.utc)
                if since and file_dt < since:
                    break
                if since and ts:
                    continue
            for part_i, excerpt in enumerate(split_text(text)):
                source = clamp_source(f"{prefix}:{stem}:{index}:{part_i}")
                out.append((source, clamp_text(excerpt)))
                if len(out) >= limit:
                    touched.append(key)
                    files_state[key] = {"mtime": mtime, "ingested_at": datetime.now(timezone.utc).isoformat()}
                    return out, touched
        touched.append(key)
        files_state[key] = {"mtime": mtime, "ingested_at": datetime.now(timezone.utc).isoformat()}
    return out, touched


def cursor_chunks(
    roots: list[Path],
    *,
    since: datetime | None,
    limit: int,
    state: dict | None = None,
    force: bool = False,
) -> tuple[list[tuple[str, str]], list[str]]:
    # Cursor agent transcripts are jsonl with similar shape, or plain markdown logs.
    out: list[tuple[str, str]] = []
    touched: list[str] = []
    files_state = (state or {}).setdefault("files", {})
    paths: list[Path] = []
    for root in roots:
        if root.is_file():
            paths.append(root)
        elif root.is_dir():
            paths.extend(sorted(root.rglob("*.jsonl")))
            paths.extend(sorted(root.rglob("*.md")))
    for path in paths:
        key = str(path.resolve())
        mtime = path.stat().st_mtime
        prev = files_state.get(key)
        if not force and isinstance(prev, dict) and prev.get("mtime") == mtime:
            continue
        file_dt = datetime.fromtimestamp(mtime, timezone.utc)
        if since and file_dt < since:
            continue
        stem = path.stem[:80]
        if path.suffix == ".jsonl":
            pairs = extract_codex_texts(path)
            texts = [t for _, t in pairs]
        else:
            texts = [path.read_text(errors="replace")]
        for index, text in enumerate(texts):
            for part_i, excerpt in enumerate(split_text(text)):
                if len(excerpt) < 40:
                    continue
                source = clamp_source(f"cursor:{stem}:{index}:{part_i}")
                out.append((source, clamp_text(excerpt)))
                if len(out) >= limit:
                    touched.append(key)
                    files_state[key] = {"mtime": mtime, "ingested_at": datetime.now(timezone.utc).isoformat()}
                    return out, touched
        touched.append(key)
        files_state[key] = {"mtime": mtime, "ingested_at": datetime.now(timezone.utc).isoformat()}
    return out, touched


def apply_env_file(env_path: Path) -> None:
    env_path = env_path.expanduser().resolve(strict=True)
    if env_path.stat().st_mode & 0o077:
        raise ValueError(f"Tighten permissions on {env_path} to 600 before ingesting.")
    env = load_env(env_path)
    for key in ("SHARED_MEMORY_URL", "SHARED_MEMORY_TOKEN"):
        if key not in env:
            raise ValueError(f"Missing {key} in env file.")
        os.environ[key] = env[key]


def collect_chunks(
    command: str,
    paths: list[Path] | None = None,
    *,
    days: int = DEFAULT_DAYS,
    max_chunks: int = DEFAULT_MAX_CHUNKS,
    force: bool = False,
    state: dict | None = None,
) -> tuple[list[tuple[str, str]], dict]:
    since = None if days <= 0 else datetime.now(timezone.utc) - timedelta(days=days)
    limit = max(1, max_chunks)
    state = state if state is not None else load_state()
    paths = paths or []
    chunks: list[tuple[str, str]] = []

    if command == "chatgpt":
        if not paths:
            raise ValueError("Pass a ChatGPT export zip or conversations JSON.")
        for path in paths:
            chunks.extend(chatgpt_chunks(path.expanduser().resolve(strict=True), since, limit - len(chunks)))
            if len(chunks) >= limit:
                break
    elif command == "codex":
        roots = [p.expanduser().resolve() for p in paths] or [Path.home() / ".codex/sessions"]
        chunks, _ = session_chunks(roots, prefix="codex", since=since, limit=limit, state=state, force=force)
    elif command == "cursor":
        projects = Path.home() / ".cursor/projects"
        roots = [p.expanduser().resolve() for p in paths] or (
            list(projects.glob("*/agent-transcripts")) if projects.is_dir() else []
        )
        if not roots:
            raise ValueError("No Cursor agent-transcripts directories found; pass a path.")
        chunks, _ = cursor_chunks(roots, since=since, limit=limit, state=state, force=force)
    elif command == "sync":
        codex_root = Path.home() / ".codex/sessions"
        projects = Path.home() / ".cursor/projects"
        cursor_roots = list(projects.glob("*/agent-transcripts")) if projects.is_dir() else []
        c1, _ = session_chunks([codex_root], prefix="codex", since=since, limit=limit, state=state, force=force)
        remain = max(0, limit - len(c1))
        c2: list[tuple[str, str]] = []
        if remain and cursor_roots:
            c2, _ = cursor_chunks(cursor_roots, since=since, limit=remain, state=state, force=force)
        chunks = c1 + c2
    else:
        raise ValueError(f"Unknown command {command}")
    return chunks[:limit], state


def run_ingest(
    command: str,
    paths: list[Path] | None = None,
    *,
    env_file: Path | None = None,
    days: int = DEFAULT_DAYS,
    max_chunks: int = DEFAULT_MAX_CHUNKS,
    dry_run: bool = False,
    force: bool = False,
    i_know: bool = False,
    quiet: bool = False,
) -> dict[str, int]:
    os.umask(0o077)
    env_path = env_file or (Path.home() / ".config/same-chat-handoffs/shared-memory.env")
    apply_env_file(env_path)
    chunks, state = collect_chunks(
        command, paths, days=days, max_chunks=max_chunks, force=force
    )
    projected = len(chunks)
    if projected > max_chunks and not i_know:
        raise ValueError(
            f"Projected {projected} chunks exceeds --max-chunks={max_chunks}. "
            "Narrow --days or re-run with --i-know."
        )
    if not quiet:
        print(f"projected_chunks={projected} max={max_chunks} days={days} dry_run={dry_run}")
    counts = upload(chunks, dry_run=dry_run)
    if not dry_run and command in {"codex", "cursor", "sync"}:
        save_state(state)
    if not quiet:
        print(json.dumps(counts, sort_keys=True))
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["chatgpt", "codex", "cursor", "sync"])
    parser.add_argument("paths", nargs="*", type=Path)
    parser.add_argument("--env-file", type=Path,
                        default=Path.home() / ".config/same-chat-handoffs/shared-memory.env")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS,
                        help="Only ingest content newer than this many days (0 = no window).")
    parser.add_argument("--max-chunks", type=int, default=DEFAULT_MAX_CHUNKS)
    parser.add_argument("--i-know", action="store_true",
                        help="Allow imports that project above --max-chunks.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true", help="Ignore incremental sync state.")
    args = parser.parse_args(argv)
    try:
        run_ingest(
            args.command,
            args.paths,
            env_file=args.env_file,
            days=args.days,
            max_chunks=args.max_chunks,
            dry_run=args.dry_run,
            force=args.force,
            i_know=args.i_know,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError) as exc:
        raise SystemExit(str(exc)) from None
