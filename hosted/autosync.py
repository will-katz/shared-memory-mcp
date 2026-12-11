"""Background / scheduled ingest for non-technical use.

- Syncs local Codex + Cursor sessions into shared memory
- Continuously pulls ChatGPT history after one browser login (chatgpt_live)
- Still auto-imports ChatGPT export ZIPs dropped in the Inbox folder
- Safe to run often: incremental state + throttle
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(ROOT))

from ingest import DEFAULT_DAYS, DEFAULT_MAX_CHUNKS, run_ingest  # noqa: E402

CONFIG = Path.home() / ".config/same-chat-handoffs"
ENV_FILE = CONFIG / "shared-memory.env"
INBOX = Path.home() / "Documents" / "Shared Memory Inbox"
DONE = INBOX / "Processed"
LOG = CONFIG / "autosync.log"
LAST_RUN = CONFIG / "autosync-last.json"
LOCK = CONFIG / "autosync.lock"
LABEL = "com.same-chat-handoffs.shared-memory-autosync"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
MIN_INTERVAL_SEC = 30 * 60  # at most every 30 minutes from connector kicks
# Keep first/hourly runs snappy for non-technical use; remaining history catches up next hours.
AUTO_MAX_CHUNKS = 400


def _log(message: str) -> None:
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    line = f"{datetime.now(timezone.utc).isoformat()} {message}\n"
    with LOG.open("a") as fh:
        fh.write(line)


def ensure_inbox() -> Path:
    INBOX.mkdir(parents=True, exist_ok=True)
    DONE.mkdir(parents=True, exist_ok=True)
    readme = INBOX / "README.txt"
    readme.write_text(
        "Shared Memory Inbox\n"
        "===================\n\n"
        "Normal path: ChatGPT syncs automatically after a one-time browser login\n"
        "(shared-memory opens a window; sign in to chatgpt.com once).\n\n"
        "Optional fallback: drop a ChatGPT data-export ZIP here.\n"
        "Processed files move into the Processed folder.\n"
    )
    return INBOX


def _last_run_at() -> float:
    try:
        data = json.loads(LAST_RUN.read_text())
        return float(data.get("unix") or 0)
    except (OSError, ValueError, json.JSONDecodeError, TypeError):
        return 0.0


def _mark_run(summary: dict) -> None:
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = {"unix": time.time(), "at": datetime.now(timezone.utc).isoformat(), **summary}
    tmp = LAST_RUN.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, LAST_RUN)


def process_inbox_zips() -> list[dict]:
    ensure_inbox()
    results = []
    for path in sorted(INBOX.glob("*.zip")):
        try:
            counts = run_ingest(
                "chatgpt",
                [path],
                env_file=ENV_FILE,
                days=DEFAULT_DAYS,
                max_chunks=DEFAULT_MAX_CHUNKS,
                i_know=True,
                quiet=True,
            )
            dest = DONE / f"{path.stem}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}{path.suffix}"
            shutil.move(str(path), str(dest))
            results.append({"file": path.name, "ok": True, **counts})
            _log(f"inbox imported {path.name} -> {counts}")
        except Exception as exc:
            results.append({"file": path.name, "ok": False, "error": str(exc)[:200]})
            _log(f"inbox failed {path.name}: {exc}")
    return results


def _acquire_lock() -> int | None:
    """Exclusive lock so LaunchAgent + connector kicks don't race."""
    import fcntl

    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    os.write(fd, f"{os.getpid()}\n".encode())
    return fd


def _release_lock(fd: int | None) -> None:
    if fd is None:
        return
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def run_once(*, force: bool = False) -> dict:
    """Sync local sessions + any Inbox ZIPs. Returns a summary dict."""
    if not ENV_FILE.is_file():
        return {"ok": False, "error": "missing env file"}
    now = time.time()
    if not force and now - _last_run_at() < MIN_INTERVAL_SEC:
        return {"ok": True, "skipped": "throttled"}
    lock_fd = _acquire_lock()
    if lock_fd is None:
        return {"ok": True, "skipped": "locked"}
    try:
        ensure_inbox()
        summary: dict = {"ok": True, "local": {}, "inbox": []}
        try:
            summary["local"] = run_ingest(
                "sync",
                env_file=ENV_FILE,
                days=DEFAULT_DAYS,
                max_chunks=AUTO_MAX_CHUNKS // 2,
                quiet=True,
            )
            _log(f"local sync {summary['local']}")
        except Exception as exc:
            summary["local"] = {"error": str(exc)[:200]}
            _log(f"local sync failed: {exc}")
        try:
            from chatgpt_live import session_ready, sync_into_memory

            if session_ready():
                summary["chatgpt"] = sync_into_memory(
                    env_file=ENV_FILE,
                    days=DEFAULT_DAYS,
                    max_chunks=AUTO_MAX_CHUNKS,
                    quiet=True,
                )
                _log(f"chatgpt live {summary['chatgpt']}")
            else:
                summary["chatgpt"] = {"ok": False, "error": "no_session"}
                _log("chatgpt live skipped: no session (run hosted/chatgpt_live.py login)")
        except Exception as exc:
            summary["chatgpt"] = {"error": str(exc)[:200]}
            _log(f"chatgpt live failed: {exc}")
        summary["inbox"] = process_inbox_zips()
        try:
            from connector import call
            from ingest import apply_env_file

            apply_env_file(ENV_FILE)
            summary["evict"] = call("evict", {})
            _log(f"evict {summary['evict']}")
        except Exception as exc:
            summary["evict"] = {"error": str(exc)[:200]}
            _log(f"evict failed: {exc}")
        _mark_run({
            "local": summary.get("local"),
            "chatgpt": summary.get("chatgpt"),
            "evict": summary.get("evict"),
            "inbox_files": len(summary.get("inbox") or []),
        })
        return summary
    finally:
        _release_lock(lock_fd)


def install_launch_agent() -> Path:
    """Install an hourly macOS LaunchAgent. Idempotent."""
    python = PROJECT / ".venv/bin/python"
    if not python.is_file():
        python = Path(sys.executable)
    ensure_inbox()
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{python}</string>
    <string>{ROOT / "autosync.py"}</string>
    <string>--once</string>
  </array>
  <key>StartInterval</key>
  <integer>3600</integer>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>{CONFIG / "autosync.stdout.log"}</string>
  <key>StandardErrorPath</key>
  <string>{CONFIG / "autosync.stderr.log"}</string>
  <key>WorkingDirectory</key>
  <string>{PROJECT}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PLAYWRIGHT_BROWSERS_PATH</key>
    <string>{CONFIG / "ms-playwright"}</string>
  </dict>
</dict>
</plist>
"""
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_text(plist)
    # Best-effort load; ignore failures in restricted environments.
    os.system(f'launchctl bootout gui/$(id -u) "{PLIST}" >/dev/null 2>&1')
    os.system(f'launchctl bootstrap gui/$(id -u) "{PLIST}" >/dev/null 2>&1')
    os.system(f'launchctl enable gui/$(id -u)/{LABEL} >/dev/null 2>&1')
    os.system(f'launchctl kickstart -k gui/$(id -u)/{LABEL} >/dev/null 2>&1')
    _log("launch agent installed")
    return PLIST


def kick_background() -> None:
    """Non-blocking sync for connector startup."""
    import threading

    def worker():
        try:
            run_once(force=False)
        except Exception:
            _log("background kick failed\n" + traceback.format_exc())

    threading.Thread(target=worker, name="shared-memory-autosync", daemon=True).start()


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Run one sync cycle and exit.")
    parser.add_argument("--install", action="store_true", help="Install the hourly LaunchAgent.")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    if args.install:
        path = install_launch_agent()
        print(f"installed {path}")
        print(f"inbox {ensure_inbox()}")
    if args.once or not args.install:
        summary = run_once(force=args.force or args.once)
        print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        _log(f"fatal: {exc}")
        raise SystemExit(str(exc)) from None
