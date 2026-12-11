#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/lambda/memory"
mkdir -p dist
npx --yes esbuild@0.21.5 index.mjs \
  --bundle --platform=node --target=node22 --format=cjs \
  --outfile=dist/index.js
# Force a live CJS export (esbuild may emit a dead `0 && (module.exports=…)` stub).
printf '\nmodule.exports = { handler };\n' >> dist/index.js
# dist must be CommonJS for Lambda (parent package may be ESM).
printf '%s\n' '{"type":"commonjs"}' > dist/package.json
node -e "const m=require('./dist/index.js'); if (typeof m.handler!=='function') throw new Error('handler missing')"
echo "bundled $(wc -c < dist/index.js) bytes -> lambda/memory/dist/index.js"
