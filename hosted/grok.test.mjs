import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {DatabaseSync} from "node:sqlite";
import test from "node:test";
import worker from "./index.mjs";
import {runGrok} from "./grok.mjs";

test("hosted handoffs isolate workspaces, claim once, and record provider outcomes", async () => {
  const sqlite = new DatabaseSync(":memory:");
  for (const schema of ["handoffs.sql","grok.sql"]) {
    sqlite.exec(readFileSync(new URL(schema,import.meta.url),"utf8"));
  }
  const DB = {
    prepare(sql) {
      const statement = sqlite.prepare(sql);
      return {bind(...args) {
        return {
          first: async () => statement.get(...args),
          run: async () => ({meta:statement.run(...args)})
        };
      }};
    },
    async batch(statements) {
      for (const statement of statements) await statement.run();
    }
  };
  const token = "a".repeat(64);
  const hash = Buffer.from(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(token))).toString("hex");
  sqlite.prepare("INSERT INTO handoff_clients VALUES (?,?,?)").run(hash,"pilot","codex");
  const env = {DB,GROK_WORKSPACE:"pilot",XAI_API_KEY:"test",XAI_MODEL:"mock-grok"};
  const jobs = [];
  const request = (path, data) => new Request("https://example.test/v1/handoffs" + path,{
    headers:{Authorization:"Bearer " + token},
    ...(data && {method:"POST",body:JSON.stringify(data)})
  });
  const originalFetch = globalThis.fetch;
  let attempts = 0;
  globalThis.fetch = async (url, options) => {
    attempts++;
    assert.equal(url,"https://api.x.ai/v1/responses");
    const body = JSON.parse(options.body);
    assert.equal(body.model,"mock-grok");
    assert.equal(body.store,false);
    if (body.input === "Fail") return new Response(null,{status:503});
    assert.equal(body.input,"Review this plan");
    return Response.json({output:[{type:"message",content:[{type:"output_text",text:"Grok review"}]}]});
  };
  try {
    for (const [id,question] of [["review","Review this plan"],["review","Review this plan"],["failed","Fail"]]) {
      const response = await worker.fetch(request("",{id,recipient:"grok",question}),env,
        {waitUntil: work => jobs.push(work)});
      assert.equal(response.status,200);
    }
    await Promise.all(jobs);
    await runGrok(env,"other","review");
    assert.equal(attempts,2);
    const reviewed = await worker.fetch(request("/review"),env);
    assert.deepEqual(await reviewed.json(),{id:"review",sender:"codex",recipient:"grok",question:"Review this plan",answer:"Grok review",state:"complete"});
    const failed = await worker.fetch(request("/failed"),env);
    assert.equal((await failed.json()).state,"failed");
  } finally {
    globalThis.fetch = originalFetch;
    sqlite.close();
  }
});
