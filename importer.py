"""Explicit, offline import only. No chat/Messages API or background capture."""
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from memory import digest, split_text


def conversations(path):
    p = Path(path)
    if p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p) as z:
            names = sorted(n for n in z.namelist()
                           if re.fullmatch(r"conversations(?:[-_]\d+)?\.json", Path(n).name))
            if not names:
                raise ValueError("No conversations JSON in export.")
            for name in names:
                with z.open(name) as f:
                    yield from decode(json.load(f))
    else:
        yield from decode(json.loads(p.read_bytes()))


def decode(data):
    if isinstance(data, dict):
        data = data.get("conversations", [data])
    if not isinstance(data, list):
        raise ValueError("Expected a ChatGPT conversation list.")
    for chat in data:
        if not isinstance(chat, dict) or not isinstance(chat.get("mapping"), dict):
            raise ValueError("Invalid conversation mapping.")
        yield chat


def thread_id(chat):
    key = chat.get("conversation_id") or chat.get("id")
    if not isinstance(key, str) or not key:
        raise ValueError("Conversation has no ID.")
    return key


def active_nodes(chat):
    nodes = chat["mapping"]
    if not nodes:
        return []
    current = chat.get("current_node")
    if current is None:
        parents = {v.get("parent") for v in nodes.values()}
        leaves = set(nodes) - parents
        if len(leaves) != 1:
            raise ValueError("Ambiguous branches; export has no selected current_node.")
        current = leaves.pop()
    seen, active = set(), []
    while current is not None:
        if current not in nodes or current in seen:
            raise ValueError("Invalid parent chain.")
        seen.add(current)
        node = nodes[current]
        if node.get("message"):
            active.append((current, node["message"]))
        current = node.get("parent")
    return reversed(active)


def rows_for(chat):
    tid = thread_id(chat)
    for key, msg in active_nodes(chat):
        role = (msg.get("author") or {}).get("role")
        if role not in {"user", "assistant"} or (msg.get("metadata") or {}).get("is_visually_hidden_from_conversation"):
            continue
        content = msg.get("content") or {}
        if content.get("content_type") not in {"text", "multimodal_text"}:
            continue
        parts = content.get("parts") or []
        text = "\n".join(p for p in parts if isinstance(p, str))
        date = msg.get("create_time")
        date = datetime.fromtimestamp(date, timezone.utc).isoformat() if isinstance(date, (float, int)) else "unknown"
        mid = str(msg.get("id") or key)
        source = f"https://chatgpt.com/c/{quote(tid, safe='')}#{quote(mid, safe='')}"
        for i, excerpt in enumerate(split_text(text)):
            yield dict(id="gpt-" + digest(f"{tid}:{mid}:{i}:{excerpt}"), speaker=role,
                       date=date, source=source, text=excerpt)


def ingest(store, path, selected=None):
    """selected=None explicitly means all; each conversation commits atomically."""
    seen = set()
    changed = 0
    for chat in conversations(path):
        tid = thread_id(chat)
        if selected is not None and tid not in selected:
            continue
        rows = list(rows_for(chat))
        changed += store.replace_thread("gpt:" + tid, rows, digest(json.dumps(rows, sort_keys=True)))
        seen.add(tid)
    if selected and selected - seen:
        raise ValueError(f"{len(selected - seen)} selected thread(s) not found; previously imported threads are intact.")
    return {"matched_threads": len(seen), "updated_threads": changed}
