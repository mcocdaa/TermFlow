"""Read-only runtime session parts for conversation display parity.

B's canonical stream deliberately projects a narrow contract, so this endpoint
delegates to the configured :class:`AgentRuntimeBackend` to return a bounded,
display-only view of runtime session parts.  Nothing is persisted; approvals
stay on the existing B-side flow.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from termflow_control_plane.api.dependencies import require_admin
from termflow_control_plane.errors import TermFlowError
from termflow_control_plane.plugins.agent_broker.agent.runtime_backend import (
    AgentRuntimeBackend,
)
from termflow_control_plane.plugins.agent_broker.api.dependencies import (
    get_agent_repositories,
    get_agent_runtime_backend,
)
from termflow_control_plane.plugins.agent_broker.persistence.repositories import (
    AgentRepositoryBundle,
)

router = APIRouter(
    prefix="/api/v1/agent/conversations",
    tags=["agent"],
    dependencies=[Depends(require_admin)],
)


@router.get("/{conversation_id}/parts")
async def get_agent_conversation_parts(
    conversation_id: UUID,
    request: Request,
    repositories: Annotated[AgentRepositoryBundle, Depends(get_agent_repositories)],
    runtime_backend: Annotated[AgentRuntimeBackend, Depends(get_agent_runtime_backend)],
) -> JSONResponse:
    """Return bounded runtime session parts for the conversation (display only)."""
    del request
    if await repositories.agent_conversations.get_by_id(conversation_id) is None:
        raise TermFlowError("conversation_not_found", 404, "The Agent Conversation does not exist.")
    ref = await repositories.agent_backend_conversations.get_by_conversation(conversation_id)
    if ref is None:
        return JSONResponse({"parts": []})
    parts = await runtime_backend.list_session_parts(ref.provider_ref, limit=50)
    return JSONResponse({"parts": parts})
