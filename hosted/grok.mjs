export function grokAvailable(env, workspace) {
  return Boolean(env.XAI_API_KEY && env.XAI_MODEL && env.GROK_WORKSPACE === workspace);
}

export async function runGrok(env, workspace, id, request = fetch) {
  if (!grokAvailable(env, workspace)) return;
  const db = env.DB;
  // Claim once, including when overlapping submissions or triggers try the same job.
  const job = await db.prepare(`INSERT OR IGNORE INTO grok_runs(workspace,id,state)
    SELECT workspace,id,'running' FROM handoff_jobs
    WHERE workspace=? AND id=? AND recipient='grok' AND answer IS NULL
      AND (SELECT count(*) FROM grok_runs WHERE started_at>=datetime('now','-1 day'))<10
    RETURNING id`).bind(workspace,id).first();
  if (!job) return;

  const {question} = await db.prepare("SELECT question FROM handoff_jobs WHERE workspace=? AND id=?")
    .bind(workspace,id).first();
  let answer;
  try {
    const response = await request("https://api.x.ai/v1/responses", {
      method: "POST",
      headers: {Authorization: "Bearer " + env.XAI_API_KEY, "Content-Type": "application/json"},
      body: JSON.stringify({
        model: env.XAI_MODEL,
        input: question,
        instructions: "Answer the submitted handoff. Reply with text only.",
        max_output_tokens: 1400,
        store: false
      }),
      signal: AbortSignal.timeout(25000)
    });
    if (!response.ok) throw Error("Provider request failed");
    const result = await response.json();
    answer = (result.output ?? []).filter(item => item.type === "message")
      .flatMap(item => item.content ?? []).filter(item => item.type === "output_text")
      .map(item => item.text).join("\n").trim().slice(0,8000);
    if (!answer) throw Error("Empty response");
  } catch {
    await db.prepare("UPDATE grok_runs SET state='failed' WHERE workspace=? AND id=?")
      .bind(workspace,id).run();
    return;
  }

  await db.batch([
    db.prepare("UPDATE handoff_jobs SET answer=? WHERE workspace=? AND id=? AND answer IS NULL")
      .bind(answer,workspace,id),
    db.prepare("UPDATE grok_runs SET state='complete' WHERE workspace=? AND id=?")
      .bind(workspace,id)
  ]);
}

export async function drainGrok(env) {
  const workspace = env.GROK_WORKSPACE;
  if (!workspace || !grokAvailable(env, workspace)) return;
  const {results} = await env.DB.prepare(`SELECT id FROM handoff_jobs AS job
    WHERE workspace=? AND recipient='grok' AND answer IS NULL AND NOT EXISTS
      (SELECT 1 FROM grok_runs WHERE workspace=job.workspace AND id=job.id)
    ORDER BY created_at,id LIMIT 3`).bind(workspace).all();
  await Promise.all(results.map(({id}) => runGrok(env, workspace, id)));
}
