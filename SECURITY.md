# Security

## Do not commit
- Live `SHARED_MEMORY_TOKEN` values or `/mcp/<token>` URLs
- Signup invite codes
- AWS account secrets, `.env` files, `cdk.out/` (may embed generated secrets)
- ChatGPT session cookies / browser profiles under `~/.config/same-chat-handoffs/`

## Before push
```sh
./scripts/secret-scan.sh
```

## Reporting
If you find a credential in this repository’s history, open an issue privately or email the maintainer and rotate the credential immediately.
