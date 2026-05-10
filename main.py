"""
src/main.py

Foundry Hosted Agent entry point.

The ResponsesHostServer wraps the Agent Framework Agent and exposes it
on port 8088 with two standard Foundry endpoints:

  POST /responses    — OpenAI-compatible streaming responses (main interface)
  GET  /health       — health probe for Foundry container lifecycle management

The GitHub Copilot SDK is used inside the agent's tool execution layer
(src/agent/agile_agent.py). The outer hosting layer is pure Agent Framework +
Foundry protocol adapter, which is the only supported hosting path for
Python Hosted Agents on Foundry.

Architecture:
  Foundry Gateway
      │  POST /responses
      ▼
  ResponsesHostServer  (agent_framework_foundry_hosting)
      │
      ▼
  FoundryChatClient    (calls gpt-4o via Foundry model catalog)
      │  tool calls dispatched here
      ▼
  GitHub Copilot SDK   (per-user, authenticated via OAuth gho_xxx token)
      │
      ▼
  Copilot Enterprise   (user's Copilot Enterprise seat)

Local dev:
  export FOUNDRY_PROJECT_ENDPOINT=https://...
  export AZURE_AI_MODEL_DEPLOYMENT_NAME=gpt-4o
  export GITHUB_CLIENT_ID=...
  export GITHUB_CLIENT_SECRET=...
  export GITHUB_OAUTH_CALLBACK_URL=http://localhost:8088/auth/callback
  export SESSION_SECRET=<random string>
  python src/main.py
  # → http://localhost:8088

Deploy to Foundry:
  azd up
"""

import logging
import os
import json
from typing import AsyncIterator

from agent_framework import Agent
from agent_framework.foundry import FoundryChatClient
from agent_framework_foundry_hosting import ResponsesHostServer
from azure.identity import DefaultAzureCredential

from src.auth.github_oauth import (
    OAuthConfig,
    build_authorization_url,
    exchange_code_for_token,
    fetch_github_user,
    verify_org_membership,
    get_or_create_copilot_client,
    evict_copilot_client,
    GitHubUserToken,
)
from src.agent.agile_agent import get_or_create_session, end_session
from src.tools.work_items import get_all_items

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# ─── OAuth configuration ──────────────────────────────────────────────────────

oauth_config = OAuthConfig.from_env()
required_org = os.getenv("REQUIRED_GITHUB_ORG", "")

# ─── In-memory session store ──────────────────────────────────────────────────
# Maps session_id → { user_login, user_token }
# In production use Foundry's built-in $HOME persistence or Redis.

_auth_sessions: dict[str, dict] = {}

# ─── Foundry Agent Framework client ──────────────────────────────────────────
# This is the outer model client used by the Foundry Responses protocol.
# The GitHub Copilot SDK is called inside tool execution, not here.

foundry_client = FoundryChatClient(
    project_endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"],
    model=os.environ["AZURE_AI_MODEL_DEPLOYMENT_NAME"],
    credential=DefaultAzureCredential(),
)

# ─── Agent Framework Agent definition ────────────────────────────────────────

OUTER_INSTRUCTIONS = """
You are a routing agent for the Agile Work Item Assistant.

Your job:
1. If the user is not authenticated (no session_user in context), instruct them
   to visit /auth/login to authenticate with GitHub.
2. If authenticated, forward their request to the Copilot-powered agile agent
   by calling the `run_agile_agent` tool with their message.
3. Present the result clearly, listing any work items that were created.
""".strip()


async def run_agile_agent(
    user_login: str,
    access_token: str,
    message: str,
) -> str:
    """
    Calls the GitHub Copilot SDK agent for the authenticated user.
    This function is registered as a tool in the outer Agent Framework agent.
    """
    token = GitHubUserToken(access_token=access_token)
    copilot_client = get_or_create_copilot_client(user_login, token)
    session = await get_or_create_session(user_login, copilot_client)
    response = await session.send_message(message)
    return response


agent = Agent(
    client=foundry_client,
    instructions=OUTER_INSTRUCTIONS,
    tools=[run_agile_agent],
    default_options={"store": False},  # Foundry manages history automatically
)

# ─── Foundry Responses protocol adapter ──────────────────────────────────────
# Exposes the agent on port 8088 with /responses and /health endpoints.
# This is the required hosting contract for Python Hosted Agents on Foundry.

server = ResponsesHostServer(agent)


# ─── Custom HTTP routes: OAuth callbacks ─────────────────────────────────────
# ResponsesHostServer runs Starlette under the hood. We can mount extra routes.

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route


async def auth_login(request: Request) -> RedirectResponse:
    """GET /auth/login — start GitHub OAuth flow."""
    url, state = build_authorization_url(oauth_config)
    # Store state in a temporary server-side dict keyed by a cookie we set
    response = RedirectResponse(url=url, status_code=302)
    response.set_cookie("oauth_state", state, httponly=True, samesite="lax", max_age=600)
    return response


async def auth_callback(request: Request) -> JSONResponse:
    """GET /auth/callback — GitHub posts code+state here after authorization."""
    params = dict(request.query_params)
    code = params.get("code")
    state = params.get("state")
    error = params.get("error")

    if error:
        return JSONResponse({"error": error, "description": params.get("error_description")}, status_code=400)

    cookie_state = request.cookies.get("oauth_state")
    if not state or state != cookie_state:
        return JSONResponse({"error": "State mismatch — possible CSRF attack."}, status_code=400)

    try:
        token = await exchange_code_for_token(oauth_config, code, state)
        user = await fetch_github_user(token.access_token)
        logger.info("Authenticated: %s", user.login)

        if required_org:
            ok = await verify_org_membership(token.access_token, required_org)
            if not ok:
                return JSONResponse(
                    {"error": f"Must be a member of '{required_org}' to use this agent."},
                    status_code=403,
                )

        import secrets as _secrets
        session_id = _secrets.token_hex(32)
        _auth_sessions[session_id] = {
            "user_login": user.login,
            "user_name": user.name or user.login,
            "access_token": token.access_token,
        }

        response = JSONResponse({
            "message": "Authenticated successfully",
            "user": {"login": user.login, "name": user.name},
            "session_id": session_id,
        })
        response.set_cookie(
            "session_id", session_id,
            httponly=True, samesite="lax",
            max_age=8 * 3600,  # 8 hours
            secure=os.getenv("NODE_ENV") == "production",
        )
        return response

    except Exception as exc:
        logger.exception("OAuth callback error")
        return JSONResponse({"error": str(exc)}, status_code=500)


async def auth_logout(request: Request) -> JSONResponse:
    """GET /auth/logout — clear session and cached Copilot client."""
    session_id = request.cookies.get("session_id")
    if session_id and session_id in _auth_sessions:
        info = _auth_sessions.pop(session_id)
        await end_session(info["user_login"])
        evict_copilot_client(info["user_login"])
    response = JSONResponse({"message": "Logged out"})
    response.delete_cookie("session_id")
    return response


async def auth_me(request: Request) -> JSONResponse:
    """GET /auth/me — returns current authenticated user info."""
    session_id = request.cookies.get("session_id")
    if not session_id or session_id not in _auth_sessions:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    info = _auth_sessions[session_id]
    return JSONResponse({"login": info["user_login"], "name": info["user_name"]})


async def get_items(request: Request) -> JSONResponse:
    """GET /api/items — list all work items created this instance lifetime."""
    return JSONResponse({"items": get_all_items()})


# Mount the OAuth routes alongside the Foundry server
# (ResponsesHostServer exposes server.app as a Starlette app)
server.app.routes.extend([
    Route("/auth/login",    auth_login),
    Route("/auth/callback", auth_callback),
    Route("/auth/logout",   auth_logout),
    Route("/auth/me",       auth_me),
    Route("/api/items",     get_items),
])

# ─── Entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    logger.info("Starting Agile Work Item Agent on port 8088…")
    server.run()   # starts uvicorn on 0.0.0.0:8088 — required port for Foundry
