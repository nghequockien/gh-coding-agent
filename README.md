# Agile Work Item Agent — Microsoft Foundry Hosted Agent

A personal AI Agent that creates **Epics, Features, User Stories, and Tasks**
via natural language. Built with the **GitHub Copilot SDK** (Python) and
deployed as a **Microsoft Foundry Hosted Agent** using the official
`agent-framework-foundry-hosting` protocol adapter.

---

## ⚠️ Important: Node.js vs Python

Microsoft Foundry Hosted Agents currently support **Python and C# only** for
the hosting protocol libraries (`azure-ai-agentserver-*`). This project uses
**Python** for the Foundry hosting layer. The GitHub Copilot SDK (Python) is
called inside the agent's tool execution logic.

---

## Project Structure

```
AgileWorkItemAgent/
│
├── agent.yaml              ← Foundry agent manifest (used by azd ai agent init)
├── azure.yaml              ← azd service map (ties code → Foundry hosting)
├── .env.example            ← All required environment variables
├── .gitignore
│
├── infra/
│   └── main.bicep          ← IaC: ACR + Foundry + Key Vault + RBAC roles
│
└── src/                    ← Agent code (Dockerfile lives here)
    ├── Dockerfile           ← Container image (port 8088 — required by Foundry)
    ├── requirements.txt     ← Python dependencies
    ├── main.py              ← Entry point: ResponsesHostServer + OAuth routes
    │
    ├── auth/
    │   └── github_oauth.py  ← OAuth flow, token exchange, CopilotClient factory
    │
    ├── agent/
    │   └── agile_agent.py   ← GitHub Copilot SDK session + system prompt
    │
    └── tools/
        └── work_items.py    ← create_epic / create_feature / create_user_story / create_task
```

---

## Architecture

```
User / API client
       │
       │  POST /responses  (OpenAI-compatible)
       ▼
Foundry Gateway
       │
       ▼
ResponsesHostServer          ← agent-framework-foundry-hosting (port 8088)
       │
       ▼
Agent Framework Agent        ← outer routing agent (FoundryChatClient → gpt-4o)
       │  tool: run_agile_agent(user_login, access_token, message)
       ▼
GitHub Copilot SDK (Python)  ← per-user, gitHubToken = gho_xxx OAuth token
       │
       ▼
Copilot Enterprise API       ← user's Copilot Enterprise seat quota
       │  tool calls
       ▼
Work Item Tools              ← create_epic / create_feature / create_user_story / create_task
```

OAuth routes (`/auth/login`, `/auth/callback`, `/auth/logout`) are mounted
directly on the `ResponsesHostServer`'s Starlette app alongside the main
`/responses` endpoint.

---

## Prerequisites

| Tool | Version | Install |
|---|---|---|
| Python | ≥ 3.11 | [python.org](https://python.org) |
| Azure Developer CLI (`azd`) | latest | `winget install Microsoft.Azd` |
| azd AI agent extension | ≥ 0.1.27-preview | `azd ext install azure.ai.agents` |
| Azure CLI (`az`) | latest | [aka.ms/azd](https://aka.ms/azd) |
| Docker Desktop | latest | (optional — azd builds remotely) |

---

## Local Development

### 1. Clone and set up virtual environment

```bash
git clone https://github.com/your-org/agile-workitem-agent
cd agile-workitem-agent

python -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -r src/requirements.txt
```

### 2. Create the GitHub OAuth App

Go to **GitHub → Settings → Developer Settings → OAuth Apps → New OAuth App**  
(For org-wide use: **Org → Settings → Developer Settings → OAuth Apps**)

| Field | Value (local dev) |
|---|---|
| Application name | Agile Work Item Agent |
| Homepage URL | `http://localhost:8088` |
| Authorization callback URL | `http://localhost:8088/auth/callback` |

Copy the **Client ID** and generate a **Client Secret**.

### 3. Configure environment

```bash
cp .env.example .env
# Fill in:
#   GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET
#   FOUNDRY_PROJECT_ENDPOINT, AZURE_AI_MODEL_DEPLOYMENT_NAME
#   SESSION_SECRET
```

### 4. Run locally

```bash
cd src
python main.py
# → http://localhost:8088
```

### 5. Test locally

```bash
# Start OAuth flow (opens GitHub in browser)
open http://localhost:8088/auth/login

# After login, use the session_id cookie returned by /auth/callback
# Then call the agent:
curl -X POST http://localhost:8088/responses \
  -H "Content-Type: application/json" \
  --cookie "session_id=<your-session-id>" \
  -d '{"input": "Create an epic for a new customer self-service portal", "stream": false}'

# Using azd for local testing:
azd ai agent invoke --local "Create an epic for the customer portal project"
```

---

## Deploy to Microsoft Foundry

> Hosted Agents are currently available in **North Central US** only.

### 1. Install and configure azd

```bash
# Install azd AI agent extension (requires version ≥ 0.1.27-preview)
azd ext install azure.ai.agents

az login
azd auth login
```

### 2. Initialize the project

```bash
# Point azd at this project's manifest
azd ai agent init -m agent.yaml
```

When prompted, enter:
- **Environment name** (e.g. `agile-agent-prod`)
- **Azure subscription and region** (`northcentralus`)

### 3. Provision infrastructure + deploy

```bash
azd up
```

This single command:
1. Runs `infra/main.bicep` — creates ACR, Foundry, Foundry Project, Key Vault, RBAC
2. Builds the container image (remotely — no Docker Desktop required)
3. Pushes the image to ACR
4. Registers the agent version with Foundry Agent Service
5. Starts the hosted agent on managed compute

### 4. Update the GitHub OAuth App callback URL

After deployment, azd outputs your agent's endpoint URL, e.g.:
```
https://agile-workitem-agent.northcentralus.inference.ai.azure.com
```

Go back to your GitHub OAuth App settings and update:
```
Authorization callback URL: https://<your-endpoint>/auth/callback
```

Also update `agent.yaml`:
```yaml
environment:
  GITHUB_OAUTH_CALLBACK_URL: "https://<your-endpoint>/auth/callback"
```

Then redeploy:
```bash
azd deploy
```

### 5. Invoke the deployed agent

```bash
# Responses protocol (OpenAI-compatible)
azd ai agent invoke "Create an epic for the mobile app relaunch"

# Monitor logs
azd ai agent monitor
azd ai agent monitor --tail 50
azd ai agent monitor --session <session-id> --follow
```

---

## Authentication Details

### Why `use_logged_in_user=False` is critical

```python
# ✅ Correct — server/Foundry deployment
CopilotClient(CopilotClientOptions(
    git_hub_token=token.access_token,
    use_logged_in_user=False,   # NEVER fall back to CLI keychain in server mode
))

# ❌ Wrong — omitting this in a multi-user server means the SDK
#    may fall back to the wrong user's stored credentials
CopilotClient(CopilotClientOptions(
    git_hub_token=token.access_token,
))
```

### Authentication priority order (GitHub Copilot SDK)

When multiple auth sources are available, the SDK uses this order:
1. Explicit `git_hub_token` passed to the constructor ← **this project uses this**
2. `GITHUB_COPILOT_API_TOKEN` env var + `COPILOT_API_URL`
3. `COPILOT_GITHUB_TOKEN` → `GH_TOKEN` → `GITHUB_TOKEN` env vars
4. Stored OAuth credentials from `copilot login`

Setting `use_logged_in_user=False` skips step 4 entirely.

### Alternative: Fine-Grained PAT (single-user / CI)

If you don't need per-user delegation:

```bash
# Create a fine-grained PAT at: https://github.com/settings/tokens
# Required permission: "Copilot Requests" (under Permissions)
# ⚠️ Classic tokens (ghp_xxx) are NOT supported — must be fine-grained
GITHUB_COPILOT_TOKEN=github_pat_xxx
```

```python
client = CopilotClient(CopilotClientOptions(
    git_hub_token=os.environ["GITHUB_COPILOT_TOKEN"],
    use_logged_in_user=False,
))
```

---

## Extending the Agent

### Connect to Azure DevOps / GitHub Issues / Jira

Replace the stub logic in `src/tools/work_items.py`:

```python
# Azure DevOps example
from azure.devops.connection import Connection
from msrest.authentication import BasicAuthentication

def create_epic(title, description, business_value, acceptance_criteria):
    credentials = BasicAuthentication("", os.environ["ADO_PAT"])
    connection = Connection(base_url=os.environ["ADO_ORG_URL"], creds=credentials)
    wit_client = connection.clients.get_work_item_tracking_client()
    document = [
        JsonPatchOperation(op="add", path="/fields/System.Title", value=title),
        JsonPatchOperation(op="add", path="/fields/System.Description", value=description),
    ]
    wi = wit_client.create_work_item(document, project="MyProject", type="Epic")
    return {"success": True, "id": f"EPIC-{wi.id}"}
```

### Add MCP servers (Foundry Toolbox)

```python
session_config = SessionConfig(
    on_permission_request=_auto_approve_permission,
    mcp_servers={
        "github": {
            "type": "http",
            "url": "https://api.githubcopilot.com/mcp/",
            "tools": ["*"],
        }
    }
)
```

---

## Costs

- **Copilot Enterprise API**: requests consume each authenticated user's seat quota
- **Foundry Hosted Agent**: compute is deprovisioned after 15 min of inactivity (scale to zero)
- **Azure Container Registry**: Basic tier (~$0.17/day)
- **Key Vault**: ~$0.03/10k operations

Clean up when done:
```bash
azd down
```
