"""Continuous ChatGPT sync via the same backend API the web app uses.

OpenAI has no consumer history API. After a one-time browser login (our own
Playwright profile — we never read your Chrome cookie jar), hourly autosync
pulls recently updated conversations into shared memory.

Uses curl_cffi for Cloudflare-tolerant TLS. Session cookies live only under
~/.config/same-chat-handoffs/ (mode 600).
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(ROOT))

from importer import rows_for  # noqa: E402
from ingest import (  # noqa: E402
    DEFAULT_DAYS,
    clamp_source,
    clamp_text,
    load_state,
    save_state,
    within_window,
)

CONFIG = Path.home() / ".config/same-chat-handoffs"
SESSION = CONFIG / "chatgpt-session.json"
BROWSER_DIR = CONFIG / "chatgpt-browser"
BROWSERS_PATH = CONFIG / "ms-playwright"
STATE_KEY = "chatgpt_live"
BASE = "https://chatgpt.com"
# Per hourly run: newest conversations first; history catches up over days.
DEFAULT_MAX_CONVERSATIONS = 40
DEFAULT_DELAY = 0.75


def _ensure_browsers_env() -> None:
    """Pin Playwright browsers under our config dir (survives sandbox temp caches)."""
    BROWSERS_PATH.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(BROWSERS_PATH))


def session_ready() -> bool:
    if not SESSION.is_file():
        return False
    try:
        data = json.loads(SESSION.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    return bool(data.get("cookies") or data.get("session_token") or data.get("cookie"))


def _save_session(payload: dict) -> None:
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = SESSION.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, SESSION)


def login_interactive(*, timeout_sec: int = 600) -> dict:
    """Open a dedicated Chromium window. User logs into ChatGPT once; we keep the session."""
    _ensure_browsers_env()
    from playwright.sync_api import sync_playwright

    BROWSER_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(BROWSER_DIR),
            headless=False,
            viewport={"width": 1100, "height": 800},
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(BASE, wait_until="domcontentloaded")
        deadline = time.time() + timeout_sec
        access = None
        while time.time() < deadline:
            try:
                access = page.evaluate(
                    """async () => {
                      const r = await fetch('/api/auth/session', {credentials:'include'});
                      if (!r.ok) return null;
                      const j = await r.json();
                      return j && j.accessToken ? j : null;
                    }"""
                )
            except Exception:
                access = None
            if access and access.get("accessToken"):
                break
            time.sleep(1.5)
        if not (access and access.get("accessToken")):
            context.close()
            raise TimeoutError(
                "Timed out waiting for ChatGPT login. Keep the window open, sign in, then retry."
            )
        storage = context.storage_state()
        context.close()

    cookies = storage.get("cookies") or []
    session_token = None
    for c in cookies:
        if c.get("name") == "__Secure-next-auth.session-token":
            session_token = c.get("value")
            break
    # Prefer reconstituting the full cookie header for reliability.
    cookie_header = "; ".join(
        f"{c['name']}={c['value']}"
        for c in cookies
        if "chatgpt.com" in (c.get("domain") or "")
        or (c.get("domain") or "").endswith("openai.com")
    )
    user = (access.get("user") or {}) if isinstance(access, dict) else {}
    payload = {
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "expires": access.get("expires"),
        "user_email": user.get("email"),
        "user_name": user.get("name"),
        "session_token": session_token,
        "cookie": cookie_header or None,
        "cookies": cookies,
        "device_id": str(uuid.uuid4()),
    }
    _save_session(payload)
    return {"ok": True, "email": user.get("email"), "name": user.get("name")}


class ChatGPTSession:
    def __init__(self, cfg: dict | None = None):
        from curl_cffi import requests

        self.cfg = cfg or json.loads(SESSION.read_text())
        self.delay = float(self.cfg.get("delay") or DEFAULT_DELAY)
        self.s = requests.Session(impersonate=self.cfg.get("impersonate") or "chrome")
        self.s.headers.update(
            {
                "Accept": "application/json",
                "Referer": BASE + "/",
                "Origin": BASE,
                "oai-device-id": self.cfg.get("device_id") or str(uuid.uuid4()),
                "oai-language": "en-US",
            }
        )
        if self.cfg.get("cookie"):
            self.s.headers["Cookie"] = self.cfg["cookie"]
        elif self.cfg.get("session_token"):
            self.s.cookies.set(
                "__Secure-next-auth.session-token",
                self.cfg["session_token"],
                domain="chatgpt.com",
            )
        elif self.cfg.get("cookies"):
            parts = []
            for c in self.cfg["cookies"]:
                name, value = c.get("name"), c.get("value")
                if name and value is not None:
                    parts.append(f"{name}={value}")
                    try:
                        self.s.cookies.set(name, value, domain=(c.get("domain") or "chatgpt.com").lstrip("."))
                    except Exception:
                        pass
            if parts:
                self.s.headers["Cookie"] = "; ".join(parts)
        else:
            raise ValueError("chatgpt-session.json has no cookies; run login first.")
        self.access_token = None

    def authenticate(self) -> dict:
        r = self.s.get(BASE + "/api/auth/session")
        if r.status_code != 200:
            raise RuntimeError(f"ChatGPT session HTTP {r.status_code}: cookie expired — run login again.")
        session = r.json()
        token = session.get("accessToken")
        if not token:
            raise RuntimeError("ChatGPT session expired — run login again.")
        self.access_token = token
        self.s.headers["Authorization"] = f"Bearer {token}"
        if self.cfg.get("account_id"):
            self.s.headers["chatgpt-account-id"] = self.cfg["account_id"]
        return session

    def get(self, path: str, params: dict | None = None) -> dict:
        for attempt in range(5):
            r = self.s.get(BASE + path, params=params)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 401 and attempt == 0:
                self.authenticate()
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(min(60, 5 * 2**attempt))
                continue
            raise RuntimeError(f"GET {path} -> HTTP {r.status_code}: {r.text[:200]}")
        raise RuntimeError(f"GET {path}: too many retries")

    def list_recent(self, limit: int) -> list[dict]:
        items: list[dict] = []
        offset = 0
        page = min(100, max(1, limit))
        while len(items) < limit:
            data = self.get(
                "/backend-api/conversations",
                {"offset": offset, "limit": page, "order": "updated"},
            )
            batch = data.get("items") or []
            if not batch:
                break
            items.extend(batch)
            offset += len(batch)
            if len(batch) < page:
                break
            time.sleep(self.delay)
        return items[:limit]

    def conversation(self, conv_id: str) -> dict:
        return self.get(f"/backend-api/conversation/{conv_id}")


def _to_epoch(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def chat_to_chunks(chat: dict, since: datetime | None, limit: int) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    tid = chat.get("conversation_id") or chat.get("id")
    for row in rows_for(chat):
        if not within_window(row.get("date"), since):
            continue
        text = clamp_text(row["text"])
        if len(text) < 40:
            continue
        mid = row.get("id") or "msg"
        source = clamp_source(f"chatgpt:{tid}:{mid}")
        out.append((source, text))
        if len(out) >= limit:
            break
    return out


def pull_chunks(
    *,
    days: int = DEFAULT_DAYS,
    max_chunks: int = 400,
    max_conversations: int = DEFAULT_MAX_CONVERSATIONS,
    force: bool = False,
) -> tuple[list[tuple[str, str]], dict]:
    """Fetch recently updated ChatGPT threads; skip unchanged ones via ingest-state."""
    if not session_ready():
        return [], {"skipped": "no_session"}
    from datetime import timedelta

    since = None if days <= 0 else datetime.now(timezone.utc) - timedelta(days=days)

    state = load_state()
    live = state.setdefault(STATE_KEY, {})
    known = live.setdefault("conversations", {})
    api = ChatGPTSession()
    api.authenticate()
    recent = api.list_recent(max_conversations)
    chunks: list[tuple[str, str]] = []
    fetched = skipped = errors = 0
    for item in recent:
        cid = item.get("id")
        if not cid:
            continue
        updated = _to_epoch(item.get("update_time"))
        prev = known.get(cid) if isinstance(known.get(cid), dict) else None
        if (
            not force
            and prev
            and updated is not None
            and abs(float(prev.get("update_time") or 0) - updated) < 1
        ):
            skipped += 1
            continue
        try:
            conv = api.conversation(cid)
            time.sleep(api.delay)
        except Exception:
            errors += 1
            continue
        # Ensure rows_for can see conversation_id
        if "conversation_id" not in conv and "id" in conv:
            conv = {**conv, "conversation_id": conv["id"]}
        part = chat_to_chunks(conv, since, max_chunks - len(chunks))
        chunks.extend(part)
        fetched += 1
        known[cid] = {
            "update_time": updated or conv.get("update_time"),
            "title": item.get("title") or conv.get("title"),
            "ingested_at": datetime.now(timezone.utc).isoformat(),
        }
        if len(chunks) >= max_chunks:
            break
    save_state(state)
    meta = {"fetched": fetched, "skipped": skipped, "errors": errors, "chunks": len(chunks)}
    return chunks, meta


def sync_into_memory(
    *,
    env_file: Path | None = None,
    days: int = DEFAULT_DAYS,
    max_chunks: int = 400,
    max_conversations: int = DEFAULT_MAX_CONVERSATIONS,
    force: bool = False,
    quiet: bool = True,
) -> dict:
    from ingest import apply_env_file, upload

    if not session_ready():
        return {"ok": False, "error": "no_session", "hint": "run chatgpt login"}
    apply_env_file(env_file or (CONFIG / "shared-memory.env"))
    chunks, meta = pull_chunks(
        days=days,
        max_chunks=max_chunks,
        max_conversations=max_conversations,
        force=force,
    )
    counts = upload(chunks, dry_run=False) if chunks else {
        "saved": 0,
        "merged": 0,
        "ignored": 0,
        "indexing": 0,
        "errors": 0,
        "planned": 0,
    }
    result = {"ok": True, **meta, **counts}
    if not quiet:
        print(json.dumps(result, sort_keys=True))
    return result


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show whether a ChatGPT session is saved.")
    sub.add_parser("login", help="Open a browser; log into ChatGPT once.")
    p_sync = sub.add_parser("sync", help="Pull recent ChatGPT threads into shared memory.")
    p_sync.add_argument("--force", action="store_true")
    p_sync.add_argument("--max-conversations", type=int, default=DEFAULT_MAX_CONVERSATIONS)
    p_sync.add_argument("--max-chunks", type=int, default=400)
    args = parser.parse_args(argv)

    if args.cmd == "status":
        if session_ready():
            data = json.loads(SESSION.read_text())
            print(json.dumps({
                "ok": True,
                "email": data.get("user_email"),
                "saved_at": data.get("saved_at"),
                "expires": data.get("expires"),
            }))
        else:
            print(json.dumps({"ok": False, "error": "no_session"}))
            raise SystemExit(1)
    elif args.cmd == "login":
        info = login_interactive()
        print(json.dumps(info))
    else:
        sync_into_memory(
            force=args.force,
            max_conversations=args.max_conversations,
            max_chunks=args.max_chunks,
            quiet=False,
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(str(exc)) from None
