/**
 * Local MCP-side decrypt for Secure Universal Memory Sync recall hits.
 *
 * Usage:
 *   import { decryptRecallResults } from "../aws/lambda/memory/mcp-decrypt.mjs";
 *   const keyB64 = process.env.SHARED_MEMORY_WORKSPACE_KEY_B64;
 *   const clear = decryptRecallResults(await recall(query), keyB64);
 *
 * A leaked MCP read token yields ciphertext only — not plaintext without this key.
 */
export { decryptRecallHit, decryptRecallResults } from "../aws/lambda/memory/mcp-decrypt.mjs";
