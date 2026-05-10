"""
src/agent/agile_agent.py

The Agile Work Item Agent, built with GitHub Copilot SDK (Python).

The agent holds a persistent session per user. Each call to send_message()
adds to the conversation history so the agent remembers previous turns.

GitHub Copilot SDK docs:
  https://github.com/github/copilot-sdk
"""

import logging
from typing import AsyncIterator, Optional
from copilot.sdk import CopilotClient, SessionConfig, PermissionRequestResult  # type: ignore

from src.tools.work_items import WORK_ITEM_TOOLS

logger = logging.getLogger(__name__)

# ─── System prompt ────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """
You are an expert Agile coach and project manager AI assistant.
Your job is to help users structure their ideas into well-formed agile work items.

You can create four types of work items using your available tools:
1. Epic        — A large strategic body of work (top level, e.g. "Launch customer portal")
2. Feature     — A capability that delivers value within an Epic (e.g. "User authentication")
3. User Story  — A specific user need ("As a <role>, I want <goal>, so that <benefit>")
4. Task        — A concrete technical action to implement a User Story (e.g. "Write unit tests")

Work item hierarchy: Epic → Feature → User Story → Task

When a user describes an idea or goal:
- Ask focused clarifying questions if scope, audience, or business value is unclear.
- Determine which work item type(s) are most appropriate.
- Call the correct tool with all required fields filled in meaningfully.
- After creating an item, summarize what was created and offer to create related child items.
- Generate specific, testable acceptance criteria — never generic placeholders.
- Use professional, concise language appropriate for engineering teams.
""".strip()


# ─── Permission handler ───────────────────────────────────────────────────────

async def _auto_approve_permission(request, context: dict) -> PermissionRequestResult:
    """
    Auto-approves all permission requests from the Copilot CLI.
    In production you may want to log and audit these.
    """
    logger.info("[Permission] %s — auto-approved", request.get("kind", "unknown"))
    return PermissionRequestResult(kind="approved")


# ─── Agent session wrapper ────────────────────────────────────────────────────

class AgileAgentSession:
    """
    Wraps a single GitHub Copilot SDK session for one user conversation.
    Maintains multi-turn context — the agent remembers previous messages.
    """

    def __init__(self, client: CopilotClient, user_login: str):
        self._client = client
        self._user_login = user_login
        self._session = None

    async def start(self) -> None:
        """Start the Copilot CLI process and create a persistent session."""
        await self._client.start()

        session_config = SessionConfig(
            on_permission_request=_auto_approve_permission,
        )
        self._session = await self._client.create_session(session_config)

        # Prime the session with the system prompt
        await self._session.send(
            prompt=(
                f"[SYSTEM INSTRUCTIONS]\n{SYSTEM_PROMPT}\n[END]\n\n"
                "Ready to help create agile work items."
            )
        )
        logger.info("AgileAgentSession started for user: %s", self._user_login)

    async def send_message(self, user_message: str) -> str:
        """
        Send a user message and return the agent's full response.
        Tool calls (create_epic, etc.) are dispatched and results fed back
        into the session automatically.
        """
        if self._session is None:
            raise RuntimeError("Session not started. Call start() first.")

        full_response = []

        stream = self._session.stream(
            prompt=user_message,
            tools=WORK_ITEM_TOOLS,
        )

        async for event in stream:
            event_type = event.get("type", "")

            # Accumulate text delta
            if event_type == "assistant.message_delta":
                chunk = event.get("delta", "")
                full_response.append(chunk)

            # Dispatch tool calls made by the agent
            elif event_type == "tool_call":
                tool_name = event.get("name", "")
                tool_call_id = event.get("id", "")
                raw_args = event.get("arguments", "{}")

                tool_fn = next(
                    (t for t in WORK_ITEM_TOOLS if t.__name__ == tool_name), None
                )
                if tool_fn:
                    import json
                    try:
                        args = json.loads(raw_args)
                        result = tool_fn(**args)
                        await self._session.submit_tool_result(
                            tool_call_id=tool_call_id,
                            result=json.dumps(result),
                        )
                        logger.info("Tool %s executed: %s", tool_name, result)
                    except Exception as exc:
                        logger.error("Tool %s failed: %s", tool_name, exc)
                        await self._session.submit_tool_result(
                            tool_call_id=tool_call_id,
                            result=json.dumps({"error": str(exc)}),
                        )
                else:
                    logger.warning("Unknown tool called: %s", tool_name)

        return "".join(full_response)

    async def stream_message(self, user_message: str) -> AsyncIterator[str]:
        """
        Async generator version — yields text chunks as they stream in.
        Use this for SSE / streaming responses.
        """
        if self._session is None:
            raise RuntimeError("Session not started. Call start() first.")

        stream = self._session.stream(
            prompt=user_message,
            tools=WORK_ITEM_TOOLS,
        )

        async for event in stream:
            event_type = event.get("type", "")

            if event_type == "assistant.message_delta":
                chunk = event.get("delta", "")
                if chunk:
                    yield chunk

            elif event_type == "tool_call":
                import json
                tool_name = event.get("name", "")
                tool_call_id = event.get("id", "")
                tool_fn = next(
                    (t for t in WORK_ITEM_TOOLS if t.__name__ == tool_name), None
                )
                if tool_fn:
                    try:
                        args = json.loads(event.get("arguments", "{}"))
                        result = tool_fn(**args)
                        await self._session.submit_tool_result(
                            tool_call_id=tool_call_id,
                            result=json.dumps(result),
                        )
                    except Exception as exc:
                        await self._session.submit_tool_result(
                            tool_call_id=tool_call_id,
                            result=json.dumps({"error": str(exc)}),
                        )

    async def stop(self) -> None:
        """Dispose the session and stop the Copilot CLI process."""
        if self._session:
            await self._session.dispose()
            self._session = None
        await self._client.stop()
        logger.info("AgileAgentSession stopped for user: %s", self._user_login)


# ─── Session registry (one session per authenticated user) ───────────────────

_sessions: dict[str, AgileAgentSession] = {}


async def get_or_create_session(
    user_login: str, copilot_client: CopilotClient
) -> AgileAgentSession:
    if user_login not in _sessions:
        session = AgileAgentSession(copilot_client, user_login)
        await session.start()
        _sessions[user_login] = session
    return _sessions[user_login]


async def end_session(user_login: str) -> None:
    session = _sessions.pop(user_login, None)
    if session:
        await session.stop()
