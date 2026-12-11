# Phone trigger on the Cloudflare Free plan

Create a D1 database and a Worker on Cloudflare's Free plan. Set the database binding name to `DB`, apply `schema.sql` once, and deploy `index.mjs`. Add `OPENAI_API_KEY` and a long random `BRIDGE_TOKEN` as Worker secrets. Keep both out of Git; only the bridge token goes into the personal shortcut.

On iPhone, create a personal **Message** automation with sender set to your verified one-to-one Instinct contact, message contains `IB1`, and **Run Immediately** selected. Pass the received message's text to **Get Contents of URL**. POST it as the raw body to the Worker's `/message` endpoint with the `Authorization: Bearer [bridge token]` header. If the response contains a nonempty `text` field, send that text back to the same fixed Instinct contact via **Send Message**. Do not share the configured shortcut. Check that the installed automation supplies the message body before enabling any live GPT tests.

Use a fresh request ID for each new request:

    IB1 ASK new demo-01 low
    A fictional event costs $900 and has 100 paying guests. Find break-even.

For follow-up questions, replace `new` with the returned task number. Instinct can send `IB1 NOTE <task-number> <request-id>` followed by a newline and an update. Other authenticated clients can read `GET /tasks/<task-number>`. This hosted journal is independent of the old Mac SQLite journal. The Mac MCP adapter has yet to be connected to it. Successful Mac-off operation requires a live iPhone test after setup.
