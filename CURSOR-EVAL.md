# Should this chat hand a code review to the local specialist?

No, for the model tested. A fresh reviewer using this Cursor host model (GPT-6.2 Astra) received only the five `evaluation.py prompts` cases, not the rubric or either Ollama model's answers. Its independent answers were compared with the production-path `qwen2.5-coder:0.5b` responses. This is a small local task comparison, not a general model ranking.

- R1: The host demonstrated signed midpoint overflow with a 1,500,000,001-element array and gave the safe midpoint. The specialist incorrectly accepted the implementation.
- R2: The host traced a deleted invoice through SQLite `REPLACE` and recommended an in-place upsert. The specialist incorrectly claimed the transaction preserved invoices.
- R3: The host traced a two-byte write out of four and advanced by `used`. The specialist missed the unwritten suffix.
- R4: The host gave two events at the same timestamp and fixed the pagination predicate with a strict pair comparison. The specialist recommended removing the cursor.
- R5: The host correctly explained restoration after nesting, exceptions, and an absent prior binding. The specialist contradicted its initially correct verdict and recommended changing correct code.

The host supplied a correct verdict and explanation on all five. The local specialist did not improve any answer. No route evidence was issued; no API spend or client switching was needed for the comparison. Per-case host latency wasn't instrumented, so no host speedup or human time saving is claimed. See `SPECIALIST-EVAL.md` for the separate timed, local generalist-proxy comparison. Neither evaluation is a live Instinct or Claude Desktop benchmark.

Replay the paired answers and grades without model calls: `.venv/bin/python evaluation.py replay examples/eval-cursor.json`.
