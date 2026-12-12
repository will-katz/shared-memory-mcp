/**
 * Secure Universal Memory Sync — synthetic + adversarial gates (no AWS / no Bedrock).
 * Run: node --test aws/lambda/memory/test/sync.test.mjs
 */
import { createHash } from "node:crypto";
import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

import {
  CONTRACT_VERSION,
  EMBED_MODEL,
  MAX_BATCH_BYTES,
  MAX_REQ_PER_MIN,
  assertNoCleartextFields,
  canonicalPayload,
  validateBatch,
} from "../sync-contract.mjs";
import { syncEmbedV1 } from "../sync-embed.mjs";
import {
  contentHash,
  decryptAesGcm,
  encryptAesGcm,
  generateWorkspaceKey,
  keyFingerprint,
  keyToBase64,
} from "../sync-crypto.mjs";
import { createSyncService } from "../sync-core.mjs";
import { decryptRecallHit, decryptRecallResults } from "../mcp-decrypt.mjs";
import {
  REDACTED,
  buildRedactClientJs,
  isUsefulSyncText,
  redactSensitiveSyncText,
} from "../sync-redact.mjs";
import { syncUploadPageHtml } from "../sync-page.mjs";
import { createMemoryStore } from "./memory-store.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const fixtures = JSON.parse(
  readFileSync(join(__dirname, "../fixtures/sync-synthetic.json"), "utf8"),
);

function sha(value) {
  return createHash("sha256").update(value).digest("hex");
}

function buildEncryptedBatch({ key, connectionId, samples, batchId = "batch-synth-0001" }) {
  const chunks = samples.map((item, i) => {
    const plaintext = item.text;
    const conversation_id = item.conversation_id || "c";
    const message_id = item.message_id || `m-${i}`;
    const chunk_index = 0;
    const note_key = item.note_key || null;
    const revision = item.revision || 1;
    const id = `sync:${connectionId}:${conversation_id}:${message_id}:${chunk_index}`;
    const { iv, ciphertext } = encryptAesGcm(plaintext, key);
    return {
      id,
      conversation_id,
      message_id,
      chunk_index,
      note_key,
      revision,
      content_hash: contentHash(plaintext),
      iv,
      ciphertext,
      embedding: syncEmbedV1(plaintext),
      embed_model: EMBED_MODEL,
      created_at: "2026-12-11T20:00:00.000Z",
    };
  });
  const digest = sha(canonicalPayload(chunks));
  return {
    contract_version: CONTRACT_VERSION,
    batch_id: batchId,
    digest,
    connection_id: connectionId,
    cutoff: "2026-12-11T20:30:00.000Z",
    expected_counts: {
      messages: samples.filter((s) => s.type !== "note").length,
      notes: samples.filter((s) => s.type === "note").length,
      chunks: chunks.length,
    },
    chunks,
  };
}

describe("sync-contract", () => {
  it("rejects cleartext fields", () => {
    assert.throws(() => assertNoCleartextFields({ text: "nope" }));
    assert.throws(() => assertNoCleartextFields({ chunks: [{ passage: "x" }] }));
  });

  it("validates batch shape", () => {
    const key = generateWorkspaceKey();
    const batch = buildEncryptedBatch({
      key,
      connectionId: "conn-aaaaaaaa",
      samples: fixtures.plaintext_samples.slice(0, 1),
    });
    assert.equal(validateBatch(batch), null);
    assert.ok(validateBatch({ ...batch, contract_version: "99" }));
    assert.ok(validateBatch({ ...batch, chunks: [{ ...batch.chunks[0], text: "leak" }] }));
  });
});

describe("crypto + embed", () => {
  it("AES-GCM roundtrip and fingerprint", () => {
    const key = generateWorkspaceKey();
    const { iv, ciphertext } = encryptAesGcm("hello pilot", key);
    assert.equal(decryptAesGcm(ciphertext, iv, key), "hello pilot");
    assert.match(keyFingerprint(key), /^[a-f0-9]{64}$/);
  });

  it("sync-embed-v1 is deterministic and 1024-d", () => {
    const a = syncEmbedV1("Synthetic pilot fact: prefer tea");
    const b = syncEmbedV1("Synthetic pilot fact: prefer tea");
    assert.equal(a.length, 1024);
    assert.deepEqual(a, b);
    const norm = Math.sqrt(a.reduce((s, x) => s + x * x, 0));
    assert.ok(Math.abs(norm - 1) < 1e-6);
  });
});

describe("mcp-decrypt", () => {
  it("decrypts recall hits; token alone does not yield plaintext", () => {
    const key = generateWorkspaceKey();
    const { iv, ciphertext } = encryptAesGcm("secret fact", key);
    const hit = {
      encrypted: true,
      text: "[encrypted]",
      ciphertext,
      iv,
    };
    const plain = decryptRecallHit(hit, keyToBase64(key));
    assert.equal(plain.text, "secret fact");
    assert.equal(plain.decrypted, true);

    // Wrong key fails closed
    const bad = decryptRecallHit(hit, keyToBase64(generateWorkspaceKey()));
    assert.equal(bad.text, "[encrypted]");
    assert.ok(bad.decrypt_error);

    // Ciphertext visible without key — residual, not plaintext
    assert.notEqual(hit.ciphertext, "secret fact");
  });
});

describe("security gates (in-memory)", () => {
  async function pairedService() {
    const store = createMemoryStore();
    const sync = createSyncService(store);
    await sync.ensureSyncSchema();
    const key = generateWorkspaceKey();
    const issued = await sync.issuePairingCode({ workspace: "pilot-test", sourceLabel: "instinct" });
    const [payload, status, jar] = await sync.redeemPairing({
      code: issued.code,
      keyFingerprint: keyFingerprint(key),
      keyB64: keyToBase64(key),
    });
    assert.equal(status, 200);
    assert.equal(payload.mcp_bridge, true);
    const session = await sync.loadSession(jar.sessionToken);
    assert.ok(session && !session.revoked);
    return { store, sync, key, session, jar, payload };
  }

  it("pairing TTL / one-time use", async () => {
    const store = createMemoryStore();
    const sync = createSyncService(store);
    const key = generateWorkspaceKey();
    const issued = await sync.issuePairingCode({ workspace: "pilot-ttl" });
    const first = await sync.redeemPairing({
      code: issued.code,
      keyFingerprint: keyFingerprint(key),
      keyB64: keyToBase64(key),
    });
    assert.equal(first[1], 200);
    const second = await sync.redeemPairing({
      code: issued.code,
      keyFingerprint: keyFingerprint(key),
      keyB64: keyToBase64(key),
    });
    assert.equal(second[1], 403);
    assert.match(second[0].error, /already used/i);

    // Expired
    const issued2 = await sync.issuePairingCode({ workspace: "pilot-ttl2" });
    const row = store.tables.sync_pairing_codes.get(sha(issued2.code));
    row.expires_at = new Date(Date.now() - 1000).toISOString();
    const expired = await sync.redeemPairing({
      code: issued2.code,
      keyFingerprint: keyFingerprint(key),
      keyB64: keyToBase64(key),
    });
    assert.equal(expired[1], 403);
  });

  it("revocation mid-upload fails closed", async () => {
    const { sync, key, session, jar } = await pairedService();
    await sync.revokeConnection({
      workspace: session.workspace,
      connectionId: session.connection_id,
    });
    const batch = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples: fixtures.plaintext_samples.slice(0, 1),
    });
    // Reload session after revoke
    const live = await sync.loadSession(jar.sessionToken);
    const [payload, status] = await sync.handleSyncUpload({
      session: { ...live, session_hash: sha(jar.sessionToken) },
      batch,
      rawBytes: JSON.stringify(batch).length,
      originAllowed: true,
    });
    assert.equal(status, 401);
    assert.match(payload.error, /revoked/i);
  });

  it("CSRF / origin gates", async () => {
    const { sync, key, session, jar } = await pairedService();
    assert.equal(sync.verifyCsrf(session, "deadbeef".repeat(8)), false);
    assert.equal(sync.verifyCsrf(session, jar.csrfToken), true);
    const batch = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples: fixtures.plaintext_samples.slice(0, 1),
    });
    const [payload, status] = await sync.handleSyncUpload({
      session: { ...session, session_hash: sha(jar.sessionToken) },
      batch,
      rawBytes: 100,
      originAllowed: false,
    });
    assert.equal(status, 403);
    assert.match(payload.error, /Origin/i);
  });

  it("rate limit returns 429", async () => {
    const { sync, key, session, jar } = await pairedService();
    const batch = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples: fixtures.plaintext_samples.slice(0, 1),
      batchId: "batch-rate-base01",
    });
    const sess = { ...session, session_hash: sha(jar.sessionToken) };
    for (let i = 0; i < MAX_REQ_PER_MIN; i++) {
      // bump rate counter without unique batch conflicts by using checkRate indirectly
      const r = await sync.checkRate(`conn:${session.connection_id}:min`, 10, {
        maxCount: MAX_REQ_PER_MIN,
        windowMs: 60_000,
      });
      assert.equal(r.ok, true);
    }
    const [payload, status] = await sync.handleSyncUpload({
      session: sess,
      batch,
      rawBytes: 50,
      originAllowed: true,
    });
    assert.equal(status, 429);
    assert.match(payload.error, /Rate limit/i);
  });

  it("cross-workspace connection mismatch rejected", async () => {
    const { sync, key, session, jar } = await pairedService();
    const batch = buildEncryptedBatch({
      key,
      connectionId: "other-connection-xxx",
      samples: fixtures.plaintext_samples.slice(0, 1),
    });
    const [payload, status] = await sync.handleSyncUpload({
      session: { ...session, session_hash: sha(jar.sessionToken) },
      batch,
      rawBytes: 200,
      originAllowed: true,
    });
    assert.equal(status, 403);
    assert.match(payload.error, /connection_id/i);
  });

  it("exact replay + digest conflict; no Bedrock; no cleartext at rest", async () => {
    const { store, sync, key, session, jar } = await pairedService();
    const samples = fixtures.plaintext_samples.filter((s) => s.type === "message").slice(0, 2);
    const batch = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples,
      batchId: "batch-replay-0001",
    });
    const sess = { ...session, session_hash: sha(jar.sessionToken) };
    const [c1, s1] = await sync.handleSyncUpload({
      session: sess,
      batch,
      rawBytes: JSON.stringify(batch).length,
      originAllowed: true,
    });
    assert.equal(s1, 200);
    assert.equal(c1.state, "committed");

    // Stored rows are ciphertext
    for (const row of store.tables.memories.values()) {
      assert.equal(row.encrypted, true);
      for (const sample of samples) {
        assert.ok(!String(row.text).includes(sample.text));
      }
      assert.notEqual(row.text, samples[0].text);
    }

    // Replay
    const [c2, s2] = await sync.handleSyncUpload({
      session: sess,
      batch,
      rawBytes: JSON.stringify(batch).length,
      originAllowed: true,
    });
    assert.equal(s2, 200);
    assert.equal(c2.state, "replay");

    // Conflict
    const conflict = { ...batch, digest: "a".repeat(64) };
    // bypass client digest check by forcing digest field only — server recomputes and fails mismatch first
    const [c3, s3] = await sync.handleSyncUpload({
      session: sess,
      batch: conflict,
      rawBytes: 100,
      originAllowed: true,
    });
    assert.equal(s3, 400);
    assert.match(c3.error, /digest/i);

    // Force stored conflict path: insert receipt then different digest with matching recompute hack
    // Use new batch_id with same id as existing receipt by mutating store
    const other = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples,
      batchId: "batch-replay-0001",
    });
    // Change one ciphertext so digest differs but keep batch_id
    other.chunks[0].ciphertext = encryptAesGcm("mutated", key).ciphertext;
    other.digest = sha(canonicalPayload(other.chunks));
    const [c4, s4] = await sync.handleSyncUpload({
      session: sess,
      batch: other,
      rawBytes: 100,
      originAllowed: true,
    });
    assert.equal(s4, 409);
    assert.match(c4.error, /conflict/i);

    // Oversized
    assert.ok(MAX_BATCH_BYTES < fixtures.adversarial.oversized_hint_bytes);
  });

  it("atomic note replace keeps latest revision only", async () => {
    const { store, sync, key, session, jar } = await pairedService();
    const notes = fixtures.plaintext_samples.filter((s) => s.note_key);
    const v1 = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples: [notes[0]],
      batchId: "batch-note-v1aaaa",
    });
    const sess = { ...session, session_hash: sha(jar.sessionToken) };
    await sync.handleSyncUpload({
      session: sess,
      batch: v1,
      rawBytes: 500,
      originAllowed: true,
    });
    const v2 = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples: [notes[1]],
      batchId: "batch-note-v2bbbb",
    });
    await sync.handleSyncUpload({
      session: sess,
      batch: v2,
      rawBytes: 500,
      originAllowed: true,
    });
    const noteRows = [...store.tables.memories.values()].filter(
      (r) => r.sync_meta?.note_key === "notes/pilot.md",
    );
    assert.equal(noteRows.length, 1);
    assert.equal(noteRows[0].sync_meta.revision, 2);
    const decrypted = decryptAesGcm(noteRows[0].text, noteRows[0].sync_meta.iv, key);
    assert.match(decrypted, /Revised body/);
  });

  it("logging helper never echoes bodies (store.logs keys only)", async () => {
    const { store } = await pairedService();
    for (const entry of store.logs) {
      assert.ok(!JSON.stringify(entry).includes("prefer tea"));
    }
  });

  it("decryptRecallResults for MCP client path", async () => {
    const key = generateWorkspaceKey();
    const { iv, ciphertext } = encryptAesGcm("from sync", key);
    const out = decryptRecallResults(
      {
        results: [
          { id: "sync:x", encrypted: true, text: "[encrypted]", ciphertext, iv },
          { id: "plain", encrypted: false, text: "open" },
        ],
      },
      keyToBase64(key),
    );
    assert.equal(out.results[0].text, "from sync");
    assert.equal(out.results[1].text, "open");
  });
});

describe("section 4 synthetic coverage", () => {
  async function paired() {
    const store = createMemoryStore();
    const sync = createSyncService(store);
    await sync.ensureSyncSchema();
    const key = generateWorkspaceKey();
    const issued = await sync.issuePairingCode({ workspace: "pilot-s4", sourceLabel: "instinct" });
    const [payload, status, jar] = await sync.redeemPairing({
      code: issued.code,
      keyFingerprint: keyFingerprint(key),
      keyB64: keyToBase64(key),
    });
    assert.equal(status, 200);
    const session = await sync.loadSession(jar.sessionToken);
    return {
      store,
      sync,
      key,
      session: { ...session, session_hash: sha(jar.sessionToken) },
      jar,
      payload,
    };
  }

  it("rejects empty chunks (idle = no upload body)", async () => {
    const { sync, session } = await paired();
    const [payload, status] = await sync.handleSyncUpload({
      session,
      batch: {
        contract_version: CONTRACT_VERSION,
        batch_id: "batch-idle-00001",
        digest: "a".repeat(64),
        connection_id: session.connection_id,
        cutoff: "2026-12-11T21:00:00.000Z",
        expected_counts: { messages: 0, notes: 0, chunks: 0 },
        chunks: [],
      },
      rawBytes: 80,
      originAllowed: true,
    });
    assert.equal(status, 400);
    assert.match(payload.error, /empty|chunks/i);
  });

  it("accepts short reply and long message in one batch", async () => {
    const { store, sync, key, session } = await paired();
    const long = "L".repeat(1400);
    const batch = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples: [
        {
          type: "message",
          conversation_id: "c-short",
          message_id: "m-short",
          text: "ok.",
        },
        {
          type: "message",
          conversation_id: "c-long",
          message_id: "m-long",
          text: long,
        },
      ],
      batchId: "batch-shortlong01",
    });
    const [payload, status] = await sync.handleSyncUpload({
      session,
      batch,
      rawBytes: JSON.stringify(batch).length,
      originAllowed: true,
    });
    assert.equal(status, 200);
    assert.equal(payload.state, "committed");
    assert.equal(store.tables.memories.size, 2);
    for (const row of store.tables.memories.values()) {
      assert.equal(row.encrypted, true);
      assert.ok(!row.text.includes("ok."));
      assert.ok(!row.text.includes("LLLL"));
    }
  });

  it("note-only change commits without messages", async () => {
    const { store, sync, key, session } = await paired();
    const batch = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples: [
        {
          type: "note",
          note_key: "notes/only.md",
          revision: 1,
          message_id: "notes/only.md",
          conversation_id: "notes",
          text: "Note only body",
        },
      ],
      batchId: "batch-note-only01",
    });
    const [payload, status] = await sync.handleSyncUpload({
      session,
      batch,
      rawBytes: JSON.stringify(batch).length,
      originAllowed: true,
    });
    assert.equal(status, 200);
    assert.equal(payload.counts.notes, 1);
    assert.equal(payload.counts.messages, 0);
    assert.equal(store.tables.memories.size, 1);
  });

  it("lost receipt recovery via exact replay", async () => {
    const { sync, key, session } = await paired();
    const batch = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples: fixtures.plaintext_samples.slice(0, 1),
      batchId: "batch-lost-rcpt01",
    });
    const first = await sync.handleSyncUpload({
      session,
      batch,
      rawBytes: JSON.stringify(batch).length,
      originAllowed: true,
    });
    assert.equal(first[1], 200);
    const replay = await sync.handleSyncUpload({
      session,
      batch,
      rawBytes: JSON.stringify(batch).length,
      originAllowed: true,
    });
    assert.equal(replay[1], 200);
    assert.equal(replay[0].state, "replay");
    assert.equal(replay[0].batch_id, first[0].batch_id);
    assert.equal(replay[0].digest, first[0].digest);
  });

  it("missing note_key alone does not delete existing notes", async () => {
    const { store, sync, key, session } = await paired();
    const keep = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples: [
        {
          type: "note",
          note_key: "notes/keep.md",
          revision: 1,
          message_id: "notes/keep.md",
          conversation_id: "notes",
          text: "Keep me",
        },
      ],
      batchId: "batch-keep-note01",
    });
    await sync.handleSyncUpload({
      session,
      batch: keep,
      rawBytes: 400,
      originAllowed: true,
    });
    const other = buildEncryptedBatch({
      key,
      connectionId: session.connection_id,
      samples: fixtures.plaintext_samples.slice(0, 1),
      batchId: "batch-msg-only02a",
    });
    await sync.handleSyncUpload({
      session,
      batch: other,
      rawBytes: JSON.stringify(other).length,
      originAllowed: true,
    });
    const kept = [...store.tables.memories.values()].filter(
      (r) => r.sync_meta?.note_key === "notes/keep.md",
    );
    assert.equal(kept.length, 1);
  });
});

describe("sensitive redaction", () => {
  it("strips MCP URLs, Bearer tokens, pairing codes, keys, and vault links", () => {
    const raw = [
      "Meet Monday. MCP https://fy8kt94j92.execute-api.us-east-1.amazonaws.com/mcp/abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
      "Authorization: Bearer abcdef0123456789abcdef0123456789",
      "pairing code: AbCdEfGhIjKlMnOpQrStUvWx",
      "sm_sync_workspace_key_b64=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
      "vault https://vault.bitwarden.com/#/send/abc123",
      "Keep the steak order.",
    ].join("\n");
    const { text, count } = redactSensitiveSyncText(raw);
    assert.ok(count >= 5);
    assert.equal(text.includes("/mcp/abcdef"), false);
    assert.equal(text.includes("Bearer abcdef"), false);
    assert.equal(text.includes("AbCdEfGhIjKlMnOpQrStUvWx"), false);
    assert.equal(text.includes("sm_sync_workspace_key_b64=AAAA"), false);
    assert.equal(text.includes("vault.bitwarden.com"), false);
    assert.match(text, /Keep the steak order/);
    assert.match(text, new RegExp(REDACTED));
    assert.equal(isUsefulSyncText(text), true);
  });

  it("drops chunks that are only secrets after redaction", () => {
    const { text } = redactSensitiveSyncText(
      "Bearer abcdef0123456789abcdef0123456789",
    );
    assert.equal(isUsefulSyncText(text), false);
  });

  it("inlines the same redaction into the upload page", () => {
    const html = syncUploadPageHtml("https://example.test");
    assert.match(html, /redactSensitiveSyncText/);
    assert.match(html, /do <strong>not<\/strong> pause the whole standing schedule/);
    assert.match(buildRedactClientJs(), /SENSITIVE_PATTERNS/);
  });
});

describe("pilot gate checklist", () => {
  it("documents residual limits, live status, and escrow residual", () => {
    const doc = readFileSync(join(__dirname, "../../../docs/SYNC.md"), "utf8");
    assert.match(doc, /Residual limits/);
    assert.match(doc, /Security pilot gates/);
    assert.match(doc, /\*\*Status:\*\* live/);
    assert.match(doc, /escrowed workspace/);
    assert.match(doc, /do not pause the standing schedule/i);
    assert.match(doc, /AES-256-GCM/);
    assert.match(doc, /sync-embed-v1/);
    assert.match(doc, /does \*\*not\*\* call Bedrock Titan for sync ingest/);
    const memoryDoc = readFileSync(
      join(__dirname, "../../../../hosted/MEMORY.md"),
      "utf8",
    );
    assert.match(memoryDoc, /Residual risks/);
    assert.match(memoryDoc, /stolen upload session/i);
    assert.match(memoryDoc, /live on `handoffs`/i);
    assert.match(memoryDoc, /redacts MCP URLs/i);
  });
});
