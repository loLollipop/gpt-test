"""Authentication token management for ChatGPT / Codex web session."""

import base64
import json
import logging
import os
import time
from typing import Optional

import httpx

logger = logging.getLogger("codex-gateway.auth")

# OAuth client ID used by the official Codex CLI
OAUTH_CLIENT_ID = "pdlLIX2Y72MIl2rhLhTE9VV9bN905kBh"


class AuthManager:
    """Resolves and refreshes ChatGPT / Codex access tokens.

    Supported authentication sources (in priority order):
      1. Explicit *access_token* (from ChatGPT web session).
      2. ChatGPT *session_token* cookie – used to auto-fetch access tokens.
      3. ``~/.codex/auth.json`` written by the official Codex CLI.
    """

    def __init__(
        self,
        access_token: Optional[str] = None,
        session_token: Optional[str] = None,
        auth_file: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> None:
        self._access_token = access_token
        self._session_token = session_token
        self._auth_file = auth_file or os.path.expanduser("~/.codex/auth.json")
        self._account_id = account_id
        self._expires_at: float = 0
        self._refresh_token: Optional[str] = None

        if not self._access_token and not self._session_token:
            self._load_auth_file()

        if self._access_token and not self._account_id:
            self._account_id = self._parse_account_id(self._access_token)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def get_access_token(self) -> str:
        """Return a valid access token, refreshing when necessary."""
        if self._session_token and (not self._access_token or self._is_expired()):
            await self._refresh_from_session()

        if self._refresh_token and self._is_expired():
            await self._refresh_oauth_token()

        if not self._access_token:
            raise RuntimeError(
                "No valid access token. Set ACCESS_TOKEN, SESSION_TOKEN, or provide auth.json."
            )
        return self._access_token

    def get_account_id(self) -> Optional[str]:
        return self._account_id

    # ------------------------------------------------------------------
    # Token refresh
    # ------------------------------------------------------------------

    async def _refresh_from_session(self) -> None:
        """Fetch a fresh access token using the ChatGPT session cookie."""
        logger.info("Refreshing access token via session cookie ...")
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(
                "https://chatgpt.com/api/auth/session",
                headers={
                    "cookie": f"__Secure-next-auth.session-token={self._session_token}",
                    "user-agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"
                    ),
                },
            )
            resp.raise_for_status()
            data = resp.json()

        self._access_token = data.get("accessToken")
        if not self._access_token:
            raise RuntimeError(
                "Session cookie invalid or expired – re-login to chatgpt.com"
            )
        self._expires_at = time.time() + 3600
        if not self._account_id:
            self._account_id = self._parse_account_id(self._access_token)
        logger.info("Access token refreshed successfully")

    async def _refresh_oauth_token(self) -> None:
        """Refresh using the OAuth refresh token (from auth.json)."""
        logger.info("Refreshing access token via OAuth refresh_token ...")
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                "https://auth0.openai.com/oauth/token",
                json={
                    "grant_type": "refresh_token",
                    "client_id": OAUTH_CLIENT_ID,
                    "refresh_token": self._refresh_token,
                },
            )
            resp.raise_for_status()
            data = resp.json()

        self._access_token = data["access_token"]
        if "refresh_token" in data:
            self._refresh_token = data["refresh_token"]
        self._expires_at = time.time() + data.get("expires_in", 86400)

        if not self._account_id:
            self._account_id = self._parse_account_id(self._access_token)

        self._save_auth_file()
        logger.info("OAuth token refreshed successfully")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _is_expired(self) -> bool:
        if self._expires_at == 0:
            return False
        return time.time() >= self._expires_at - 120  # 2-minute buffer

    def _load_auth_file(self) -> None:
        try:
            with open(self._auth_file) as f:
                data = json.load(f)
            self._access_token = data.get("access_token")
            self._refresh_token = data.get("refresh_token")
            self._account_id = data.get("account_id") or self._account_id
            self._expires_at = data.get("expires_at", 0)
            logger.info("Loaded credentials from %s", self._auth_file)
        except (FileNotFoundError, json.JSONDecodeError):
            pass

    def _save_auth_file(self) -> None:
        try:
            os.makedirs(os.path.dirname(self._auth_file), exist_ok=True)
            with open(self._auth_file, "w") as f:
                json.dump(
                    {
                        "access_token": self._access_token,
                        "refresh_token": self._refresh_token,
                        "account_id": self._account_id,
                        "expires_at": self._expires_at,
                    },
                    f,
                    indent=2,
                )
        except OSError:
            logger.warning("Could not save auth file to %s", self._auth_file)

    @staticmethod
    def _parse_account_id(token: str) -> Optional[str]:
        """Extract account_id from the JWT payload without verification."""
        try:
            payload_b64 = token.split(".")[1]
            padding = 4 - len(payload_b64) % 4
            payload_b64 += "=" * padding
            payload = json.loads(base64.urlsafe_b64decode(payload_b64))
            auth_info = payload.get("https://api.openai.com/auth", {})
            return auth_info.get("account_id")
        except Exception:
            return None
