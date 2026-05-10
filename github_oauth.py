"""
src/auth/github_oauth.py

GitHub OAuth App authentication for the Copilot SDK (Python).

Flow:
  1. build_authorization_url()  →  redirect user to GitHub
  2. exchange_code_for_token()  →  server-side code → gho_xxx token
  3. fetch_github_user()        →  get user profile
  4. verify_org_membership()    →  enterprise gate (optional)
  5. create_copilot_client()    →  CopilotClient(git_hub_token=token, use_logged_in_user=False)

Authentication docs:
  https://docs.github.com/en/copilot/how-tos/copilot-sdk/authenticate-copilot-sdk
"""

import hashlib
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Optional

import httpx
from copilot.sdk import CopilotClient, CopilotClientOptions  # type: ignore

logger = logging.getLogger(__name__)

# ─── Configuration dataclass ──────────────────────────────────────────────────

@dataclass
class OAuthConfig:
    client_id: str
    client_secret: str
    callback_url: str
    scopes: str = "read:user read:org"

    @classmethod
    def from_env(cls) -> "OAuthConfig":
        """Load config from environment variables (injected by Foundry at runtime)."""
        return cls(
            client_id=os.environ["GITHUB_CLIENT_ID"],
            client_secret=os.environ["GITHUB_CLIENT_SECRET"],
            callback_url=os.environ["GITHUB_OAUTH_CALLBACK_URL"],
            scopes=os.getenv("GITHUB_OAUTH_SCOPES", "read:user read:org"),
        )


@dataclass
class GitHubUserToken:
    access_token: str   # gho_xxx or ghu_xxx
    token_type: str = "bearer"
    scope: str = ""


@dataclass
class GitHubUser:
    id: int
    login: str
    name: Optional[str]
    email: Optional[str]
    avatar_url: str


# ─── CSRF state store (in-memory; swap for Redis in production) ───────────────

@dataclass
class _StateEntry:
    created_at: float = field(default_factory=time.time)

_pending_states: dict[str, _StateEntry] = {}
_STATE_TTL_SECONDS = 600  # 10 minutes


def _purge_expired_states() -> None:
    now = time.time()
    expired = [k for k, v in _pending_states.items() if now - v.created_at > _STATE_TTL_SECONDS]
    for k in expired:
        del _pending_states[k]


# ─── Step 1: Build authorization URL ─────────────────────────────────────────

def build_authorization_url(config: OAuthConfig) -> tuple[str, str]:
    """
    Generate a cryptographically random CSRF state value and return:
      (authorization_url, state)

    Redirect the user to authorization_url.
    Store state in the user's session so you can verify it in the callback.
    """
    _purge_expired_states()
    state = secrets.token_hex(16)
    _pending_states[state] = _StateEntry()

    params = {
        "client_id": config.client_id,
        "redirect_uri": config.callback_url,
        "scope": config.scopes,
        "state": state,
    }
    query = "&".join(f"{k}={v}" for k, v in params.items())
    url = f"https://github.com/login/oauth/authorize?{query}"
    logger.info("OAuth: built authorization URL, state=%s", state[:8] + "…")
    return url, state


# ─── Step 2: Exchange authorization code → access token ──────────────────────

async def exchange_code_for_token(
    config: OAuthConfig,
    code: str,
    state: str,
) -> GitHubUserToken:
    """
    Called inside the OAuth callback handler.
    Verifies the CSRF state, then POSTs the one-time code to GitHub.

    Returns a GitHubUserToken with access_token = "gho_xxx".
    Raises ValueError on CSRF mismatch or GitHub error.
    """
    if state not in _pending_states:
        raise ValueError("Invalid or expired OAuth state parameter. Possible CSRF attack.")
    del _pending_states[state]  # one-time use

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://github.com/login/oauth/access_token",
            json={
                "client_id": config.client_id,
                "client_secret": config.client_secret,
                "code": code,
                "redirect_uri": config.callback_url,
            },
            headers={"Accept": "application/json"},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()

    if "error" in data or "access_token" not in data:
        err = data.get("error_description") or data.get("error") or "unknown error"
        raise ValueError(f"GitHub OAuth token exchange failed: {err}")

    logger.info("OAuth: token exchange successful, scope=%s", data.get("scope", ""))
    return GitHubUserToken(
        access_token=data["access_token"],
        token_type=data.get("token_type", "bearer"),
        scope=data.get("scope", ""),
    )


# ─── Step 3: Fetch GitHub user profile ───────────────────────────────────────

async def fetch_github_user(access_token: str) -> GitHubUser:
    """Fetch the authenticated user's GitHub profile using their OAuth token."""
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            "https://api.github.com/user",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()

    return GitHubUser(
        id=data["id"],
        login=data["login"],
        name=data.get("name"),
        email=data.get("email"),
        avatar_url=data["avatar_url"],
    )


# ─── Step 4: (Optional) Enterprise org membership guard ──────────────────────

async def verify_org_membership(access_token: str, org_name: str) -> bool:
    """
    Returns True if the token owner belongs to the given GitHub organization.
    Use this to restrict access to Copilot Enterprise seat holders in your org.
    """
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                "https://api.github.com/user/orgs",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/vnd.github+json",
                },
                timeout=10,
            )
            resp.raise_for_status()
            orgs = resp.json()
        return any(o["login"].lower() == org_name.lower() for o in orgs)
    except Exception:
        logger.exception("Org membership check failed")
        return False


# ─── Step 5: Create per-user CopilotClient ───────────────────────────────────

def create_copilot_client(token: GitHubUserToken) -> CopilotClient:
    """
    Creates a CopilotClient authenticated as the given user.

    Key options:
      git_hub_token      — The user's gho_xxx OAuth token. All Copilot API
                           calls are charged to their Copilot Enterprise seat.
      use_logged_in_user — False: never fall back to stored CLI keychain
                           credentials. Mandatory in server/Foundry environments
                           where there is no interactive CLI session.
    """
    return CopilotClient(
        CopilotClientOptions(
            git_hub_token=token.access_token,
            use_logged_in_user=False,  # CRITICAL for server/Foundry deployment
        )
    )


# ─── Client cache (one CopilotClient per user) ───────────────────────────────

_client_cache: dict[str, CopilotClient] = {}


def get_or_create_copilot_client(user_login: str, token: GitHubUserToken) -> CopilotClient:
    """
    Returns a cached CopilotClient for the user, creating one if needed.
    Reusing clients avoids restarting the bundled Copilot CLI process on
    every request.
    """
    if user_login not in _client_cache:
        logger.info("Creating new CopilotClient for user: %s", user_login)
        _client_cache[user_login] = create_copilot_client(token)
    return _client_cache[user_login]


def evict_copilot_client(user_login: str) -> None:
    """Remove a user's cached client (e.g. on logout or token revocation)."""
    _client_cache.pop(user_login, None)
    logger.info("Evicted CopilotClient for user: %s", user_login)
