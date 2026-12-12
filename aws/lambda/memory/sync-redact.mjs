/**
 * Client-side redaction for Secure Universal Memory Sync.
 * Runs before embed + AES-GCM so secrets never enter ciphertext or vectors.
 */

export const REDACTED = "[redacted]";

/** Patterns shared by Node tests and the inlined browser upload script. */
export const SENSITIVE_PATTERNS = [
  {
    id: "mcp-url",
    source: String.raw`https?:\/\/[^\s"'<>]+\/mcp\/[A-Za-z0-9_-]{16,}`,
    flags: "gi",
  },
  {
    id: "mcp-path",
    source: String.raw`(?<![\w])/mcp\/[A-Za-z0-9_-]{32,}`,
    flags: "gi",
  },
  {
    id: "bearer",
    source: String.raw`\bBearer\s+[A-Za-z0-9._\-+/=]{16,}`,
    flags: "gi",
  },
  {
    id: "shared-memory-env",
    source: String.raw`\bSHARED_MEMORY_(?:TOKEN|URL)\s*[=:]\s*\S+`,
    flags: "gi",
  },
  {
    id: "workspace-key",
    source: String.raw`\bsm_sync_workspace_key_b64\s*[=:]\s*\S+`,
    flags: "gi",
  },
  {
    id: "sync-session",
    source: String.raw`\bsm_sync_(?:session|csrf|connection)\s*[=:]\s*\S+`,
    flags: "gi",
  },
  {
    id: "x-sync-session",
    source: String.raw`\bX-Sync-Session\s*[:=]\s*\S+`,
    flags: "gi",
  },
  {
    id: "pairing-code",
    source: String.raw`\b(?:pairing[_\s-]?code|one[-\s]?time(?:\s+pairing)?\s+code)\s*[:=]?\s*[A-Za-z0-9_-]{16,}`,
    flags: "gi",
  },
  {
    id: "key-b64-json",
    source: String.raw`"key_b64"\s*:\s*"[^"]+"`,
    flags: "gi",
  },
  {
    id: "key-escrow-json",
    source: String.raw`"key_escrow"\s*:\s*"[^"]+"`,
    flags: "gi",
  },
  {
    id: "labeled-workspace-key",
    source: String.raw`\b(?:workspace[_\s-]?key|data[_\s-]?key)\s*[:=]\s*[A-Za-z0-9+/_-]{40,}={0,2}`,
    flags: "gi",
  },
  {
    id: "vault-link",
    source: String.raw`https?:\/\/[^\s"'<>]*(?:vault\.|\/vault\/|1password\.|bitwarden\.)[^\s"'<>]*`,
    flags: "gi",
  },
];

/**
 * @param {string} text
 * @returns {{ text: string, count: number }}
 */
export function redactSensitiveSyncText(text) {
  let out = String(text ?? "");
  let count = 0;
  for (const p of SENSITIVE_PATTERNS) {
    const re = new RegExp(p.source, p.flags);
    out = out.replace(re, () => {
      count += 1;
      return REDACTED;
    });
  }
  return { text: out, count };
}

/** True when redacted text still has enough non-secret content to be worth storing. */
export function isUsefulSyncText(text) {
  const stripped = String(text || "")
    .replace(/\[redacted\]/gi, "")
    .replace(/\s+/g, "");
  return stripped.length >= 12;
}

/** Browser-inline source (same patterns as Node). */
export function buildRedactClientJs() {
  return `
const REDACTED = ${JSON.stringify(REDACTED)};
const SENSITIVE_PATTERNS = ${JSON.stringify(SENSITIVE_PATTERNS)};
function redactSensitiveSyncText(text) {
  let out = String(text || "");
  let count = 0;
  for (const p of SENSITIVE_PATTERNS) {
    const re = new RegExp(p.source, p.flags);
    out = out.replace(re, function () { count += 1; return REDACTED; });
  }
  return { text: out, count: count };
}
function isUsefulSyncText(text) {
  const stripped = String(text || "").replace(/\\[redacted\\]/gi, "").replace(/\\s+/g, "");
  return stripped.length >= 12;
}
`;
}
