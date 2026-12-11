"""Merge just this stdio entry into an existing client config. Never print secrets."""
import argparse
import json
import os
import tomllib
from pathlib import Path

from handoffs import host_config, project, STATE
from peer import atomic_write


def install(kind, path, name):
    project(STATE, name)
    if path.is_symlink():
        raise ValueError(f"Refusing to replace symlink: {path}")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    before = path.read_bytes() if path.exists() else b""
    key = "same-chat-handoffs"
    entry = host_config(name)["mcpServers"][key]
    legacy = {**entry, "args": entry["args"][:-1]}
    if kind == "codex":
        cfg = tomllib.loads(before.decode())
        old = cfg.get("mcp_servers", {}).get(key)
        def table(value):
            return ("[mcp_servers.same-chat-handoffs]\n" + "\n".join(
                f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in value.items()) + "\n").encode()
        if old == legacy:
            if before.count(table(legacy)) != 1:
                raise ValueError("Customized TOML formatting; add --codex-handoffs to the existing connector args.")
            after = before.replace(table(legacy), table(entry), 1)
        else:
            after = before + b"\n" + table(entry)
        if old is None or old == legacy:
            assert tomllib.loads(after.decode())["mcp_servers"][key] == entry
    else:
        cfg = json.loads(before or b"{}")
        servers = cfg.setdefault("mcpServers", {})
        old = servers.get(key)
        servers[key] = entry
        after = (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode()
    if old == entry:
        return "already registered"
    if old is not None and old != legacy:
        raise ValueError("A different connector already uses this name; existing config left untouched.")
    if (path.read_bytes() if path.exists() else b"") != before:
        raise ValueError("Client config changed concurrently; retry.")
    atomic_write(path, after)
    return "upgraded" if old else "registered"


if __name__ == "__main__":
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("client", choices=["cursor", "claude", "codex"])
    p.add_argument("--project", default="handoffs")
    args = p.parse_args()
    paths = {"cursor": ".cursor/mcp.json", "codex": ".codex/config.toml",
             "claude": "Library/Application Support/Claude/claude_desktop_config.json"}
    print(args.client, install(args.client, Path.home() / paths[args.client], args.project))
