/**
 * Workspace-key helpers for Secure Universal Memory Sync (Node / tests / MCP decrypt).
 * Server stores only key_fingerprint — never the raw key.
 */
import { createHash, createCipheriv, createDecipheriv, randomBytes } from "node:crypto";

export function generateWorkspaceKey() {
  return randomBytes(32);
}

export function keyFingerprint(keyBytes) {
  return createHash("sha256").update(keyBytes).digest("hex");
}

export function keyFromBase64(b64) {
  const buf = Buffer.from(b64, "base64");
  if (buf.length !== 32) throw new Error("workspace key must be 32 bytes");
  return buf;
}

export function keyToBase64(keyBytes) {
  return Buffer.from(keyBytes).toString("base64");
}

export function encryptAesGcm(plaintext, keyBytes) {
  const iv = randomBytes(12);
  const cipher = createCipheriv("aes-256-gcm", keyBytes, iv);
  const enc = Buffer.concat([cipher.update(String(plaintext), "utf8"), cipher.final()]);
  const tag = cipher.getAuthTag();
  return {
    iv: iv.toString("base64"),
    ciphertext: Buffer.concat([enc, tag]).toString("base64"),
  };
}

export function decryptAesGcm(ciphertextB64, ivB64, keyBytes) {
  const raw = Buffer.from(ciphertextB64, "base64");
  if (raw.length < 17) throw new Error("ciphertext too short");
  const tag = raw.subarray(raw.length - 16);
  const data = raw.subarray(0, raw.length - 16);
  const iv = Buffer.from(ivB64, "base64");
  const decipher = createDecipheriv("aes-256-gcm", keyBytes, iv);
  decipher.setAuthTag(tag);
  return Buffer.concat([decipher.update(data), decipher.final()]).toString("utf8");
}

export function contentHash(plaintext) {
  return createHash("sha256").update(String(plaintext), "utf8").digest("hex");
}
