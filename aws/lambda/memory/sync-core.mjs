/**
 * Pairing, sessions, rate limits, and encrypted sync ingest (no Bedrock).
 */
import { createHash, randomBytes, timingSafeEqual } from "node:crypto";
import {
  CONTRACT_VERSION,
  EMBED_MODEL,
  MAX_BATCH_BYTES,
  MAX_BATCHES_PER_HOUR,
  MAX_REQ_PER_MIN,
  PAIRING_TTL_MS,
  SESSION_TTL_MS,
  canonicalPayload,
  validateBatch,
} from "./sync-contract.mjs";

function sha(value) {
  return createHash("sha256").update(value).digest("hex");
}

function safeEqualHex(a, b) {
  try {
    const ba = Buffer.from(String(a), "utf8");
    const bb = Buffer.from(String(b), "utf8");
    if (ba.length !== bb.length) return false;
    return timingSafeEqual(ba, bb);
  } catch {
    return false;
  }
}

export function syncSchemaStatements(embedDim = 1024) {
  return [
    `CREATE TABLE IF NOT EXISTS sync_workspaces (
      workspace TEXT PRIMARY KEY,
      enabled BOOLEAN NOT NULL DEFAULT FALSE,
      key_fingerprint TEXT,
      key_escrow TEXT,
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )`,
    `ALTER TABLE sync_workspaces ADD COLUMN IF NOT EXISTS key_escrow TEXT`,
    `CREATE TABLE IF NOT EXISTS sync_pairing_codes (
      code_hash TEXT PRIMARY KEY,
      workspace TEXT NOT NULL,
      source_label TEXT NOT NULL DEFAULT 'instinct',
      expires_at TIMESTAMPTZ NOT NULL,
      used_at TIMESTAMPTZ,
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )`,
    `CREATE TABLE IF NOT EXISTS sync_sessions (
      session_hash TEXT PRIMARY KEY,
      workspace TEXT NOT NULL,
      connection_id TEXT NOT NULL,
      source_label TEXT NOT NULL,
      csrf_hash TEXT NOT NULL,
      expires_at TIMESTAMPTZ NOT NULL,
      revoked_at TIMESTAMPTZ,
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )`,
    `CREATE TABLE IF NOT EXISTS sync_checkpoints (
      workspace TEXT NOT NULL,
      connection_id TEXT NOT NULL,
      cutoff TIMESTAMPTZ,
      last_receipt_id TEXT,
      updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
      PRIMARY KEY (workspace, connection_id)
    )`,
    `CREATE TABLE IF NOT EXISTS sync_receipts (
      workspace TEXT NOT NULL,
      batch_id TEXT NOT NULL,
      digest TEXT NOT NULL,
      connection_id TEXT NOT NULL,
      cutoff TIMESTAMPTZ,
      counts_json JSONB NOT NULL,
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
      PRIMARY KEY (workspace, batch_id)
    )`,
    `CREATE TABLE IF NOT EXISTS sync_rate (
      bucket_key TEXT PRIMARY KEY,
      window_start TIMESTAMPTZ NOT NULL,
      count INT NOT NULL DEFAULT 0,
      bytes BIGINT NOT NULL DEFAULT 0
    )`,
    // Additive columns for memories (idempotent via ensureSyncColumns)
    `ALTER TABLE memories ADD COLUMN IF NOT EXISTS encrypted BOOLEAN NOT NULL DEFAULT FALSE`,
    `ALTER TABLE memories ADD COLUMN IF NOT EXISTS sync_meta JSONB`,
  ];
}

export function createSyncService({ sql, strParam, boolParam, longParam, vectorLiteral }) {
  async function ensureSyncSchema() {
    for (const s of syncSchemaStatements()) {
      try {
        await sql(s);
      } catch (err) {
        // ALTER IF NOT EXISTS may be unsupported on older PG; ignore duplicate column
        if (!/already exists|duplicate/i.test(String(err?.message || err))) {
          // Continue for ALTER on engines that error differently
          if (!/^ALTER /i.test(s)) throw err;
        }
      }
    }
  }

  async function isSyncWorkspace(workspace) {
    const { rows } = await sql(
      "SELECT enabled, key_fingerprint, key_escrow FROM sync_workspaces WHERE workspace = :ws",
      [strParam("ws", workspace)],
    );
    return rows[0] || null;
  }

  /** Returns base64 workspace key when MCP bridge escrow is present. Never log this. */
  async function getEscrowedKeyB64(workspace) {
    const meta = await isSyncWorkspace(workspace);
    if (!meta?.enabled || !meta.key_escrow) return null;
    return String(meta.key_escrow);
  }

  async function issuePairingCode({ workspace, sourceLabel = "instinct", adminWorkspace }) {
    // Default-off: ensure workspace row exists disabled until redeem
    await sql(
      `INSERT INTO sync_workspaces(workspace, enabled)
       VALUES (:ws, FALSE)
       ON CONFLICT (workspace) DO NOTHING`,
      [strParam("ws", workspace)],
    );
    const code = randomBytes(24).toString("base64url");
    const codeHash = sha(code);
    const expires = new Date(Date.now() + PAIRING_TTL_MS).toISOString();
    await sql(
      `INSERT INTO sync_pairing_codes(code_hash, workspace, source_label, expires_at)
       VALUES (:h, :ws, :src, CAST(:exp AS timestamptz))`,
      [
        strParam("h", codeHash),
        strParam("ws", workspace),
        strParam("src", sourceLabel),
        strParam("exp", expires),
      ],
    );
    return {
      code,
      workspace,
      source_label: sourceLabel,
      expires_at: expires,
      issued_for_admin_workspace: adminWorkspace || null,
      note: "One-time pairing code. Do not give Instinct an MCP token.",
    };
  }

  async function redeemPairing({ code, keyFingerprint, connectionId, keyB64 }) {
    if (typeof code !== "string" || code.length < 16) return [{ error: "Invalid code" }, 400];
    if (typeof keyFingerprint !== "string" || !/^[a-f0-9]{64}$/.test(keyFingerprint)) {
      return [{ error: "Invalid key_fingerprint" }, 400];
    }
    // MCP bridge: escrow required so Cursor/ChatGPT/Claude/etc. can decrypt Instinct rows.
    if (typeof keyB64 !== "string" || keyB64.length < 40) {
      return [{ error: "key_b64 required for MCP-readable sync" }, 400];
    }
    let keyBytes;
    try {
      keyBytes = Buffer.from(keyB64, "base64");
    } catch {
      return [{ error: "Invalid key_b64" }, 400];
    }
    if (keyBytes.length !== 32) return [{ error: "workspace key must be 32 bytes" }, 400];
    if (sha(keyBytes) !== keyFingerprint) {
      return [{ error: "key_fingerprint does not match key_b64" }, 400];
    }
    const conn =
      typeof connectionId === "string" && connectionId.length >= 8
        ? connectionId.slice(0, 128)
        : randomBytes(16).toString("hex");
    const codeHash = sha(code);
    const { rows } = await sql(
      `SELECT workspace, source_label, expires_at::text AS expires_at, used_at::text AS used_at
       FROM sync_pairing_codes WHERE code_hash = :h`,
      [strParam("h", codeHash)],
    );
    const row = rows[0];
    if (!row) return [{ error: "Invalid code" }, 403];
    if (row.used_at) return [{ error: "Code already used" }, 403];
    if (Date.parse(row.expires_at) < Date.now()) return [{ error: "Code expired" }, 403];

    const { rows: claimed } = await sql(
      `UPDATE sync_pairing_codes SET used_at = NOW()
       WHERE code_hash = :h AND used_at IS NULL
       RETURNING workspace`,
      [strParam("h", codeHash)],
    );
    if (!claimed[0]) return [{ error: "Code already used" }, 403];

    await sql(
      `INSERT INTO sync_workspaces(workspace, enabled, key_fingerprint, key_escrow)
       VALUES (:ws, TRUE, :fp, :escrow)
       ON CONFLICT (workspace) DO UPDATE SET
         enabled = TRUE,
         key_fingerprint = EXCLUDED.key_fingerprint,
         key_escrow = EXCLUDED.key_escrow`,
      [
        strParam("ws", row.workspace),
        strParam("fp", keyFingerprint),
        strParam("escrow", keyB64),
      ],
    );

    const sessionToken = randomBytes(32).toString("hex");
    const csrfToken = randomBytes(32).toString("hex");
    const sessionHash = sha(sessionToken);
    const csrfHash = sha(csrfToken);
    const expires = new Date(Date.now() + SESSION_TTL_MS).toISOString();
    await sql(
      `INSERT INTO sync_sessions(session_hash, workspace, connection_id, source_label, csrf_hash, expires_at)
       VALUES (:sh, :ws, :cid, :src, :csrf, CAST(:exp AS timestamptz))`,
      [
        strParam("sh", sessionHash),
        strParam("ws", row.workspace),
        strParam("cid", conn),
        strParam("src", row.source_label),
        strParam("csrf", csrfHash),
        strParam("exp", expires),
      ],
    );

    return [
      {
        ok: true,
        workspace: row.workspace,
        connection_id: conn,
        source_label: row.source_label,
        session_token: sessionToken,
        csrf_token: csrfToken,
        expires_at: expires,
        contract_version: CONTRACT_VERSION,
        embed_model: EMBED_MODEL,
        mcp_bridge: true,
        note: "Workspace key kept in browser vault and escrowed server-side so MCP clients can recall Instinct rows. At-rest ciphertext remains; server can decrypt for authorized recall.",
      },
      200,
      { sessionToken, csrfToken, expires },
    ];
  }

  async function loadSession(sessionToken) {
    if (typeof sessionToken !== "string" || !/^[a-f0-9]{64}$/.test(sessionToken)) return null;
    const sessionHash = sha(sessionToken);
    const { rows } = await sql(
      `SELECT workspace, connection_id, source_label, csrf_hash,
              expires_at::text AS expires_at, revoked_at::text AS revoked_at
       FROM sync_sessions WHERE session_hash = :h`,
      [strParam("h", sessionHash)],
    );
    const row = rows[0];
    if (!row) return null;
    if (row.revoked_at) return { revoked: true, ...row };
    if (Date.parse(row.expires_at) < Date.now()) return { expired: true, ...row };
    return { ...row, session_hash: sessionHash };
  }

  async function revokeConnection({ workspace, connectionId }) {
    await sql(
      `UPDATE sync_sessions SET revoked_at = NOW()
       WHERE workspace = :ws AND connection_id = :cid AND revoked_at IS NULL`,
      [strParam("ws", workspace), strParam("cid", connectionId)],
    );
    return { ok: true, workspace, connection_id: connectionId, revoked: true };
  }

  async function revokeSession(sessionToken) {
    const sessionHash = sha(sessionToken);
    await sql(
      `UPDATE sync_sessions SET revoked_at = NOW()
       WHERE session_hash = :h AND revoked_at IS NULL`,
      [strParam("h", sessionHash)],
    );
    return { ok: true, revoked: true };
  }

  async function checkRate(bucketKey, bytes, { maxCount, windowMs }) {
    const now = Date.now();
    const { rows } = await sql(
      "SELECT window_start::text AS window_start, count, bytes FROM sync_rate WHERE bucket_key = :k",
      [strParam("k", bucketKey)],
    );
    let count = 0;
    let usedBytes = 0;
    let windowStart = now;
    if (rows[0]) {
      windowStart = Date.parse(rows[0].window_start);
      if (now - windowStart > windowMs) {
        count = 0;
        usedBytes = 0;
        windowStart = now;
      } else {
        count = Number(rows[0].count) || 0;
        usedBytes = Number(rows[0].bytes) || 0;
      }
    }
    if (count + 1 > maxCount) {
      return { ok: false, retry_after_ms: Math.max(0, windowMs - (now - windowStart)) };
    }
    count += 1;
    usedBytes += bytes;
    await sql(
      `INSERT INTO sync_rate(bucket_key, window_start, count, bytes)
       VALUES (:k, CAST(:ws AS timestamptz), :c, :b)
       ON CONFLICT (bucket_key) DO UPDATE
       SET window_start = EXCLUDED.window_start, count = EXCLUDED.count, bytes = EXCLUDED.bytes`,
      [
        strParam("k", bucketKey),
        strParam("ws", new Date(windowStart).toISOString()),
        longParam("c", count),
        longParam("b", usedBytes),
      ],
    );
    return { ok: true, count, bytes: usedBytes };
  }

  function verifyCsrf(session, csrfToken) {
    if (typeof csrfToken !== "string" || csrfToken.length < 32) return false;
    return safeEqualHex(sha(csrfToken), session.csrf_hash);
  }

  async function handleSyncUpload({ session, batch, rawBytes, originAllowed }) {
    if (!originAllowed) return [{ error: "Origin rejected" }, 403];
    if (session.revoked) return [{ error: "Session revoked" }, 401];
    if (session.expired) return [{ error: "Session expired" }, 401];

    if (rawBytes > MAX_BATCH_BYTES) return [{ error: "Payload too large" }, 413];

    const rateConn = await checkRate(`conn:${session.connection_id}:min`, rawBytes, {
      maxCount: MAX_REQ_PER_MIN,
      windowMs: 60_000,
    });
    if (!rateConn.ok) return [{ error: "Rate limit exceeded", retry_after_ms: rateConn.retry_after_ms }, 429];

    const rateWs = await checkRate(`ws:${session.workspace}:hour`, rawBytes, {
      maxCount: MAX_BATCHES_PER_HOUR,
      windowMs: 3_600_000,
    });
    if (!rateWs.ok) return [{ error: "Rate limit exceeded", retry_after_ms: rateWs.retry_after_ms }, 429];

    const shapeErr = validateBatch(batch);
    if (shapeErr) return [{ error: shapeErr }, 400];
    if (batch.connection_id !== session.connection_id) {
      return [{ error: "connection_id mismatch" }, 403];
    }

    const recomputed = sha(canonicalPayload(batch.chunks));
    if (!safeEqualHex(recomputed, batch.digest)) {
      return [{ error: "digest mismatch" }, 400];
    }

    // Replay / conflict
    const { rows: prior } = await sql(
      `SELECT digest, counts_json::text AS counts_json, cutoff::text AS cutoff, connection_id
       FROM sync_receipts WHERE workspace = :ws AND batch_id = :bid`,
      [strParam("ws", session.workspace), strParam("bid", batch.batch_id)],
    );
    if (prior[0]) {
      if (!safeEqualHex(prior[0].digest, batch.digest)) {
        return [{ error: "batch_id digest conflict" }, 409];
      }
      let counts = {};
      try {
        counts = JSON.parse(prior[0].counts_json || "{}");
      } catch {
        counts = {};
      }
      return [
        {
          ok: true,
          state: "replay",
          batch_id: batch.batch_id,
          digest: prior[0].digest,
          connection_id: prior[0].connection_id,
          cutoff: prior[0].cutoff,
          counts,
          last_confirmed_upload: prior[0].cutoff,
        },
        200,
      ];
    }

    // Re-check revocation immediately before write
    const { rows: liveRows } = await sql(
      `SELECT revoked_at::text AS revoked_at, expires_at::text AS expires_at
       FROM sync_sessions WHERE session_hash = :h`,
      [strParam("h", session.session_hash)],
    );
    if (!liveRows[0] || liveRows[0].revoked_at) return [{ error: "Session revoked" }, 401];
    if (Date.parse(liveRows[0].expires_at) < Date.now()) return [{ error: "Session expired" }, 401];

    const wsMeta = await isSyncWorkspace(session.workspace);
    if (!wsMeta?.enabled) return [{ error: "Sync disabled for workspace" }, 403];

    // Group note replacements
    const noteKeys = new Map();
    for (const chunk of batch.chunks) {
      if (chunk.note_key) {
        const prev = noteKeys.get(chunk.note_key);
        if (!prev || chunk.revision >= prev) noteKeys.set(chunk.note_key, chunk.revision);
      }
    }
    for (const [noteKey, revision] of noteKeys) {
      // Delete older/same note chunks for this connection+note (atomic replace of this note only)
      await sql(
        `DELETE FROM memories
         WHERE workspace = :ws
           AND encrypted = TRUE
           AND sync_meta->>'connection_id' = :cid
           AND sync_meta->>'note_key' = :nk
           AND COALESCE((sync_meta->>'revision')::int, 0) <= :rev`,
        [
          strParam("ws", session.workspace),
          strParam("cid", session.connection_id),
          strParam("nk", noteKey),
          longParam("rev", revision),
        ],
      );
    }

    let written = 0;
    for (const chunk of batch.chunks) {
      const meta = {
        connection_id: session.connection_id,
        conversation_id: chunk.conversation_id || null,
        message_id: chunk.message_id || null,
        chunk_index: chunk.chunk_index,
        content_hash: chunk.content_hash,
        iv: chunk.iv,
        note_key: chunk.note_key || null,
        revision: chunk.revision,
        embed_model: EMBED_MODEL,
        source_label: session.source_label,
      };
      const source = `sync:${session.source_label}:${session.connection_id}`;
      const emb = vectorLiteral(chunk.embedding);
      await sql(
        `INSERT INTO memories(workspace, id, source, text, sources_json, embedding, encrypted, sync_meta, created_at)
         VALUES (
           :ws, :id, :src, :text, CAST(:sj AS jsonb), CAST(:emb AS vector), TRUE,
           CAST(:meta AS jsonb),
           COALESCE(CAST(:ca AS timestamptz), NOW())
         )
         ON CONFLICT (workspace, id) DO UPDATE SET
           source = EXCLUDED.source,
           text = EXCLUDED.text,
           sources_json = EXCLUDED.sources_json,
           embedding = EXCLUDED.embedding,
           encrypted = TRUE,
           sync_meta = EXCLUDED.sync_meta,
           created_at = EXCLUDED.created_at
         WHERE memories.encrypted = TRUE
           AND memories.sync_meta->>'connection_id' = EXCLUDED.sync_meta->>'connection_id'`,
        [
          strParam("ws", session.workspace),
          strParam("id", chunk.id),
          strParam("src", source),
          strParam("text", chunk.ciphertext),
          strParam("sj", JSON.stringify([source])),
          strParam("emb", emb),
          strParam("meta", JSON.stringify(meta)),
          strParam("ca", chunk.created_at || new Date().toISOString()),
        ],
      );
      written += 1;
    }

    const counts = {
      messages: Number(batch.expected_counts.messages) || 0,
      notes: Number(batch.expected_counts.notes) || 0,
      chunks: batch.chunks.length,
      written,
    };

    await sql(
      `INSERT INTO sync_receipts(workspace, batch_id, digest, connection_id, cutoff, counts_json)
       VALUES (:ws, :bid, :dig, :cid, CAST(:cut AS timestamptz), CAST(:cj AS jsonb))`,
      [
        strParam("ws", session.workspace),
        strParam("bid", batch.batch_id),
        strParam("dig", batch.digest),
        strParam("cid", session.connection_id),
        strParam("cut", batch.cutoff),
        strParam("cj", JSON.stringify(counts)),
      ],
    );

    await sql(
      `INSERT INTO sync_checkpoints(workspace, connection_id, cutoff, last_receipt_id, updated_at)
       VALUES (:ws, :cid, CAST(:cut AS timestamptz), :bid, NOW())
       ON CONFLICT (workspace, connection_id) DO UPDATE SET
         cutoff = EXCLUDED.cutoff,
         last_receipt_id = EXCLUDED.last_receipt_id,
         updated_at = NOW()`,
      [
        strParam("ws", session.workspace),
        strParam("cid", session.connection_id),
        strParam("cut", batch.cutoff),
        strParam("bid", batch.batch_id),
      ],
    );

    return [
      {
        ok: true,
        state: "committed",
        batch_id: batch.batch_id,
        digest: batch.digest,
        connection_id: session.connection_id,
        cutoff: batch.cutoff,
        counts,
        last_confirmed_upload: batch.cutoff,
        // Explicit: not a freshness guarantee
        freshness: "last_confirmed_upload_only",
      },
      200,
    ];
  }

  return {
    ensureSyncSchema,
    isSyncWorkspace,
    getEscrowedKeyB64,
    issuePairingCode,
    redeemPairing,
    loadSession,
    revokeConnection,
    revokeSession,
    verifyCsrf,
    handleSyncUpload,
    checkRate,
    sha,
  };
}

export { sha, safeEqualHex };
