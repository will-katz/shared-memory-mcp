import {memory, memoryClient} from "./memory.mjs";

const escape = value => String(value).replace(/[&<>"']/g, char =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[char]);
const json = (value,status=200) => Response.json(value,{status});

function page(content="", status=200) {
  return new Response(`<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Project memory</title><main><h1>Project memory</h1><form method="post" action="/recall"><p><label>Workspace access token <input type="password" name="token" maxlength="64" required autocomplete="off"></label></p><p><label>Search project memory <input name="query" maxlength="1200" required></label></p><button>Search</button></form>${content}</main></html>`,{
    status, headers:{"Content-Type":"text/html; charset=utf-8","Cache-Control":"no-store",
    "Content-Security-Policy":"default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff"}
  });
}

export async function recallPage(request, env) {
  if (request.method==="GET") return page();
  if (request.method!=="POST") return new Response(null,{status:405,headers:{Allow:"GET, POST"}});
  // The form requires an explicit token on each POST and uses no ambient session cookies.
  const input=await request.text();
  if (input.length>8000) return page("<p>Search is too long.</p>",413);
  const form=new URLSearchParams(input);
  const auth="Bearer "+(form.get("token")??"");
  const client=await memoryClient(auth,env);
  if (!client || client.can_write !== 0) return page("<p>Use a read-only workspace access token.</p>",401);
  try {
    const api=await memory(new Request(request.url,{method:"POST",body:JSON.stringify({query:form.get("query")??""})}),
      env,"/v1/memory/search",json,client);
    if (!api.ok) return page("<p>Search could not be completed.</p>",api.status);
    const {results}=await api.json();
    return page(results.length?"<h2>Results</h2><ol>"+results.map(item=>
      `<li><p>${escape(item.text)}</p><p>Source: ${escape(item.source)} · ${escape(item.created_at)}</p></li>`).join("")+"</ol>":
      "<p>No matching passages.</p>");
  } catch {
    return page("<p>Memory is temporarily unavailable.</p>",503);
  }
}
