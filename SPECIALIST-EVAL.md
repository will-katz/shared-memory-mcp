# Local specialist pilot

The Qwen 2.5 Coder 0.5B specialist did not outperform the matched Qwen 2.5 0.5B generalist. Both ran on this Mac via Ollama on the same five code-review prompts. The specialist earned 0/20 rubric points versus 1/20 for the generalist, and its median response took 0.945 seconds versus 0.806 seconds. Neither result supports sending real reviews to the specialist. No paid calls or private chats were used.

The local generalist is a **proxy**, not Cursor, Claude, ChatGPT, or Instinct. For the separate comparison with this chat's actual host model, see [Cursor comparison](CURSOR-EVAL.md). Repeat the calculations from the captured answers and grades without model calls:

```sh
.venv/bin/python evaluation.py replay examples/eval-local.json
.venv/bin/python evaluation.py replay examples/eval-cursor.json
```

For a new candidate, use `evaluation.py prompts` to collect the real host's answers, `collect --role specialist` for a local model, `ballot` for anonymous paired grading, and `decide` to evaluate the results. Only `decide --gate <new-file>` on a qualifying real-host comparison produces an evidence file. The tests and replay commands do not change routing.

## What was measured

2026-12-10, Apple Silicon, Ollama 0.40.19, local Q4_K_M weights (about 398 MB per model). Both models processed the same five inputs through the production review adapter, sequentially, with one fresh conversation per case and the production default of 256 output tokens. Latency is elapsed wall time for model verification + complete response, including any loading; it excludes downloading weights, grading, the MCP round trip, and host synthesis. One run per case, not a latency distribution or an estimate of token savings. Actual host latency was not instrumented.

The local fixture contains the authored problems, unedited model responses, model digests, timings and answer-bound grades. No private source, paths or account identifiers. The four defect cases scored 0 / 0 for local generalist / specialist; on the correct control the generalist got 0.25, the specialist 0. Both missed, for example, that SQLite replacing a customer deletes existing invoices.

## Rubric and decision

The five examples are independently written, not private commits: a reduction of the historical [Java binary-search overflow](https://bugs.openjdk.org/browse/JDK-5045582), [SQLite REPLACE with related rows](https://www.sqlite.org/lang_conflict.html), [partial raw writes](https://docs.python.org/3/library/io.html#io.RawIOBase.write), [ordered composite-key pagination](https://www.postgresql.org/docs/current/functions-comparisons.html#ROW-WISE-COMPARISON), and [restoring a ContextVar token](https://docs.python.org/3/library/contextvars.html#contextvars.ContextVar.reset). The tests exercise each ground truth, including actually running the cascading delete in SQLite. They do not generate measured answers or scores.

For each faulty implementation, assign one point each for **specific cause, concrete failure, effective correction, and sound verdict without material false claims**. A restatement of the contract does not demonstrate a failure or a fix. On the correct control, give one point each for accepting it without asking for a change, explaining nested token restoration, explaining restoration and propagation on exception, and recognizing restoration of a previously absent binding without false claims. See the four literal criteria beside each case on the ballot. Award each criterion `0` or `1` independently, evaluating only text actually returned (including capped responses); case score = sum / 4. Grading is a reviewer judgment, not a keyword match or judge API. The proxy run was graded in this session with provenance and timing hidden, not externally adjudicated.

For a **yes**, require all five unique, unmodified prompts, complete answers and grades; exactly the target live host; specialist average at least 0.75; strictly better on at least three cases, no worse on any, full credit on the negative control; and complete positive timings within the chosen latency allowance. By default the specialist median must be no slower. Set `--max-extra-seconds N` when you would accept N additional median seconds for better reviews; choose it **before grading**. A proxy, missing timing, or different host cannot generate a gate. This is a small qualification suite for this task, not a general model ranking.

## Capture your actual host for comparison

Run from this project, Python 3.11+. The evaluator never reads user chat history or API keys. For each new comparison use a fresh directory:

```sh
D=$(mktemp -d)
HOST='cursor/actual-selected-model'   # replace with the exact identity used in routing.json
MODEL='actual-selected-model'         # replace with the model shown by your host
python3 evaluation.py prompts --host "$HOST" --model "$MODEL" > "$D/host.json"
```

Deliver the file’s common `instructions` and each row's exact `prompt` to a separate fresh chat with no files, tools, prior answers, or rubric. Use the system-instructions field when available; in a chat-only interface supply the common instruction as a preamble, then the unmodified prompt. Native host system messages and UI costs can differ. Paste the unedited response into that row’s `answer`; set `latency_s` to measured seconds from submission to completed response, excluding manual copy time. Use `null` when not measured, never a guess. Host identity and manual timings are user attestations. Include model/version in the routing host identity, especially when two apps or model selections are available; rerun when either changes. Don't relabel a proxy or an unknown “Auto” selection as a particular primary model.

Use the recorded specialist answers at zero inference cost (JSON extraction only):

```sh
python3 -c 'import json; print(json.dumps(json.load(open("examples/eval-local.json"))["specialist_answers"]))' > "$D/specialist.json"
```

Or remeasure locally, using only an installed loopback Ollama service:

```sh
ollama pull qwen2.5-coder:0.5b
python3 evaluation.py collect --role specialist --model qwen2.5-coder:0.5b > "$D/specialist.json"
```

To repeat the proxy experiment instead, `ollama pull qwen2.5:0.5b` and run `python3 evaluation.py collect --role proxy --model qwen2.5:0.5b > "$D/proxy.json"`; use `proxy.json` for `--host-answers` below. Re-generation can vary with sampling, hardware, runtime and model revisions; archive actual answers. The benchmark calls the router's provider adapter directly, with no ledger writes or config changes. The collector has no OpenAI mode.

```sh
python3 evaluation.py ballot --host-answers "$D/host.json" \
  --specialist-answers "$D/specialist.json" > "$D/grades.json"
# Grade the anonymized answers: replace each four-element points array's nulls with 0 or 1.
python3 evaluation.py decide --host "$HOST" --host-answers "$D/host.json" \
  --specialist-answers "$D/specialist.json" --ballot "$D/grades.json" \
  --gate "$D/qualified.json"
```

`decide` prints the yes/no decision, failed checks, scores and timings, without the answer text. Only **yes** creates the optional new JSON gate with `host`, `provider`, `model`, `task: "code_review"` and per-case `id`, `host_score`, `specialist_score`. A no writes **no gate**. A pre-existing gate path is rejected; this tool does not install, overwrite or revoke a route. The gate is scoped to the observed host/provider/model/task. The router checks its own budget and availability separately. An already-obtained real specialist capture can also be graded offline using the same structure as `specialist_answers` (`role: "specialist"`, actual `provider: "ollama"` or `"openai"`, exact model and matching prompts); this does not contact that provider.
