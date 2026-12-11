// The credential supplies the workspace. Neither request bodies nor model output can change it.
const encoder = "@cf/baai/bge-small-en-v1.5";
const DEDUPE_DEFAULT = 0.88;
// Brute-force fallback must stay under Worker CPU limits (~1.2k rows already OOMs a full scan).
const BRUTE_SCAN_LIMIT = 400;
// Reciprocal Rank Fusion constant (Cormack et al.); no cross-encoder rerank after fuse.
const RRF_K = 60;
const RRF_POOL = 50;
// Stale chat chunks age out; about:* pins are never evicted.
const RETENTION_DAYS_DEFAULT = 90;
const MAX_ROWS_DEFAULT = 5000;
const EVICT_BATCH = 200;
// SQL: non-pin rows (primary source and provenance JSON).
const NON_PIN = `source NOT LIKE 'about:%' AND IFNULL(sources_json,'') NOT LIKE '%about:%'`;

const sha = async value => Array.from(new Uint8Array(
  await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value))),
  b => b.toString(16).padStart(2,"0")).join("");

const normalize = text => text.normalize("NFKC").toLowerCase().replace(/\s+/g, " ").trim();

const tokens = text => normalize(text).split(/[^a-z0-9:*_+.-]+/).filter(t => t.length > 1);

function packVector(values) {
  const bytes = new Uint8Array(new Float32Array(values).buffer);
  let binary = "";
  for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
  return "f32b64:" + btoa(binary);
}

function unpackVector(raw) {
  if (typeof raw !== "string") throw Error("Invalid vector");
  if (raw.startsWith("f32b64:")) {
    const binary = atob(raw.slice(7));
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return Array.from(new Float32Array(bytes.buffer));
  }
  // Legacy JSON float arrays from earlier deploys.
  const parsed = JSON.parse(raw);
  if (!Array.isArray(parsed) || parsed.length !== 384) throw Error("Invalid vector");
  return parsed;
}

function lexicalBoost(query, source, text, sourcesJson) {
  const q = normalize(query);
  const extra = (() => {
    try { return JSON.parse(sourcesJson || "[]"); } catch { return []; }
  })();
  const hay = normalize([source, ...(Array.isArray(extra) ? extra : []), text].join("\n"));
  let boost = 0;
  if (source && q.includes(normalize(source))) boost += 100;
  for (const tag of extra) {
    if (typeof tag === "string" && q.includes(normalize(tag))) boost += 50;
  }
  const qTokens = tokens(query);
  if (!qTokens.length) return boost;
  let hit = 0;
  for (const token of qTokens) {
    if (hay.includes(token)) hit += 1;
  }
  boost += (hit / qTokens.length) * 10;
  return boost;
}

function cosine(queryVec, embedding) {
  let dot = 0, squared = 0, q2 = 0;
  for (let i = 0; i < queryVec.length; i++) {
    dot += queryVec[i] * embedding[i];
    squared += embedding[i] * embedding[i];
    q2 += queryVec[i] * queryVec[i];
  }
  const score = dot / ((Math.sqrt(q2) * Math.sqrt(squared)) || 1);
  return Math.round(score * 1e6) / 1e6;
}

function splitProvenance(value) {
  return String(value || "")
    .split(/\s*\|\s*/)
    .map(part => part.trim())
    .filter(Boolean);
}

function parseSources(sourcesJson, primary) {
  let list = [];
  try {
    const parsed = JSON.parse(sourcesJson || "[]");
    if (Array.isArray(parsed)) list = parsed.flatMap(splitProvenance);
  } catch { /* ignore */ }
  list = [...list, ...splitProvenance(primary)];
  return [...new Set(list)];
}

function displaySource(sources) {
  // Prefer a stable about:* pin as the primary label when present.
  const ordered = [...sources].sort((a, b) => {
    const ap = a.startsWith("about:") ? 0 : 1;
    const bp = b.startsWith("about:") ? 0 : 1;
    return ap - bp || (a < b ? -1 : a > b ? 1 : 0);
  });
  const joined = ordered.join(" | ");
  return joined.length <= 350 ? joined : ordered[0].slice(0, 350);
}

function richer(a, b) {
  // Prefer longer text with more distinct tokens.
  const score = t => t.length + tokens(t).length * 8;
  return score(a) >= score(b) ? a : b;
}

function rankByScore(items) {
  return items.sort((a, b) => b.score - a.score || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
}

/** Fuse independently ranked lists with RRF. lists are best-first; score becomes Σ 1/(k+rank). */
function rrfFuse(lists, k = RRF_K) {
  const fused = new Map();
  for (const list of lists) {
    list.forEach((item, index) => {
      if (!item?.id || !item?.row) return;
      const add = 1 / (k + index + 1);
      const prev = fused.get(item.id);
      if (prev) {
        prev.score += add;
      } else {
        fused.set(item.id, {id: item.id, row: item.row, score: add});
      }
    });
  }
  return rankByScore([...fused.values()]);
}

export async function memoryClient(header, env) {
  const auth = /^Bearer ([a-f0-9]{64})$/.exec(header ?? "");
  if (!auth || !env.DB) return null;
  return env.DB.prepare("SELECT workspace,can_write FROM memory_clients WHERE token_hash=?")
    .bind(await sha(auth[1])).first();
}

async function loadRecentCorpus(env, workspace, limit = BRUTE_SCAN_LIMIT) {
  const {results} = await env.DB.prepare(
    `SELECT e.id,e.vector,m.source,m.text,m.created_at,m.sources_json
     FROM memory_embeddings e
     JOIN memories m ON m.workspace=e.workspace AND m.id=e.id
     WHERE e.workspace=?
     ORDER BY m.created_at DESC
     LIMIT ?`
  ).bind(workspace, limit).all();
  return results;
}

async function neighbors(env, workspace, namespace, values, topK = 3) {
  if (env.MEMORY_INDEX) {
    try {
      const matches = (await env.MEMORY_INDEX.query(values, {namespace, topK})).matches || [];
      if (matches.length) {
        const ids = matches.map(m => m.id);
        const {results} = await env.DB.prepare(
          `SELECT id,source,text,created_at,sources_json FROM memories WHERE workspace=? AND id IN (${ids.map(() => "?").join(",")})`
        ).bind(workspace, ...ids).all();
        const rows = new Map(results.map(r => [r.id, r]));
        const mapped = matches.map(m => {
          const row = rows.get(m.id);
          if (!row) return null;
          return {id: m.id, score: Math.round((m.score ?? 0) * 1e6) / 1e6, ...row};
        }).filter(Boolean);
        if (mapped.length) return mapped;
      }
    } catch {
      // Fall through to capped brute-force if Vectorize is empty/unavailable.
    }
  }
  const results = await loadRecentCorpus(env, workspace, BRUTE_SCAN_LIMIT);
  const scored = [];
  for (const row of results) {
    let embedding;
    try { embedding = unpackVector(row.vector); } catch { continue; }
    scored.push({
      id: row.id,
      source: row.source,
      text: row.text,
      created_at: row.created_at,
      sources_json: row.sources_json,
      score: cosine(values, embedding),
    });
  }
  return scored
    .sort((a, b) => b.score - a.score || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
    .slice(0, topK);
}

async function persistVector(env, workspace, namespace, id, values) {
  // Dual-write: D1 stays authoritative for text; Vectorize accelerates ANN when bound.
  await env.DB.prepare(
    "INSERT OR REPLACE INTO memory_embeddings(workspace,id,vector) VALUES (?,?,?)"
  ).bind(workspace, id, packVector(values)).run();
  if (env.MEMORY_INDEX) {
    await env.MEMORY_INDEX.upsert([{id, namespace, values}]);
  }
}

async function deleteMemoryIds(env, workspace, ids) {
  if (!ids.length) return 0;
  const stmts = [];
  for (const id of ids) {
    stmts.push(env.DB.prepare("DELETE FROM memories WHERE workspace=? AND id=?").bind(workspace, id));
    stmts.push(env.DB.prepare("DELETE FROM memory_embeddings WHERE workspace=? AND id=?").bind(workspace, id));
  }
  await env.DB.batch(stmts);
  if (env.MEMORY_INDEX) {
    try {
      await env.MEMORY_INDEX.deleteByIds(ids);
    } catch { /* index may lag; D1 is source of truth */ }
  }
  return ids.length;
}

/**
 * Drop stale non-pin memories: older than retention days, then oldest until under maxRows.
 * Pins (about:* in source or sources_json) are never removed.
 */
export async function evictWorkspace(env, workspace, opts = {}) {
  const daysRaw = Number(opts.days ?? env.MEMORY_RETENTION_DAYS);
  const days = Number.isFinite(daysRaw) && daysRaw > 0 ? Math.min(3650, Math.trunc(daysRaw)) : RETENTION_DAYS_DEFAULT;
  const maxRaw = Number(opts.maxRows ?? env.MEMORY_MAX_ROWS);
  const maxRows = Number.isFinite(maxRaw) && maxRaw > 0 ? Math.min(100000, Math.trunc(maxRaw)) : MAX_ROWS_DEFAULT;
  let deleted = 0;
  let expired = 0;
  let capped = 0;

  // Age-out: chat/ingest chunks older than retention window.
  for (let i = 0; i < 25; i++) {
    const {results} = await env.DB.prepare(
      `SELECT id FROM memories
       WHERE workspace=? AND ${NON_PIN}
         AND created_at < datetime('now', ?)
       ORDER BY created_at ASC, id ASC
       LIMIT ?`
    ).bind(workspace, `-${days} days`, EVICT_BATCH).all();
    const ids = (results || []).map(r => r.id).filter(Boolean);
    if (!ids.length) break;
    expired += await deleteMemoryIds(env, workspace, ids);
    deleted += ids.length;
    if (ids.length < EVICT_BATCH) break;
  }

  // Soft cap: keep newest overall; evict oldest non-pins when over maxRows.
  for (let i = 0; i < 25; i++) {
    const total = await env.DB.prepare(
      "SELECT COUNT(*) AS n FROM memories WHERE workspace=?"
    ).bind(workspace).first();
    const n = Number(total?.n || 0);
    if (n <= maxRows) break;
    const need = Math.min(EVICT_BATCH, n - maxRows);
    const {results} = await env.DB.prepare(
      `SELECT id FROM memories
       WHERE workspace=? AND ${NON_PIN}
       ORDER BY created_at ASC, id ASC
       LIMIT ?`
    ).bind(workspace, need).all();
    const ids = (results || []).map(r => r.id).filter(Boolean);
    if (!ids.length) break; // only pins left at/over cap
    capped += await deleteMemoryIds(env, workspace, ids);
    deleted += ids.length;
  }

  // Orphan embeddings (row deleted elsewhere / partial failure).
  await env.DB.prepare(
    `DELETE FROM memory_embeddings
     WHERE workspace=? AND id NOT IN (SELECT id FROM memories WHERE workspace=?)`
  ).bind(workspace, workspace).run();

  return {workspace, deleted, expired, capped, days, maxRows};
}

export async function evictAllWorkspaces(env, opts = {}) {
  if (!env.DB) return {ok: false, error: "no db"};
  const {results} = await env.DB.prepare(
    "SELECT DISTINCT workspace FROM memories"
  ).all();
  const workspaces = (results || []).map(r => r.workspace).filter(Boolean);
  const reports = [];
  for (const workspace of workspaces) {
    reports.push(await evictWorkspace(env, workspace, opts));
  }
  return {ok: true, workspaces: reports};
}

export async function memory(request, env, path, reply, client) {
  if (!env.DB || !env.AI) return reply({error: "Memory unavailable"}, 503);
  client ??= await memoryClient(request.headers.get("Authorization"), env);
  if (!client) return reply({error: "Unauthorized"}, 401);
  if (request.method !== "POST") return reply({error: "Use POST"}, 405);
  const body = await request.text();
  if (body.length > 16000) return reply({error: "Payload too large"}, 413);
  let value;
  try { value = JSON.parse(body); } catch { return reply({error: "Invalid JSON"}, 400); }
  if (!value || typeof value !== "object") return reply({error: "Expected a JSON object"}, 400);
  const {workspace} = client;
  const namespace = (await sha(workspace)).slice(0, 32);
  const threshold = Number(env.DEDUPE_THRESHOLD);
  // Default 0.88 catches cross-app paraphrases; raise via DEDUPE_THRESHOLD for stricter merges.
  const dedupeAt = Number.isFinite(threshold) ? threshold : DEDUPE_DEFAULT;

  const vector = async text => {
    const response = await env.AI.run(encoder, {text: [normalize(text)]});
    const embedding = response.data?.[0];
    if (!embedding || embedding.length !== 384) throw Error("Invalid embedding");
    return embedding;
  };

  if (path === "/v1/memory/save") {
    if (!client.can_write) return reply({error: "Write scope required"}, 403);
    const {source, text} = value;
    if (typeof source !== "string" || !source.trim() || source.length > 350 ||
        typeof text !== "string" || !text.trim() || text.length > 1500) {
      return reply({error: "Use a source of 1–350 characters and a passage of 1–1500 characters"}, 400);
    }
    const cleanSource = source.trim();
    const cleanText = text.trim();
    const contentId = await sha(JSON.stringify([workspace, cleanSource, cleanText]));

    // Exact content already present.
    const existingExact = await env.DB.prepare(
      "SELECT id,source,sources_json FROM memories WHERE workspace=? AND id=?"
    ).bind(workspace, contentId).first();
    if (existingExact) {
      const sources = parseSources(existingExact.sources_json, existingExact.source);
      if (!sources.includes(cleanSource)) {
        sources.push(cleanSource);
        await env.DB.prepare(
          "UPDATE memories SET sources_json=?, source=? WHERE workspace=? AND id=?"
        ).bind(JSON.stringify(sources), displaySource(sources), workspace, contentId).run();
        return reply({id: contentId, state: "merged", sources}, 200);
      }
      return reply({id: contentId, state: "ignored", sources}, 200);
    }

    const values = await vector(cleanText);
    const near = await neighbors(env, workspace, namespace, values, 3);
    const hit = near.find(row => row.score >= dedupeAt);

    if (hit) {
      const sources = parseSources(hit.sources_json, hit.source);
      if (!sources.includes(cleanSource)) sources.push(cleanSource);
      const nextText = richer(hit.text, cleanText);
      const upgraded = nextText !== hit.text;
      const nextSource = displaySource(sources);
      if (upgraded) {
        const nextValues = await vector(nextText);
        await env.DB.prepare(
          "UPDATE memories SET text=?, source=?, sources_json=? WHERE workspace=? AND id=?"
        ).bind(nextText, nextSource, JSON.stringify(sources), workspace, hit.id).run();
        await persistVector(env, workspace, namespace, hit.id, nextValues);
      } else {
        await env.DB.prepare(
          "UPDATE memories SET source=?, sources_json=? WHERE workspace=? AND id=?"
        ).bind(nextSource, JSON.stringify(sources), workspace, hit.id).run();
      }
      return reply({id: hit.id, state: upgraded ? "merged" : "ignored", sources, score: hit.score}, 200);
    }

    await env.DB.prepare(
      "INSERT INTO memories(workspace,id,source,text,sources_json) VALUES (?,?,?,?,?)"
    ).bind(workspace, contentId, cleanSource, cleanText, JSON.stringify([cleanSource])).run();
    await persistVector(env, workspace, namespace, contentId, values);
    return reply({id: contentId, state: "saved", sources: [cleanSource]}, 201);
  }

  if (path === "/v1/memory/evict") {
    if (!client.can_write) return reply({error: "Write scope required"}, 403);
    const days = value.days;
    const maxRows = value.max_rows ?? value.maxRows;
    const report = await evictWorkspace(env, workspace, {days, maxRows});
    return reply(report);
  }

  if (path === "/v1/memory/search") {
    let {query, limit = 5} = value;
    if (typeof query !== "string" || !query.trim()) return reply({error: "Invalid query or limit"}, 400);
    query = query.trim().slice(0, 1200);
    const topK = Math.min(10, Math.max(1, Math.trunc(Number(limit)) || 5));
    const values = await vector(query);

    // Two independent ranked lists → RRF. No cross-encoder after fusion.
    const denseById = new Map();
    const putDense = (id, score, row) => {
      const prev = denseById.get(id);
      if (!prev || score > prev.score || (score === prev.score && id < prev.id)) {
        denseById.set(id, {id, score, row});
      }
    };
    const lexicalById = new Map();
    const putLexical = (id, score, row) => {
      if (!(score > 0)) return;
      const prev = lexicalById.get(id);
      if (!prev || score > prev.score || (score === prev.score && id < prev.id)) {
        lexicalById.set(id, {id, score, row});
      }
    };

    if (env.MEMORY_INDEX) {
      try {
        const matches = (await env.MEMORY_INDEX.query(values, {
          namespace,
          topK: Math.min(RRF_POOL, Math.max(topK * 5, 20)),
        })).matches || [];
        if (matches.length) {
          const ids = matches.map(row => row.id);
          const {results} = await env.DB.prepare(
            `SELECT id,source,text,created_at,sources_json FROM memories WHERE workspace=? AND id IN (${ids.map(() => "?").join(",")})`
          ).bind(workspace, ...ids).all();
          const rows = new Map(results.map(row => [row.id, row]));
          for (const hit of matches) {
            const row = rows.get(hit.id);
            if (!row) continue;
            putDense(hit.id, Math.round((hit.score ?? 0) * 1e6) / 1e6, row);
            putLexical(hit.id, lexicalBoost(query, row.source, row.text, row.sources_json), row);
          }
        }
      } catch { /* Vectorize optional */ }
    }

    // Recent brute-force keeps fresh `remember` pins in the dense list before Vectorize catches up.
    for (const row of await loadRecentCorpus(env, workspace, Math.min(BRUTE_SCAN_LIMIT, 200))) {
      let embedding;
      try { embedding = unpackVector(row.vector); } catch { continue; }
      const slim = {
        id: row.id,
        source: row.source,
        text: row.text,
        created_at: row.created_at,
        sources_json: row.sources_json,
      };
      putDense(row.id, cosine(values, embedding), slim);
      putLexical(row.id, lexicalBoost(query, row.source, row.text, row.sources_json), slim);
    }

    // Substring leg for rare tokens (e.g. "phlange") embeddings often miss.
    const rare = tokens(query).filter(t => t.length >= 4).slice(0, 5);
    if (rare.length) {
      const clauses = rare.map(() =>
        "(lower(text) LIKE ? OR lower(source) LIKE ? OR lower(IFNULL(sources_json,'')) LIKE ?)"
      );
      const binds = [];
      for (const token of rare) {
        const pat = `%${token.replace(/[%_]/g, "")}%`;
        binds.push(pat, pat, pat);
      }
      try {
        const {results} = await env.DB.prepare(
          `SELECT id,source,text,created_at,sources_json FROM memories
           WHERE workspace=? AND (${clauses.join(" OR ")})
           ORDER BY CASE WHEN source LIKE 'about:%' THEN 0 ELSE 1 END, created_at DESC
           LIMIT 30`
        ).bind(workspace, ...binds).all();
        for (const row of results) {
          putLexical(row.id, lexicalBoost(query, row.source, row.text, row.sources_json) + 1, row);
        }
      } catch { /* LIKE path best-effort */ }
    }

    const denseRanked = rankByScore([...denseById.values()]).slice(0, RRF_POOL);
    const lexicalRanked = rankByScore([...lexicalById.values()]).slice(0, RRF_POOL);
    const hits = rrfFuse([denseRanked, lexicalRanked]).slice(0, topK);
    if (!hits.length) return reply({results: []});
    return reply({
      results: hits.map(({score, row}) => ({
        id: row.id,
        source: row.source,
        sources: parseSources(row.sources_json, row.source),
        text: row.text,
        created_at: row.created_at,
        score: Math.round(score * 1e6) / 1e6,
      })),
    });
  }
  return reply({error: "Unknown memory route"}, 404);
}
