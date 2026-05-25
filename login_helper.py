#!/usr/bin/env python3
"""Login helper – extracts ChatGPT web session token for Codex Gateway.

Three modes:
  1. (default) Open browser for interactive ChatGPT login, capture token.
  2. --session-token  Supply the __Secure-next-auth.session-token cookie value.
  3. --access-token   Supply a raw access token (JWT) directly.

Output: prints the values you need to put in .env (or exports them).
"""

import argparse
import base64
import json
import sys

import httpx


def fetch_access_token(session_token: str) -> dict:
    """Fetch access token using the session cookie."""
    resp = httpx.get(
        "https://chatgpt.com/api/auth/session",
        headers={
            "cookie": f"__Secure-next-auth.session-token={session_token}",
            "user-agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def parse_account_id(token: str) -> str | None:
    """Extract account_id from JWT payload."""
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (4 - len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        return payload.get("https://api.openai.com/auth", {}).get("account_id")
    except Exception:
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Codex Gateway login helper")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--session-token",
        help="ChatGPT __Secure-next-auth.session-token cookie value",
    )
    group.add_argument(
        "--access-token",
        help="ChatGPT accessToken (JWT) directly",
    )
    args = parser.parse_args()

    if args.access_token:
        access_token = args.access_token
        account_id = parse_account_id(access_token)
        print("\n=== Codex Gateway - Login Helper ===\n")
        print("Add the following to your .env file:\n")
        print(f"ACCESS_TOKEN={access_token}")
        if account_id:
            print(f"ACCOUNT_ID={account_id}")
        print()
        return

    if args.session_token:
        print("Fetching access token from session cookie ...")
        try:
            data = fetch_access_token(args.session_token)
        except httpx.HTTPStatusError as exc:
            print(
                f"Error: HTTP {exc.response.status_code} – session cookie may be expired",
                file=sys.stderr,
            )
            sys.exit(1)

        access_token = data.get("accessToken")
        if not access_token:
            print(
                "Error: No accessToken in session response – cookie is invalid",
                file=sys.stderr,
            )
            sys.exit(1)

        account_id = parse_account_id(access_token)
        user = data.get("user", {})

        print("\n=== Codex Gateway - Login Helper ===\n")
        if user.get("name"):
            print(f"Logged in as: {user['name']} ({user.get('email', 'N/A')})")
        print("\nAdd the following to your .env file:\n")
        print("# Session Token (auto-refresh, recommended)")
        print(f"SESSION_TOKEN={args.session_token}")
        print()
        print("# Or use the access token directly (expires in ~24h)")
        print(f"ACCESS_TOKEN={access_token}")
        if account_id:
            print(f"ACCOUNT_ID={account_id}")
        print()
        return


if __name__ == "__main__":
    main()
