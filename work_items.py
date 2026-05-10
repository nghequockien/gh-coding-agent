"""
src/tools/work_items.py

Custom tool functions for the Agile Work Item Agent.
Each function maps to one work item type: Epic, Feature, User Story, Task.

The agent (GitHub Copilot) decides which tool to call based on the user's
intent, then passes structured arguments. The handler stores the item and
returns a confirmation dict.

Wire these to your real backlog system (Azure DevOps, GitHub Issues, Jira)
by replacing the stub logic inside each handler.
"""

import logging
from dataclasses import dataclass, field, asdict
from typing import Annotated, Optional
from pydantic import Field  # agent-framework uses pydantic for tool schemas

logger = logging.getLogger(__name__)

# ─── In-memory item store (replace with DB / backlog API in production) ───────

_created_items: list[dict] = []
_id_counter = 0


def _next_id(prefix: str) -> str:
    global _id_counter
    _id_counter += 1
    return f"{prefix}-{_id_counter}"


def get_all_items() -> list[dict]:
    return list(_created_items)


# ─── Tool: Create Epic ────────────────────────────────────────────────────────

def create_epic(
    title: Annotated[str, Field(description="Short, action-oriented title for the epic")],
    description: Annotated[str, Field(description="Detailed description of scope and purpose")],
    business_value: Annotated[str, Field(description="The business outcome this epic delivers")],
    acceptance_criteria: Annotated[
        list[str],
        Field(description="High-level acceptance criteria (3-5 items)")
    ],
) -> dict:
    """
    Creates an Epic — a large strategic body of work decomposable into Features.
    Use when the user describes a high-level business goal or initiative.
    """
    item_id = _next_id("EPIC")
    item = {
        "id": item_id,
        "type": "Epic",
        "title": title,
        "description": description,
        "business_value": business_value,
        "acceptance_criteria": acceptance_criteria,
    }
    _created_items.append(item)
    logger.info("Created %s: %s", item_id, title)

    # ── Replace this block with your Azure DevOps / GitHub Issues API call ──
    # Example (Azure DevOps):
    #   wi_client.create_work_item(
    #       document=[JsonPatchOperation(op="add", path="/fields/System.Title", value=title)],
    #       project="MyProject", type="Epic"
    #   )

    return {"success": True, "id": item_id, "message": f"Epic '{title}' created successfully."}


# ─── Tool: Create Feature ─────────────────────────────────────────────────────

def create_feature(
    title: Annotated[str, Field(description="Short feature name")],
    description: Annotated[str, Field(description="What this feature does and why")],
    epic_title: Annotated[str, Field(description="Title of the parent Epic")],
    acceptance_criteria: Annotated[
        list[str],
        Field(description="Feature-level acceptance criteria")
    ],
) -> dict:
    """
    Creates a Feature — a service or capability that delivers value within an Epic.
    Use when the user wants to add a capability under an existing epic.
    """
    item_id = _next_id("FEAT")
    item = {
        "id": item_id,
        "type": "Feature",
        "title": title,
        "description": description,
        "epic_title": epic_title,
        "acceptance_criteria": acceptance_criteria,
    }
    _created_items.append(item)
    logger.info("Created %s: %s (Epic: %s)", item_id, title, epic_title)
    return {"success": True, "id": item_id, "message": f"Feature '{title}' created under Epic '{epic_title}'."}


# ─── Tool: Create User Story ──────────────────────────────────────────────────

def create_user_story(
    title: Annotated[str, Field(description="Short story title")],
    as_a: Annotated[str, Field(description="User role, e.g. 'developer', 'admin', 'customer'")],
    i_want: Annotated[str, Field(description="The goal or desired action")],
    so_that: Annotated[str, Field(description="The benefit or outcome")],
    feature_title: Annotated[str, Field(description="Title of the parent Feature")],
    acceptance_criteria: Annotated[
        list[str],
        Field(description="Specific, testable acceptance criteria (Given/When/Then format preferred)")
    ],
    story_points: Annotated[
        Optional[int],
        Field(description="Story point estimate using Fibonacci: 1, 2, 3, 5, 8, 13", default=None)
    ] = None,
) -> dict:
    """
    Creates a User Story in format: 'As a <role>, I want <goal>, so that <benefit>'.
    Use when the user describes a specific user need or behaviour.
    """
    item_id = _next_id("US")
    item = {
        "id": item_id,
        "type": "UserStory",
        "title": title,
        "as_a": as_a,
        "i_want": i_want,
        "so_that": so_that,
        "feature_title": feature_title,
        "acceptance_criteria": acceptance_criteria,
        "story_points": story_points,
    }
    _created_items.append(item)
    logger.info("Created %s: %s (%d pts)", item_id, title, story_points or 0)
    return {
        "success": True,
        "id": item_id,
        "message": f"User Story '{title}' created under Feature '{feature_title}'.",
    }


# ─── Tool: Create Task ────────────────────────────────────────────────────────

def create_task(
    title: Annotated[str, Field(description="Short task title")],
    description: Annotated[str, Field(description="What needs to be done and how")],
    story_title: Annotated[str, Field(description="Title of the parent User Story")],
    estimated_hours: Annotated[
        Optional[float],
        Field(description="Hour estimate for the task", default=None)
    ] = None,
    assignee: Annotated[
        Optional[str],
        Field(description="GitHub username to assign the task to", default=None)
    ] = None,
) -> dict:
    """
    Creates a Task — a concrete technical action needed to implement a User Story.
    Use for implementation steps, code reviews, deployments, documentation, etc.
    """
    item_id = _next_id("TASK")
    item = {
        "id": item_id,
        "type": "Task",
        "title": title,
        "description": description,
        "story_title": story_title,
        "estimated_hours": estimated_hours,
        "assignee": assignee,
    }
    _created_items.append(item)
    logger.info("Created %s: %s (Story: %s)", item_id, title, story_title)
    return {"success": True, "id": item_id, "message": f"Task '{title}' created under Story '{story_title}'."}


# ─── Tool list (passed to agent session) ─────────────────────────────────────

WORK_ITEM_TOOLS = [create_epic, create_feature, create_user_story, create_task]
