"""Runtime-agnostic backend protocol for Agent Broker runtime adapters.

Decouples the Agent Broker plugin, runtime registry, and API endpoints from
concrete runtime implementations (such as OpenCode HTTP Basic Auth, health
probes, session-part reads, and tool-allowlist drift checks).
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import SecretStr

from termflow_control_plane.plugins.agent_broker.agent.backend import AgentBackend
from termflow_control_plane.plugins.agent_broker.agent.runtime_supervisor import (
    SupervisorConnector,
)
from termflow_control_plane.plugins.agent_broker.persistence.repositories import (
    AgentRepositoryBundle,
)
from termflow_control_plane.plugins.protocol import RuntimeRef


@runtime_checkable
class AgentRuntimeBackend(Protocol):
    """Contract every concrete Agent runtime adapter must satisfy."""

    @property
    def backend_kind(self) -> str: ...

    @property
    def default_runtime_ref(self) -> str: ...

    @property
    def bootstrap_mcp_token(self) -> SecretStr | None: ...

    def resolve_endpoint(self, runtime_ref: RuntimeRef) -> tuple[str, str]: ...

    def create_adapter(
        self,
        *,
        base_url: str,
        directory: str,
        provider_id: str,
        model_id: str,
        runtime_id: str | None = None,
        binding_capability_epoch: int = 0,
    ) -> AgentBackend: ...

    def build_supervisor(
        self,
        *,
        repositories: AgentRepositoryBundle,
    ) -> SupervisorConnector: ...

    async def list_session_parts(
        self,
        provider_ref: str,
        *,
        limit: int = 50,
    ) -> list[dict[str, object]]: ...

    async def verify_mcp_tool_allowlist(
        self,
        registered_tools: set[str],
    ) -> None: ...
