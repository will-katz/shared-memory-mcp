/**
 * Client-side decrypt for MCP recall hits that carry encrypted sync rows.
 * Lambda returns ciphertext + iv in structured fields; plaintext never leaves without the workspace key.
 */
import { decryptAesGcm, keyFromBase64 } from "./sync-crypto.mjs";

/**
 * @param {object} hit - recall result row
 * @param {string|Buffer} workspaceKey - base64 string or 32-byte Buffer
 * @returns {object} hit with `text` decrypted when encrypted
 */
export function decryptRecallHit(hit, workspaceKey) {
  if (!hit || !hit.encrypted) return hit;
  const key = typeof workspaceKey === "string" ? keyFromBase64(workspaceKey) : workspaceKey;
  const iv = hit.iv || hit.sync_meta?.iv;
  const ciphertext = hit.ciphertext || (hit.text && hit.text !== "[encrypted]" ? hit.text : null);
  if (!iv || !ciphertext) {
    return { ...hit, decrypt_error: "missing iv or ciphertext" };
  }
  try {
    const text = decryptAesGcm(ciphertext, iv, key);
    return { ...hit, text, decrypted: true };
  } catch (err) {
    return { ...hit, decrypt_error: "decrypt failed", text: "[encrypted]" };
  }
}

export function decryptRecallResults(payload, workspaceKey) {
  if (!payload?.results) return payload;
  return {
    ...payload,
    results: payload.results.map((hit) => decryptRecallHit(hit, workspaceKey)),
  };
}
