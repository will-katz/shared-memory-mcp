/**
 * In-memory stand-in for Aurora Data API used by sync tests (no AWS).
 */
export function createMemoryStore() {
  const tables = {
    sync_workspaces: new Map(),
    sync_pairing_codes: new Map(),
    sync_sessions: new Map(),
    sync_checkpoints: new Map(),
    sync_receipts: new Map(),
    sync_rate: new Map(),
    memories: new Map(),
    memory_clients: new Map(),
  };

  const logs = [];

  function paramsToObject(parameters = []) {
    const out = {};
    for (const p of parameters) {
      const v = p.value || {};
      out[p.name] =
        v.stringValue ?? v.longValue ?? v.doubleValue ?? v.booleanValue ?? null;
    }
    return out;
  }

  function memKey(ws, id) {
    return `${ws}::${id}`;
  }

  async function sql(sqlText, parameters = []) {
    const q = sqlText.replace(/\s+/g, " ").trim();
    const p = paramsToObject(parameters);

    if (/^CREATE |^ALTER /i.test(q)) return { rows: [], numberOfRecordsUpdated: 0 };

    if (/INSERT INTO sync_workspaces/i.test(q)) {
      const cur = tables.sync_workspaces.get(p.ws) || {};
      if (/ON CONFLICT/i.test(q) && /DO UPDATE/i.test(q)) {
        tables.sync_workspaces.set(p.ws, {
          workspace: p.ws,
          enabled: true,
          key_fingerprint: p.fp ?? cur.key_fingerprint ?? null,
          key_escrow: p.escrow ?? cur.key_escrow ?? null,
        });
      } else if (!tables.sync_workspaces.has(p.ws)) {
        tables.sync_workspaces.set(p.ws, {
          workspace: p.ws,
          enabled: false,
          key_fingerprint: p.fp || null,
          key_escrow: p.escrow || null,
        });
      }
      return { rows: [], numberOfRecordsUpdated: 1 };
    }

    if (/SELECT enabled, key_fingerprint/i.test(q) && /sync_workspaces/i.test(q)) {
      const row = tables.sync_workspaces.get(p.ws);
      return {
        rows: row
          ? [
              {
                enabled: row.enabled,
                key_fingerprint: row.key_fingerprint,
                key_escrow: row.key_escrow || null,
              },
            ]
          : [],
      };
    }

    if (/INSERT INTO sync_pairing_codes/i.test(q)) {
      tables.sync_pairing_codes.set(p.h, {
        code_hash: p.h,
        workspace: p.ws,
        source_label: p.src,
        expires_at: p.exp,
        used_at: null,
      });
      return { rows: [], numberOfRecordsUpdated: 1 };
    }

    if (/SELECT workspace, source_label, expires_at/i.test(q) && /sync_pairing_codes/i.test(q)) {
      const row = tables.sync_pairing_codes.get(p.h);
      return {
        rows: row
          ? [
              {
                workspace: row.workspace,
                source_label: row.source_label,
                expires_at: row.expires_at,
                used_at: row.used_at,
              },
            ]
          : [],
      };
    }

    if (/UPDATE sync_pairing_codes SET used_at/i.test(q)) {
      const row = tables.sync_pairing_codes.get(p.h);
      if (!row || row.used_at) return { rows: [], numberOfRecordsUpdated: 0 };
      row.used_at = new Date().toISOString();
      return { rows: [{ workspace: row.workspace }], numberOfRecordsUpdated: 1 };
    }

    if (/INSERT INTO sync_sessions/i.test(q)) {
      tables.sync_sessions.set(p.sh, {
        session_hash: p.sh,
        workspace: p.ws,
        connection_id: p.cid,
        source_label: p.src,
        csrf_hash: p.csrf,
        expires_at: p.exp,
        revoked_at: null,
      });
      return { rows: [], numberOfRecordsUpdated: 1 };
    }

    if (/FROM sync_sessions WHERE session_hash/i.test(q)) {
      const row = tables.sync_sessions.get(p.h);
      if (!row) return { rows: [] };
      return {
        rows: [
          {
            workspace: row.workspace,
            connection_id: row.connection_id,
            source_label: row.source_label,
            csrf_hash: row.csrf_hash,
            expires_at: row.expires_at,
            revoked_at: row.revoked_at,
          },
        ],
      };
    }

    if (/UPDATE sync_sessions SET revoked_at/i.test(q)) {
      let n = 0;
      for (const row of tables.sync_sessions.values()) {
        if (p.cid && row.workspace === p.ws && row.connection_id === p.cid && !row.revoked_at) {
          row.revoked_at = new Date().toISOString();
          n++;
        }
        if (p.h && row.session_hash === p.h && !row.revoked_at) {
          row.revoked_at = new Date().toISOString();
          n++;
        }
      }
      return { rows: [], numberOfRecordsUpdated: n };
    }

    if (/FROM sync_rate WHERE bucket_key/i.test(q)) {
      const row = tables.sync_rate.get(p.k);
      return {
        rows: row
          ? [{ window_start: row.window_start, count: row.count, bytes: row.bytes }]
          : [],
      };
    }

    if (/INSERT INTO sync_rate/i.test(q)) {
      tables.sync_rate.set(p.k, {
        bucket_key: p.k,
        window_start: p.ws,
        count: p.c,
        bytes: p.b,
      });
      return { rows: [], numberOfRecordsUpdated: 1 };
    }

    if (/FROM sync_receipts WHERE workspace/i.test(q)) {
      const key = `${p.ws}::${p.bid}`;
      const row = tables.sync_receipts.get(key);
      return {
        rows: row
          ? [
              {
                digest: row.digest,
                counts_json: JSON.stringify(row.counts_json),
                cutoff: row.cutoff,
                connection_id: row.connection_id,
              },
            ]
          : [],
      };
    }

    if (/INSERT INTO sync_receipts/i.test(q)) {
      tables.sync_receipts.set(`${p.ws}::${p.bid}`, {
        workspace: p.ws,
        batch_id: p.bid,
        digest: p.dig,
        connection_id: p.cid,
        cutoff: p.cut,
        counts_json: JSON.parse(p.cj),
      });
      return { rows: [], numberOfRecordsUpdated: 1 };
    }

    if (/INSERT INTO sync_checkpoints/i.test(q)) {
      tables.sync_checkpoints.set(`${p.ws}::${p.cid}`, {
        workspace: p.ws,
        connection_id: p.cid,
        cutoff: p.cut,
        last_receipt_id: p.bid,
      });
      return { rows: [], numberOfRecordsUpdated: 1 };
    }

    if (/DELETE FROM memories/i.test(q) && /note_key/i.test(q)) {
      let n = 0;
      for (const [k, row] of [...tables.memories.entries()]) {
        if (row.workspace !== p.ws || !row.encrypted) continue;
        const meta = row.sync_meta || {};
        if (meta.connection_id !== p.cid || meta.note_key !== p.nk) continue;
        if (Number(meta.revision || 0) <= Number(p.rev)) {
          tables.memories.delete(k);
          n++;
        }
      }
      return { rows: [], numberOfRecordsUpdated: n };
    }

    if (/INSERT INTO memories/i.test(q)) {
      const key = memKey(p.ws, p.id);
      const meta = JSON.parse(p.meta || "{}");
      const next = {
        workspace: p.ws,
        id: p.id,
        source: p.src,
        text: p.text,
        sources_json: p.sj,
        embedding: p.emb,
        encrypted: true,
        sync_meta: meta,
        created_at: p.ca || new Date().toISOString(),
      };
      const prev = tables.memories.get(key);
      if (prev && prev.encrypted && prev.sync_meta?.connection_id === meta.connection_id) {
        tables.memories.set(key, next);
      } else if (!prev) {
        tables.memories.set(key, next);
      }
      return { rows: [], numberOfRecordsUpdated: 1 };
    }

    logs.push({ sql: q.slice(0, 120), keys: Object.keys(p) });
    return { rows: [], numberOfRecordsUpdated: 0 };
  }

  return {
    sql,
    tables,
    logs,
    strParam: (name, value) => ({ name, value: { stringValue: String(value) } }),
    boolParam: (name, value) => ({ name, value: { booleanValue: Boolean(value) } }),
    longParam: (name, value) => ({ name, value: { longValue: Number(value) } }),
    vectorLiteral: (values) => `[${values.map((n) => Number(n)).join(",")}]`,
  };
}
