import {grokAvailable, runGrok} from "./grok.mjs";

// A workspace-scoped pull inbox. Authenticate each agent separately.
const digest = async value => Array.from(new Uint8Array(
  await crypto.subtle.digest("SHA-256",new TextEncoder().encode(value))),
  byte=>byte.toString(16).padStart(2,"0")).join("");
const label = /^[a-zA-Z0-9_-]{1,64}$/;

export async function handoffs(request, env, path, reply, ctx) {
  const match=/^Bearer ([a-f0-9]{64})$/.exec(request.headers.get("Authorization")??"");
  if (!match) return reply({error:"Unauthorized"},401);
  const db=env.DB;
  const c=await db.prepare("SELECT workspace,agent FROM handoff_clients WHERE token_hash=?")
    .bind(await digest(match[1])).first();
  if (!c) return reply({error:"Unauthorized"},401);
  if (request.method==="GET" && path==="/v1/handoffs/inbox") {
    const {results}=await db.prepare("SELECT id,sender,question,created_at FROM handoff_jobs WHERE workspace=? AND recipient=? AND answer IS NULL ORDER BY created_at,id LIMIT 20")
      .bind(c.workspace,c.agent).all();
    return reply({jobs:results});
  }
  const identified=/^\/v1\/handoffs\/([a-zA-Z0-9_-]{1,64})$/.exec(path);
  if (identified && request.method==="GET") {
    const row=await db.prepare("SELECT id,sender,recipient,question,answer FROM handoff_jobs WHERE workspace=? AND id=? AND (sender=? OR recipient=?)")
      .bind(c.workspace,identified[1],c.agent,c.agent).first();
    if (!row) return reply({error:"Unknown handoff"},404);
    if (row.recipient === "grok" && grokAvailable(env,c.workspace)) {
      const run = await db.prepare(`SELECT CASE WHEN state='running' AND
        started_at<datetime('now','-5 minutes') THEN 'interrupted' ELSE state END AS state
        FROM grok_runs WHERE workspace=? AND id=?`).bind(c.workspace,row.id).first();
      row.state = row.answer !== null ? "complete" : run?.state ?? "pending";
    }
    return reply(row);
  }
  if (request.method!=="POST") return reply({error:"Unknown route"},404);
  const raw=await request.text();
  if(raw.length>12000)return reply({error:"Payload too large"},413);
  let input;
  try {input=JSON.parse(raw);} catch {return reply({error:"Invalid JSON"},400);}
  if (!input || typeof input!=="object") return reply({error:"Expected a JSON object"},400);
  if (path==="/v1/handoffs") {
    const {id,recipient,question}=input;
    if (typeof id!=="string"||!label.test(id)||typeof recipient!=="string"||!label.test(recipient)||
        typeof question!=="string"||!question.trim()||question.length>4000)
      return reply({error:"Invalid handoff"},400);
    const known=await db.prepare("SELECT 1 FROM handoff_clients WHERE workspace=? AND agent=?").bind(c.workspace,recipient).first();
    const hostedGrok = recipient === "grok" && grokAvailable(env,c.workspace);
    if (!known && !hostedGrok) return reply({error:"Recipient unavailable"},404);
    await db.prepare("INSERT OR IGNORE INTO handoff_jobs(workspace,id,sender,recipient,question) VALUES (?,?,?,?,?)")
      .bind(c.workspace,id,c.agent,recipient,question).run();
    const saved=await db.prepare("SELECT sender,recipient,question,answer FROM handoff_jobs WHERE workspace=? AND id=?").bind(c.workspace,id).first();
    if (saved.sender!==c.agent||saved.recipient!==recipient||saved.question!==question)
      return reply({error:"Request ID already used"},409);
    if (hostedGrok && saved.answer === null) ctx.waitUntil(runGrok(env,c.workspace,id));
    return reply({id,state:saved.answer===null?"pending":"complete"});
  }
  if (identified) {
    if (c.agent === "grok" && grokAvailable(env,c.workspace))
      return reply({error:"Hosted participant replies automatically"},403);
    const {answer}=input;
    if (typeof answer!=="string"||!answer.trim()||answer.length>8000) return reply({error:"Invalid answer"},400);
    await db.prepare("UPDATE handoff_jobs SET answer=? WHERE workspace=? AND id=? AND recipient=? AND answer IS NULL")
      .bind(answer,c.workspace,identified[1],c.agent).run();
    const row=await db.prepare("SELECT answer FROM handoff_jobs WHERE workspace=? AND id=? AND recipient=?")
      .bind(c.workspace,identified[1],c.agent).first();
    if (!row) return reply({error:"Unknown handoff"},404);
    if (row.answer!==answer) return reply({error:"An answer already exists"},409);
    return reply({id:identified[1],state:"complete"});
  }
  return reply({error:"Unknown route"},404);
}
