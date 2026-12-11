"""Register shared-memory as a remote MCP URL (universal) into Cursor or Codex.

Default transport is HTTPS Streamable HTTP at:
  {SHARED_MEMORY_URL}/mcp/{SHARED_MEMORY_TOKEN}

Same URL works for ChatGPT plugins (No authentication), Cursor, Codex, Claude, etc.
Use --stdio only for hosts that cannot speak remote MCP.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(ROOT))
from peer import atomic_write  # noqa: E402

CONNECTOR = ROOT / "connector.py"
VENV_PYTHON = PROJECT / ".venv/bin/python"
KEY = "shared-memory"
LEGACY_KEYS = ("shared-project-memory", "same-chat-handoffs")
HEX64 = re.compile(r"^[a-f0-9]{64}$")


def load_env(path: Path) -> dict[str, str]:
    values = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def require_origin(url: str) -> str:
    parts = urlsplit(url.rstrip("/"))
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.path
        or parts.query
        or parts.fragment
        or parts.username
        or parts.password
    ):
        raise ValueError("SHARED_MEMORY_URL must be an HTTPS origin with no path.")
    return f"https://{parts.hostname}" + (f":{parts.port}" if parts.port else "")


def mcp_plugin_url(env: dict[str, str]) -> str:
    origin = require_origin(env["SHARED_MEMORY_URL"])
    memory = env["SHARED_MEMORY_TOKEN"]
    if not HEX64.fullmatch(memory):
        raise ValueError("SHARED_MEMORY_TOKEN must be 64 lowercase hex characters.")
    return f"{origin}/mcp/{memory}"


def build_remote_entry(env: dict[str, str]) -> dict:
    """Universal remote MCP (path-token). No Bearer header required."""
    return {"url": mcp_plugin_url(env)}


def build_stdio_entry(env: dict[str, str]) -> dict:
    origin = require_origin(env["SHARED_MEMORY_URL"])
    memory = env["SHARED_MEMORY_TOKEN"]
    if not HEX64.fullmatch(memory):
        raise ValueError("SHARED_MEMORY_TOKEN must be 64 lowercase hex characters.")
    python = env.get("PYTHON") or os.environ.get("PYTHON") or (
        str(VENV_PYTHON) if VENV_PYTHON.is_file() else sys.executable
    )
    return {
        "command": python,
        "args": [str(CONNECTOR)],
        "env": {
            "SHARED_MEMORY_URL": origin,
            "SHARED_MEMORY_TOKEN": memory,
        },
    }


def _remove_legacy_json(servers: dict) -> list[str]:
    removed = []
    for key in LEGACY_KEYS:
        if key in servers:
            del servers[key]
            removed.append(key)
    return removed


def _strip_codex_server(text: str, name: str) -> tuple[str, bool]:
    marker = f"[mcp_servers.{name}]"
    if marker not in text:
        return text, False
    start = text.index(marker)
    rest = text[start + len(marker) :]
    next_table = re.search(r"\n\[mcp_servers\.[^\]]+\]", rest)
    end = start + len(marker) + (next_table.start() if next_table else len(rest))
    # Include nested .env table if it immediately follows (legacy stdio).
    if next_table and rest[next_table.start() :].startswith(f"\n[mcp_servers.{name}.env]"):
        rest2 = rest[next_table.end() :]
        next2 = re.search(r"\n\[mcp_servers\.[^\]]+\]", rest2)
        end = start + len(marker) + next_table.end() + (next2.start() if next2 else len(rest2))
    return text[:start] + text[end:].lstrip("\n"), True


def install(kind: str, path: Path, entry: dict) -> str:
    if path.is_symlink():
        raise ValueError(f"Refusing to replace symlink: {path}")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    before = path.read_bytes() if path.exists() else b""
    removed: list[str] = []
    remote = "url" in entry

    if kind == "codex":
        text = before.decode() if before else ""
        for legacy in LEGACY_KEYS:
            while True:
                text, hit = _strip_codex_server(text, legacy)
                if not hit:
                    break
                removed.append(legacy)
        cfg = tomllib.loads(text) if text.strip() else {}
        servers = cfg.setdefault("mcp_servers", {})
        old = servers.get(KEY)
        if remote:
            table = f"[mcp_servers.{KEY}]\nurl = {json.dumps(entry['url'])}\n"
        else:
            table = (
                f"[mcp_servers.{KEY}]\n"
                f'command = {json.dumps(entry["command"])}\n'
                f'args = {json.dumps(entry["args"])}\n'
                f"[mcp_servers.{KEY}.env]\n"
                + "\n".join(f"{k} = {json.dumps(v)}" for k, v in entry["env"].items())
                + "\n"
            )
        text2, _ = _strip_codex_server(text, KEY)
        after = (text2.rstrip() + ("\n\n" if text2.strip() else "") + table).encode()
        if old == entry and not removed:
            return "already registered"
    else:
        cfg = json.loads(before or b"{}")
        servers = cfg.setdefault("mcpServers", {})
        removed = _remove_legacy_json(servers)
        old = servers.get(KEY)
        if old == entry and not removed:
            return "already registered"
        # Allow stdio ↔ remote upgrades under the same name.
        servers[KEY] = entry
        after = (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode()

    if (path.read_bytes() if path.exists() else b"") != before:
        raise ValueError("Client config changed concurrently; retry.")
    atomic_write(path, after)
    suffix = f" (removed {', '.join(dict.fromkeys(removed))})" if removed else ""
    if old == entry:
        return "cleaned" + suffix if removed else "already registered"
    return ("upgraded" if old else "registered") + suffix


def install_autosync() -> None:
    """Hourly LaunchAgent + ChatGPT drop folder. Best-effort; never fail register."""
    try:
        from autosync import ensure_inbox, install_launch_agent
        from chatgpt_live import session_ready

        plist = install_launch_agent()
        inbox = ensure_inbox()
        print(f"autosync {plist}")
        print(f"inbox {inbox}")
        if session_ready():
            print("chatgpt session ready")
        else:
            print("chatgpt session missing — run: .venv/bin/python hosted/chatgpt_live.py login")
    except Exception as exc:
        print(f"autosync skipped: {exc}", file=sys.stderr)


def write_plugin_url(env: dict[str, str]) -> Path:
    path = Path.home() / ".config/same-chat-handoffs/chatgpt-plugin-url.txt"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    url = mcp_plugin_url(env)
    path.write_text(url + "\n")
    path.chmod(0o600)
    return path


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", choices=["cursor", "codex"])
    parser.add_argument(
        "--env-file",
        type=Path,
        required=True,
        help="Local file with SHARED_MEMORY_URL and SHARED_MEMORY_TOKEN. Never commit it.",
    )
    parser.add_argument(
        "--stdio",
        action="store_true",
        help="Use local STDIO connector instead of the universal remote MCP URL.",
    )
    parser.add_argument(
        "--no-autosync",
        action="store_true",
        help="Skip installing the hourly LaunchAgent and Inbox folder.",
    )
    args = parser.parse_args(argv)
    env_path = args.env_file.expanduser().resolve(strict=True)
    if env_path.stat().st_mode & 0o077:
        raise ValueError(f"Tighten permissions on {env_path} to 600 before registering.")
    env = load_env(env_path)
    entry = build_stdio_entry(env) if args.stdio else build_remote_entry(env)
    paths = {
        "cursor": Path.home() / ".cursor/mcp.json",
        "codex": Path.home() / ".codex/config.toml",
    }
    print(args.client, install(args.client, paths[args.client], entry))
    plugin = write_plugin_url(env)
    print(f"plugin_url {plugin}")
    print(f"mcp {mcp_plugin_url(env).rsplit('/', 1)[0]}/<token>")
    if not args.no_autosync:
        install_autosync()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError) as exc:
        raise SystemExit(str(exc)) from None
