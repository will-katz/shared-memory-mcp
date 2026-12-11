"""Unit tests for hosted shared-memory registration."""
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path

from hosted import register


class HostedRegister(unittest.TestCase):
    def test_origin_rejects_paths_and_http(self):
        with self.assertRaises(ValueError):
            register.require_origin("http://example.com")
        with self.assertRaises(ValueError):
            register.require_origin("https://example.com/recall")
        self.assertEqual(register.require_origin("https://example.com/"), "https://example.com")

    def test_build_entry_strips_handoff_token(self):
        memory = secrets.token_bytes(32).hex()
        handoff = secrets.token_bytes(32).hex()
        entry = register.build_entry({
            "SHARED_MEMORY_URL": "https://instinct-bridge.example.workers.dev",
            "SHARED_MEMORY_TOKEN": memory,
            "SHARED_HANDOFF_TOKEN": handoff,
        })
        self.assertEqual(entry["args"], [str(register.CONNECTOR)])
        self.assertEqual(entry["env"]["SHARED_MEMORY_TOKEN"], memory)
        self.assertNotIn("SHARED_HANDOFF_TOKEN", entry["env"])
        self.assertEqual(register.KEY, "shared-memory")

    def test_cursor_install_removes_legacy(self):
        memory = secrets.token_bytes(32).hex()
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / "memory.env"
            env_path.write_text(
                "SHARED_MEMORY_URL=https://instinct-bridge.example.workers.dev\n"
                f"SHARED_MEMORY_TOKEN={memory}\n"
            )
            os.chmod(env_path, 0o600)
            entry = register.build_entry(register.load_env(env_path))
            cfg = Path(tmp) / "mcp.json"
            cfg.write_text(json.dumps({
                "mcpServers": {
                    "same-chat-handoffs": {"command": "x", "args": ["y"]},
                    "shared-project-memory": {"command": "x", "args": ["y"]},
                }
            }))
            result = register.install("cursor", cfg, entry)
            self.assertIn("registered", result)
            servers = json.loads(cfg.read_text())["mcpServers"]
            self.assertIn("shared-memory", servers)
            self.assertNotIn("same-chat-handoffs", servers)
            self.assertNotIn("shared-project-memory", servers)
            self.assertNotIn("SHARED_HANDOFF_TOKEN", servers["shared-memory"]["env"])


if __name__ == "__main__":
    unittest.main()
