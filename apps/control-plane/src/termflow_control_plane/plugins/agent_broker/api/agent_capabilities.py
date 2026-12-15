"""Capability-discovery endpoint for the Agent Broker plugin.

C hides Agent UI/streams based on this response rather than relying on Agent
API 404 responses, so a disabled Agent Broker remains discoverable.

The endpoint is intentionally unauthenticated and mounted unconditionally while
the plugin is installed: it reveals only a non-sensitive deployment feature
flag and stays reachable when the plugin itself is disabled.
"""

from __future__ import annotations

from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from termflow_control_plane.plugins.agent_broker.api.dependencies import get_agent_settings
from termflow_control_plane.plugins.agent_broker.config import AgentBrokerSettings

router = APIRouter(prefix="/api/v1/agent", tags=["agent"])


class AgentCapabilitiesResponse(BaseModel):
    """Agent Broker capability-discovery payload consumed by C."""

    model_config = ConfigDict(extra="forbid")

    agent_broker_enabled: bool
    state: Literal["starting", "ready", "degraded", "disabled"] = "starting"
    reason_code: Literal["recovery_failed"] | None = None
    #: Delegated Write Grants are design-only in 0.2.0; always False so C can
    #: display the disabled capability.
    delegated_write_grants_enabled: bool = False


@router.get("/capabilities", response_model=AgentCapabilitiesResponse)
async def get_agent_capabilities(
    request: Request,
    agent_settings: Annotated[AgentBrokerSettings, Depends(get_agent_settings)],
) -> AgentCapabilitiesResponse:
    plugin = getattr(request.app.state, "agent_broker_plugin", None)
    coordinator = getattr(plugin, "startup_coordinator", None)
    state = coordinator.result.state if coordinator is not None else "starting"
    reason = coordinator.result.reason_code if coordinator is not None else None
    return AgentCapabilitiesResponse(
        agent_broker_enabled=agent_settings.agent_broker_enabled,
        state=cast(
            Literal["starting", "ready", "degraded", "disabled"],
            state if agent_settings.agent_broker_enabled else "disabled",
        ),
        reason_code=reason,
        delegated_write_grants_enabled=agent_settings.agent_delegated_write_grants_enabled,
    )
