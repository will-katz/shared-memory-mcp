"""Create workspace client credentials and print D1 INSERT statements (hashes only)."""
import argparse
import hashlib
import os
import re
import secrets
import sys

WORKSPACE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
AGENT = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_bytes(32).hex()


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, help="Shared workspace id, e.g. handoffs")
    parser.add_argument("--agent", required=True, help="Handoff agent name, e.g. cursor or codex")
    parser.add_argument("--write", action="store_true",
                        help="Issue a write-scoped memory token (default is read-only)")
    parser.add_argument("--with-handoff", action="store_true",
                        help="Also issue a handoff_clients token for this agent")
    args = parser.parse_args(argv)
    if not WORKSPACE.fullmatch(args.workspace):
        raise SystemExit("Invalid workspace id.")
    if not AGENT.fullmatch(args.agent):
        raise SystemExit("Invalid agent name.")

    memory = new_token()
    can_write = 1 if args.write else 0
    print("# Plaintext tokens — store outside git and chat. D1 keeps only SHA-256 digests.")
    print(f"SHARED_MEMORY_URL=https://REPLACE_WITH_WORKER_ORIGIN")
    print(f"SHARED_MEMORY_TOKEN={memory}")
    print(f"SHARED_AGENT_NAME={args.agent}")
    print()
    print("-- Apply with: npx wrangler d1 execute instinct-bridge --remote --file=-")
    print(
        "INSERT OR REPLACE INTO memory_clients(token_hash,workspace,can_write) "
        f"VALUES ('{digest(memory)}','{args.workspace}',{can_write});"
    )
    if args.with_handoff:
        handoff = new_token()
        print(f"SHARED_HANDOFF_TOKEN={handoff}", file=sys.stderr)
        print(
            "INSERT OR REPLACE INTO handoff_clients(token_hash,workspace,agent) "
            f"VALUES ('{digest(handoff)}','{args.workspace}','{args.agent}');"
        )
        # Put the handoff token on stdout after the SQL so env files can be assembled carefully.
        print()
        print(f"# handoff token for {args.agent}")
        print(f"SHARED_HANDOFF_TOKEN={handoff}")


if __name__ == "__main__":
    main()
