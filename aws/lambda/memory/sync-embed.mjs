/**
 * sync-embed-v1: local feature-hashing embedder (1024-d, L2-normalized).
 * Shared by browser upload page and Lambda query path for sync workspaces.
 * No Bedrock / network calls.
 */
import { createHash } from "node:crypto";
import { EMBED_DIM } from "./sync-contract.mjs";

function normalize(text) {
  return String(text || "")
    .normalize("NFKC")
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim();
}

function tokens(text) {
  return normalize(text)
    .split(/[^a-z0-9:*_+.-]+/)
    .filter((t) => t.length > 1);
}

function bucket(token, dim = EMBED_DIM) {
  const h = createHash("sha256").update(token).digest();
  const idx = h.readUInt32BE(0) % dim;
  const sign = h[4] & 1 ? 1 : -1;
  return { idx, sign };
}

/** @returns {number[]} length EMBED_DIM */
export function syncEmbedV1(text) {
  const vec = new Float64Array(EMBED_DIM);
  const toks = tokens(text);
  if (!toks.length) {
    // Tiny non-zero vector so cosine math stays defined.
    vec[0] = 1;
  } else {
    for (const t of toks) {
      const { idx, sign } = bucket(t);
      vec[idx] += sign;
      // Bigrams
      // (handled by iterating consecutive pairs below)
    }
    for (let i = 0; i < toks.length - 1; i++) {
      const { idx, sign } = bucket(`${toks[i]}_${toks[i + 1]}`);
      vec[idx] += sign * 0.5;
    }
  }
  let norm = 0;
  for (let i = 0; i < EMBED_DIM; i++) norm += vec[i] * vec[i];
  norm = Math.sqrt(norm) || 1;
  const out = new Array(EMBED_DIM);
  for (let i = 0; i < EMBED_DIM; i++) out[i] = vec[i] / norm;
  return out;
}

/** Browser-safe copy (no node:crypto) — kept in sync-page inline; this is Node. */
export function embeddingLooksNormalized(values, eps = 1e-2) {
  if (!Array.isArray(values) || values.length !== EMBED_DIM) return false;
  let n = 0;
  for (const v of values) {
    if (typeof v !== "number" || !Number.isFinite(v)) return false;
    n += v * v;
  }
  const len = Math.sqrt(n);
  return Math.abs(len - 1) < eps || len === 0;
}
