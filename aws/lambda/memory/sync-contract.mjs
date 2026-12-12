/** Versioned Secure Universal Memory Sync contract (v1). */

export const CONTRACT_VERSION = "1";
export const EMBED_MODEL = "sync-embed-v1";
export const EMBED_DIM = 1024;
export const CRYPTO_SUITE = "AES-256-GCM";

export const MAX_BATCH_BYTES = 256 * 1024;
export const MAX_BATCH_ROWS = 50;
export const MAX_REQ_PER_MIN = 12;
export const MAX_BATCHES_PER_HOUR = 60;
export const MAX_CIPHERTEXT_B64 = 4096;
export const MAX_ID_LEN = 350;
export const PAIRING_TTL_MS = 15 * 60 * 1000;
export const SESSION_TTL_MS = 24 * 60 * 60 * 1000;
export const OVERLAP_MINUTES = 30;

export const FORBIDDEN_CLEARTEXT_KEYS = new Set([
  "text",
  "passage",
  "plaintext",
  "message_text",
  "body",
  "content",
]);

export function assertNoCleartextFields(obj, path = "$") {
  if (!obj || typeof obj !== "object") return;
  if (Array.isArray(obj)) {
    obj.forEach((item, i) => assertNoCleartextFields(item, `${path}[${i}]`));
    return;
  }
  for (const [key, value] of Object.entries(obj)) {
    if (FORBIDDEN_CLEARTEXT_KEYS.has(key)) {
      throw new Error(`Cleartext field forbidden: ${path}.${key}`);
    }
    if (value && typeof value === "object") {
      assertNoCleartextFields(value, `${path}.${key}`);
    }
  }
}

export function canonicalChunk(chunk) {
  const keys = Object.keys(chunk).sort();
  const out = {};
  for (const k of keys) out[k] = chunk[k];
  return out;
}

export function canonicalPayload(chunks) {
  const sorted = [...chunks].map(canonicalChunk).sort((a, b) => {
    const ai = String(a.id || "");
    const bi = String(b.id || "");
    return ai < bi ? -1 : ai > bi ? 1 : 0;
  });
  return JSON.stringify(sorted);
}

export function isSyncMemoryId(id) {
  return typeof id === "string" && id.startsWith("sync:");
}

export function validateChunkShape(chunk) {
  if (!chunk || typeof chunk !== "object") return "chunk must be an object";
  if (typeof chunk.id !== "string" || !chunk.id.startsWith("sync:") || chunk.id.length > MAX_ID_LEN) {
    return "invalid chunk id";
  }
  if (typeof chunk.ciphertext !== "string" || !chunk.ciphertext || chunk.ciphertext.length > MAX_CIPHERTEXT_B64) {
    return "invalid ciphertext";
  }
  if (typeof chunk.iv !== "string" || !chunk.iv || chunk.iv.length > 64) {
    return "invalid iv";
  }
  if (typeof chunk.content_hash !== "string" || !/^[a-f0-9]{64}$/.test(chunk.content_hash)) {
    return "invalid content_hash";
  }
  if (chunk.embed_model !== EMBED_MODEL) return "unsupported embed_model";
  if (!Array.isArray(chunk.embedding) || chunk.embedding.length !== EMBED_DIM) {
    return "invalid embedding";
  }
  for (const n of chunk.embedding) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "non-finite embedding";
  }
  if (typeof chunk.chunk_index !== "number" || !Number.isInteger(chunk.chunk_index) || chunk.chunk_index < 0) {
    return "invalid chunk_index";
  }
  if (chunk.note_key != null && (typeof chunk.note_key !== "string" || chunk.note_key.length > 200)) {
    return "invalid note_key";
  }
  if (typeof chunk.revision !== "number" || !Number.isInteger(chunk.revision) || chunk.revision < 1) {
    return "invalid revision";
  }
  return null;
}

export function validateBatch(batch) {
  if (!batch || typeof batch !== "object") return "batch must be an object";
  if (batch.contract_version !== CONTRACT_VERSION) return "unsupported contract_version";
  if (typeof batch.batch_id !== "string" || batch.batch_id.length < 8 || batch.batch_id.length > 128) {
    return "invalid batch_id";
  }
  if (typeof batch.digest !== "string" || !/^[a-f0-9]{64}$/.test(batch.digest)) {
    return "invalid digest";
  }
  if (typeof batch.connection_id !== "string" || batch.connection_id.length < 8 || batch.connection_id.length > 128) {
    return "invalid connection_id";
  }
  if (typeof batch.cutoff !== "string" || !batch.cutoff) return "invalid cutoff";
  if (!Array.isArray(batch.chunks)) return "chunks required";
  if (batch.chunks.length === 0) return "chunks empty";
  if (batch.chunks.length > MAX_BATCH_ROWS) return "too many chunks";
  if (!batch.expected_counts || typeof batch.expected_counts !== "object") {
    return "expected_counts required";
  }
  try {
    assertNoCleartextFields(batch);
  } catch (err) {
    return err.message;
  }
  for (const chunk of batch.chunks) {
    const err = validateChunkShape(chunk);
    if (err) return err;
  }
  return null;
}
