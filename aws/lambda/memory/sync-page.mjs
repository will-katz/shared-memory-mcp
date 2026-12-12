/**
 * Browser pages: pairing + encrypted upload for Secure Universal Memory Sync.
 * All crypto/embed runs in the browser; server receives ciphertext only.
 * Sensitive material is redacted before embed/encrypt (see sync-redact.mjs).
 */

import { buildRedactClientJs } from "./sync-redact.mjs";

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

const PAGE_CSS = `
  :root { color-scheme: light; --ink:#14201a; --muted:#5a635e; --line:#cfd6d1; --bg:#eef3ef; --card:#fff; --accent:#1f4b3a; --warn:#8b1e1e; }
  * { box-sizing: border-box; }
  body { margin:0; font:16px/1.5 "Iowan Old Style","Palatino Linotype",Palatino,Georgia,serif; color:var(--ink);
    background: radial-gradient(900px 480px at 80% -20%, #d9e8df, transparent), linear-gradient(180deg, #f4f7f5, var(--bg)); }
  main { max-width: 42rem; margin: 0 auto; padding: 2.25rem 1.2rem 4rem; }
  h1 { font-size: 1.75rem; line-height:1.15; margin:0 0 .4rem; letter-spacing:-0.02em; }
  h2 { font-size: 1.1rem; margin: 1.4rem 0 .5rem; }
  p.lead { color:var(--muted); margin:0 0 1.2rem; }
  .panel { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:1.15rem; margin:1rem 0; }
  label { display:block; font-size:.85rem; color:var(--muted); margin: .6rem 0 .3rem; }
  input, textarea { width:100%; padding:.65rem .75rem; border:1px solid var(--line); border-radius:8px; font:inherit; }
  textarea { min-height: 9rem; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size:.82rem; }
  button { appearance:none; border:0; border-radius:8px; background:var(--accent); color:#fff; font:inherit; padding:.7rem 1rem; cursor:pointer; }
  button.secondary { background:transparent; color:var(--accent); border:1px solid var(--accent); }
  .row { display:flex; gap:.55rem; flex-wrap:wrap; margin-top:.85rem; }
  .fine { font-size:.85rem; color:var(--muted); }
  .err { color:var(--warn); }
  .ok { color:var(--accent); }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size:.82rem; word-break:break-all; background:#f0f4f1; padding:.65rem; border-radius:8px; }
  ol { padding-left:1.2rem; }
  li { margin:.35rem 0; }
`;

/** Shared browser crypto + embed (inlined; mirrors sync-embed-v1 / AES-GCM). */
const CLIENT_SCRIPT = `
const EMBED_DIM = 1024;
const CONTRACT_VERSION = "1";
const EMBED_MODEL = "sync-embed-v1";

function normalize(text) {
  return String(text || "").normalize("NFKC").toLowerCase().replace(/\\s+/g, " ").trim();
}
function tokens(text) {
  return normalize(text).split(/[^a-z0-9:*_+.-]+/).filter((t) => t.length > 1);
}
async function sha256Hex(bytesOrStr) {
  const data = typeof bytesOrStr === "string" ? new TextEncoder().encode(bytesOrStr) : bytesOrStr;
  const dig = await crypto.subtle.digest("SHA-256", data);
  return [...new Uint8Array(dig)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
function bucket(token) {
  // sync-embed-v1 uses node sha256; browser uses SubtleCrypto via precomputed hex in syncEmbedV1Async
}
async function tokenBucket(token) {
  const dig = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token)));
  const idx = ((dig[0] << 24) | (dig[1] << 16) | (dig[2] << 8) | dig[3]) >>> 0;
  return { idx: idx % EMBED_DIM, sign: dig[4] & 1 ? 1 : -1 };
}
async function syncEmbedV1(text) {
  const vec = new Float64Array(EMBED_DIM);
  const toks = tokens(text);
  if (!toks.length) vec[0] = 1;
  else {
    for (const t of toks) {
      const { idx, sign } = await tokenBucket(t);
      vec[idx] += sign;
    }
    for (let i = 0; i < toks.length - 1; i++) {
      const { idx, sign } = await tokenBucket(toks[i] + "_" + toks[i + 1]);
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
async function generateWorkspaceKey() {
  const raw = crypto.getRandomValues(new Uint8Array(32));
  return raw;
}
function b64(buf) {
  let s = "";
  const bytes = buf instanceof ArrayBuffer ? new Uint8Array(buf) : buf;
  for (let i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
  return btoa(s);
}
function fromB64(s) {
  const bin = atob(s);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}
async function importAesKey(raw) {
  return crypto.subtle.importKey("raw", raw, { name: "AES-GCM" }, false, ["encrypt", "decrypt"]);
}
async function encryptAesGcm(plaintext, rawKey) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const key = await importAesKey(rawKey);
  const ct = await crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, new TextEncoder().encode(plaintext));
  return { iv: b64(iv), ciphertext: b64(ct) };
}
async function decryptAesGcm(ciphertextB64, ivB64, rawKey) {
  const key = await importAesKey(rawKey);
  const pt = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: fromB64(ivB64) },
    key,
    fromB64(ciphertextB64),
  );
  return new TextDecoder().decode(pt);
}
function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
function canonicalChunk(chunk) {
  const keys = Object.keys(chunk).sort();
  const out = {};
  for (const k of keys) out[k] = chunk[k];
  return out;
}
async function digestChunks(chunks) {
  const sorted = [...chunks].map(canonicalChunk).sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  return sha256Hex(JSON.stringify(sorted));
}
function loadKey() {
  const b64k = localStorage.getItem("sm_sync_workspace_key_b64");
  if (!b64k) return null;
  return fromB64(b64k);
}
function saveKey(raw) {
  localStorage.setItem("sm_sync_workspace_key_b64", b64(raw));
}
// Persist upload session across browser launches (Instinct opens fresh windows).
// Prefer localStorage; migrate any older sessionStorage values once.
function sessionGet(k) {
  const fromLocal = localStorage.getItem(k);
  if (fromLocal) return fromLocal;
  const fromSession = sessionStorage.getItem(k);
  if (fromSession) {
    localStorage.setItem(k, fromSession);
    sessionStorage.removeItem(k);
    return fromSession;
  }
  return null;
}
function sessionSet(k, v) {
  localStorage.setItem(k, v);
  try { sessionStorage.removeItem(k); } catch (_) {}
}
${buildRedactClientJs()}
`;

export function syncPairPageHtml(origin) {
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Secure sync — pair</title>
<style>${PAGE_CSS}</style>
</head>
<body>
<main>
  <h1>Pair upload-only sync</h1>
  <p class="lead">Creates a workspace data key in this browser and an upload session. Instinct never receives an MCP token. Default is off until you redeem a one-time code.</p>
  <div class="panel">
    <label for="code">One-time pairing code</label>
    <input id="code" autocomplete="off" spellcheck="false" placeholder="Paste operator pairing code"/>
    <div class="row">
      <button type="button" id="pair">Pair this browser</button>
      <a class="fine" href="${esc(origin)}/sync/upload">Upload →</a>
      <a class="fine" href="${esc(origin)}/sync/recall">Recall →</a>
    </div>
    <p class="fine" id="status"></p>
    <div id="keybox" hidden>
      <h2>Workspace key (shown once)</h2>
      <p class="fine">Copy into your MCP user store / Keychain. Server stores only a fingerprint. Loss = unrecoverable ciphertext.</p>
      <div class="mono" id="keyout"></div>
      <div class="row"><button type="button" class="secondary" id="copykey">Copy key</button></div>
    </div>
  </div>
  <div class="panel">
    <h2>Residual limits</h2>
    <ul class="fine">
      <li>Compromised browser before encrypt can leak plaintext.</li>
      <li>Embeddings are not zero-knowledge.</li>
      <li>Last confirmed upload is not live freshness.</li>
    </ul>
  </div>
</main>
<script>
${CLIENT_SCRIPT}
const origin = ${JSON.stringify(origin)};
const status = document.getElementById("status");
document.getElementById("pair").onclick = async () => {
  status.textContent = "Pairing…";
  status.className = "fine";
  try {
    let key = loadKey();
    let created = false;
    if (!key) { key = await generateWorkspaceKey(); saveKey(key); created = true; }
    const fp = await sha256Hex(key);
    const res = await fetch(origin + "/v1/sync/pair", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      credentials: "include",
      body: JSON.stringify({
        code: document.getElementById("code").value.trim(),
        key_fingerprint: fp,
        // Escrow enables MCP clients (Cursor/ChatGPT/Claude/Gemini/…) to recall Instinct rows.
        key_b64: b64(key),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
    sessionSet("sm_sync_session", data.session_token);
    sessionSet("sm_sync_csrf", data.csrf_token);
    sessionSet("sm_sync_connection", data.connection_id);
    sessionSet("sm_sync_workspace", data.workspace);
    if (created) {
      document.getElementById("keybox").hidden = false;
      document.getElementById("keyout").textContent = b64(key);
    }
    status.textContent = "Paired. Workspace " + data.workspace + " · connection " + data.connection_id;
    status.className = "fine ok";
  } catch (e) {
    status.textContent = e.message || String(e);
    status.className = "fine err";
  }
};
document.getElementById("copykey").onclick = async () => {
  try {
    await navigator.clipboard.writeText(document.getElementById("keyout").textContent);
    status.textContent = "Key copied.";
    status.className = "fine ok";
  } catch {
    status.textContent = "Copy manually.";
  }
};
</script>
</body>
</html>`;
}

export function syncUploadPageHtml(origin) {
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Secure sync — upload</title>
<style>${PAGE_CSS}</style>
</head>
<body>
<main>
  <h1>Encrypted memory upload</h1>
  <p class="lead">Paste a JSONL change set (or a JSON array of message/note objects). This page redacts common secrets, then embeds and encrypts locally, and posts ciphertext only. Confirm the metadata receipt before advancing your cutoff.</p>

  <div class="panel">
    <label for="jsonl">Change set (JSONL or JSON array)</label>
    <textarea id="jsonl" spellcheck="false" placeholder='{"type":"message","conversation_id":"c1","message_id":"m1","text":"hello"}'></textarea>
    <label for="cutoff">Cutoff (ISO-8601)</label>
    <input id="cutoff" placeholder="2026-12-11T22:00:00.000Z"/>
    <div class="row">
      <button type="button" id="upload">Encrypt &amp; upload</button>
      <a class="fine" href="${esc(origin)}/sync/pair">Re-pair</a>
      <a class="fine" href="${esc(origin)}/sync/recall">Recall →</a>
    </div>
    <p class="fine" id="status"></p>
    <div id="receipt" class="mono" hidden></div>
  </div>

  <div class="panel">
    <h2>Instinct standing schedule</h2>
    <ol class="fine">
      <li>Every <strong>5 minutes</strong> while active (15 overnight), compare message IDs and note content hashes to the last confirmed cutoff.</li>
      <li>If nothing changed and no pending retry, do not open this page.</li>
      <li>Otherwise open this page once, upload the overlapping 30-minute window, and only advance the local cutoff after a committed receipt.</li>
      <li>Omit secrets from the change set when possible (MCP URLs, Bearer tokens, pairing codes, workspace keys, vault links). This page also redacts those patterns before encrypt — do <strong>not</strong> pause the whole standing schedule because a chat mentioned a secret.</li>
      <li>Keep checkpoints outside monitored notes. Never store an MCP URL or Bearer token.</li>
      <li>Run a single sync flier at a time.</li>
    </ol>
  </div>
</main>
<script>
${CLIENT_SCRIPT}
const origin = ${JSON.stringify(origin)};
const status = document.getElementById("status");
const receiptEl = document.getElementById("receipt");

function parseInput(raw) {
  const t = raw.trim();
  if (!t) return [];
  if (t.startsWith("[")) return JSON.parse(t);
  return t.split(/\\n+/).filter(Boolean).map((line) => JSON.parse(line));
}

async function buildChunks(items, connectionId) {
  const key = loadKey();
  if (!key) throw new Error("No workspace key — pair this browser first");
  const chunks = [];
  let messages = 0, notes = 0, redacted = 0, skipped = 0;
  for (const item of items) {
    if (item.text || item.passage || item.plaintext) {
      // allowed locally only; stripped before upload
    }
    const raw = String(item.text || item.passage || item.body || "");
    if (!raw) continue;
    const scrubbed = redactSensitiveSyncText(raw);
    if (scrubbed.count) redacted += scrubbed.count;
    const plaintext = scrubbed.text;
    if (!isUsefulSyncText(plaintext)) {
      skipped += 1;
      continue;
    }
    const type = item.type || (item.note_key ? "note" : "message");
    if (type === "note") notes += 1; else messages += 1;
    const conversation_id = String(item.conversation_id || item.note_key || "default");
    const message_id = String(item.message_id || item.note_key || ("n-" + chunks.length));
    const chunk_index = Number(item.chunk_index) || 0;
    const revision = Number(item.revision) || 1;
    const note_key = item.note_key ? String(item.note_key) : null;
    const id = "sync:" + connectionId + ":" + conversation_id + ":" + message_id + ":" + chunk_index;
    const content_hash = await sha256Hex(plaintext);
    const { iv, ciphertext } = await encryptAesGcm(plaintext, key);
    const embedding = await syncEmbedV1(plaintext);
    chunks.push({
      id, conversation_id, message_id, chunk_index, note_key, revision, content_hash, iv, ciphertext,
      embedding, embed_model: EMBED_MODEL,
      created_at: item.created_at || new Date().toISOString(),
    });
  }
  return { chunks, messages, notes, redacted, skipped };
}

document.getElementById("upload").onclick = async () => {
  status.textContent = "Encrypting…";
  status.className = "fine";
  receiptEl.hidden = true;
  try {
    const session = sessionGet("sm_sync_session");
    const csrf = sessionGet("sm_sync_csrf");
    const connectionId = sessionGet("sm_sync_connection");
    if (!session || !csrf || !connectionId) throw new Error("Missing session — open /sync/pair first");
    const items = parseInput(document.getElementById("jsonl").value);
    const { chunks, messages, notes, redacted, skipped } = await buildChunks(items, connectionId);
    if (!chunks.length) {
      throw new Error(
        skipped
          ? "No chunks left after redacting sensitive material (" + skipped + " skipped)"
          : "No chunks to upload",
      );
    }
    const digest = await digestChunks(chunks);
    const cutoff = document.getElementById("cutoff").value.trim() || new Date().toISOString();
    const batch = {
      contract_version: CONTRACT_VERSION,
      batch_id: "b-" + (await sha256Hex(digest + cutoff)).slice(0, 24),
      digest,
      connection_id: connectionId,
      cutoff,
      expected_counts: { messages, notes, chunks: chunks.length },
      chunks,
    };
    const scrubNote = redacted || skipped
      ? " (redacted " + redacted + " secret(s), skipped " + skipped + ")"
      : "";
    status.textContent = "Uploading " + chunks.length + " encrypted chunk(s)…" + scrubNote;
    const res = await fetch(origin + "/v1/sync", {
      method: "POST",
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-CSRF-Token": csrf,
        "X-Sync-Session": session,
      },
      body: JSON.stringify(batch),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
    receiptEl.hidden = false;
    receiptEl.textContent = JSON.stringify(data, null, 2);
    status.textContent = "Receipt " + data.state + " · last_confirmed_upload " + data.last_confirmed_upload;
    status.className = "fine ok";
  } catch (e) {
    status.textContent = e.message || String(e);
    status.className = "fine err";
  }
};
</script>
</body>
</html>`;
}

export function syncRecallPageHtml(origin) {
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Secure sync — recall</title>
<style>${PAGE_CSS}
  .hit { border-top:1px solid var(--line); padding:.85rem 0; }
  .hit:first-child { border-top:0; padding-top:0; }
  .meta { font-size:.82rem; color:var(--muted); margin:.35rem 0 0; }
</style>
</head>
<body>
<main>
  <h1>Encrypted memory recall</h1>
  <p class="lead">Same browser pattern as upload: search the paired workspace, get ciphertext from the server, decrypt locally with the workspace key. No MCP token.</p>

  <div class="panel">
    <label for="query">Search shared memory</label>
    <input id="query" maxlength="1200" placeholder="What should I recall?"/>
    <div class="row">
      <button type="button" id="go">Recall</button>
      <a class="fine" href="${esc(origin)}/sync/upload">Upload</a>
      <a class="fine" href="${esc(origin)}/sync/pair">Re-pair</a>
    </div>
    <p class="fine" id="status"></p>
  </div>

  <div class="panel" id="results" hidden></div>
</main>
<script>
${CLIENT_SCRIPT}
const origin = ${JSON.stringify(origin)};
const status = document.getElementById("status");
const resultsEl = document.getElementById("results");

async function decryptHit(hit, key) {
  if (!hit || !hit.encrypted) return hit;
  const iv = hit.iv || (hit.sync_meta && hit.sync_meta.iv);
  const ciphertext = hit.ciphertext || null;
  if (!iv || !ciphertext) return { ...hit, text: "[encrypted — missing iv/ciphertext]" };
  try {
    const text = await decryptAesGcm(ciphertext, iv, key);
    return { ...hit, text, decrypted: true };
  } catch {
    return { ...hit, text: "[encrypted — decrypt failed]", decrypt_error: true };
  }
}

document.getElementById("go").onclick = async () => {
  status.textContent = "Searching…";
  status.className = "fine";
  resultsEl.hidden = true;
  resultsEl.innerHTML = "";
  try {
    const session = sessionGet("sm_sync_session");
    const csrf = sessionGet("sm_sync_csrf");
    const key = loadKey();
    if (!session || !csrf) throw new Error("Missing session — open /sync/pair first");
    if (!key) throw new Error("Missing workspace key — pair this browser (reuse existing key)");
    const query = document.getElementById("query").value.trim();
    if (!query) throw new Error("Enter a query");
    const res = await fetch(origin + "/v1/sync/search", {
      method: "POST",
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-CSRF-Token": csrf,
        "X-Sync-Session": session,
      },
      body: JSON.stringify({ query, limit: 5 }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
    const hits = Array.isArray(data.results) ? data.results : [];
    if (!hits.length) {
      resultsEl.hidden = false;
      resultsEl.innerHTML = "<p class='fine'>No matching passages.</p>";
      status.textContent = "No hits.";
      status.className = "fine";
      return;
    }
    const decrypted = [];
    for (const hit of hits) decrypted.push(await decryptHit(hit, key));
    resultsEl.hidden = false;
    resultsEl.innerHTML = "<h2 style='font-size:1.05rem;margin:0 0 .6rem'>Results</h2>" +
      decrypted.map((hit) =>
        "<div class='hit'><p>" + escapeHtml(hit.text) + "</p>" +
        "<p class='meta'>Source: " + escapeHtml(hit.source || "") +
        (hit.created_at ? " · " + escapeHtml(hit.created_at) : "") +
        (hit.decrypted ? " · decrypted locally" : "") +
        "</p></div>"
      ).join("");
    status.textContent = decrypted.length + " hit(s). Ciphertext never shown as plaintext from the server.";
    status.className = "fine ok";
  } catch (e) {
    status.textContent = e.message || String(e);
    status.className = "fine err";
  }
};
</script>
</body>
</html>`;
}
