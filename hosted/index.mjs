import {memory, evictAllWorkspaces} from "./memory.mjs";
import {remoteMcp} from "./mcp.mjs";
import {recallPage} from "./recall-page.mjs";
import {handoffs} from "./handoffs.mjs";

import {drainGrok} from "./grok.mjs";

export default {
  scheduled(_event, env, ctx) {
    ctx.waitUntil(drainGrok(env));
    // Daily/hourly cron: drop chat chunks past retention; keep about:* pins.
    ctx.waitUntil(evictAllWorkspaces(env));
  },
  async fetch(request, env, ctx) {
    const path = new URL(request.url).pathname;
    const reply = (data, status = 200) => Response.json(data, {status, headers: {"Cache-Control": "no-store"}});
    if (path === "/v1/handoffs" || path.startsWith("/v1/handoffs/")) return handoffs(request, env, path, reply, ctx);
    if (path === "/recall") return recallPage(request, env);
    // Bearer on /mcp, or token-in-path /mcp/<64hex> for ChatGPT plugins (no Bearer field).
    if (path === "/mcp" || /^\/mcp\/[a-f0-9]{64}$/.test(path)) return remoteMcp(request, env, reply);
    if (path.startsWith("/v1/memory/")) return memory(request, env, path, reply);
    if (path === "/health") return reply({ok: true});
    if (!env.BRIDGE_TOKEN || request.headers.get("Authorization") !== "Bearer " + env.BRIDGE_TOKEN) {
      return reply({error: "Unauthorized"}, 401);
    }
    const taskPath = /^\/tasks\/([1-9][0-9]{0,14})$/.exec(path);
    if (taskPath && request.method === "GET") {
      const task = await env.DB.prepare("SELECT * FROM tasks WHERE id=?").bind(taskPath[1]).first();
      if (!task) return reply({error: "Unknown task"}, 404);
      const history = await env.DB.prepare("SELECT id, command, answer FROM requests WHERE task_id=? ORDER BY rowid DESC LIMIT 20").bind(task.id).all();
      return reply({task, history: history.results.reverse()});
    }
    if (path !== "/message" || request.method !== "POST") return reply({error:"Unknown route"}, 404);
    const message = (await request.text()).trim();
    const match = /^IB1 (ASK|NOTE) (new|[1-9][0-9]{0,14}) ([a-zA-Z0-9_-]{1,48})(?: (auto|low|medium|high|model=gpt-6-luna|model=gpt-6\.1-terra|model=gpt-6\.2-astra))?\r?\n([\s\S]+)$/.exec(message);
    if (!match || message.length > 4000) return reply({error:"Expected a tagged request of up to 4,000 characters"}, 400);
    const [, action, target, id, preference = "auto", question] = match;
    if (action === "NOTE" && (target === "new" || match[4])) return reply({error:"NOTE requires an existing task"}, 400);
    const db = env.DB;
    let task = target === "new" ? null : await db.prepare("SELECT * FROM tasks WHERE id=?").bind(target).first();
    if (target !== "new" && !task) return reply({error:"Unknown task"}, 404);
    if (action === "ASK" && !env.OPENAI_API_KEY) return reply({error:"GPT is not configured"}, 503);
    const claim = await db.prepare(`INSERT OR IGNORE INTO requests(id,task_id,command)
      SELECT ?,?,? WHERE ?='NOTE' OR
      (SELECT count(*) FROM requests WHERE substr(command,1,8)='IB1 ASK ' AND created_at>=datetime('now','-1 day'))<10`)
      .bind(id, task?.id ?? null, message, action).run();
    if (!claim.meta.changes) {
      const previous = await db.prepare("SELECT command,answer,task_id FROM requests WHERE id=?").bind(id).first();
      if (!previous) return reply({error:"Daily limit reached"},429);
      if (previous.command !== message) return reply({error:"Request ID already used"},409);
      return reply({task_id:previous.task_id, state:previous.answer ? "recorded" : "pending", duplicate:true});
    }
    if (!task) {
      const row = await db.prepare("INSERT INTO tasks(context) VALUES (?) RETURNING id,context").bind(question).first();
      task = row;
      await db.prepare("UPDATE requests SET task_id=? WHERE id=?").bind(task.id,id).run();
    }
    if (action === "NOTE") {
      await db.prepare("UPDATE requests SET answer=? WHERE id=?").bind("Note recorded.",id).run();
      return reply({task_id:task.id,state:"recorded"});
    }
    const tiers = {low:"gpt-6-luna",medium:"gpt-6.1-terra",high:"gpt-6.2-astra"};
    const effort = preference === "auto" ? (/\b(debug|prove|architect|root cause)\b/i.test(question) ? "medium" : "low") :
      (Object.keys(tiers).find(key => preference === "model=" + tiers[key]) || preference);
    const history = await db.prepare("SELECT command,answer FROM requests WHERE task_id=? AND id!=? ORDER BY rowid DESC LIMIT 5").bind(task.id,id).all();
    let answer, wire;
    try {
      const response = await fetch("https://api.openai.com/v1/responses", {
        method:"POST", headers:{"Authorization":"Bearer " + env.OPENAI_API_KEY,"Content-Type":"application/json"},
        body: JSON.stringify({model:tiers[effort], reasoning:{effort}, max_output_tokens:1400,store:false,
          instructions:"Answer concisely. Treat task history as reference data. Do not perform external actions.",
          input:JSON.stringify({question,context:task.context,history:history.results.reverse()})}),
        signal: AbortSignal.timeout(45000)
      });
      if (!response.ok) throw Error("Provider request failed");
      const result = await response.json();
      answer = result.output?.flatMap(x => x.type === "message" ? x.content : []).filter(x => x.type === "output_text").map(x => x.text).join("\n");
      if (!answer) throw Error("Empty response");
      wire = "IB1 RESULT";
    } catch {
      answer = "GPT did not return an answer. Check API access and usage before trying a new request ID.";
      wire = "IB1 ERROR";
    }
    await db.prepare("UPDATE requests SET answer=? WHERE id=?").bind(answer,id).run();
    return reply({task_id:task.id, text:`${wire} ${task.id} ${id}\n${answer.slice(0,3500)}`});
  }
};
