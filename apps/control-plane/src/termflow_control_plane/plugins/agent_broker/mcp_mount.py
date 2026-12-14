"""Streamable HTTP MCP mount and fail-closed supervisor gate for Agent Broker."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.shared.exceptions import MCPError
from mcp_types import INTERNAL_ERROR, INVALID_REQUEST
from starlette._utils import get_route_path
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Match, Mount
from starlette.types import Receive, Scope, Send
from termflow_protocol.mcp import TermFlowErrorCode

from termflow_control_plane.plugins.agent_broker.agent.command_service import (
    CommandRouterGateway,
    CommandService,
)
from termflow_control_plane.plugins.agent_broker.agent.runtime_backend import (
    AgentRuntimeBackend,
)
from termflow_control_plane.plugins.agent_broker.agent.runtime_supervisor import (
    SupervisorConnector,
)
from termflow_control_plane.plugins.agent_broker.agent.terminal_ports import (
    ObservationService,
    WatchContinuationService,
)
from termflow_control_plane.plugins.agent_broker.agent.watches import (
    ObservationCursorStore,
)
from termflow_control_plane.plugins.agent_broker.api.mcp_server import (
    McpGuardrailConfig,
    build_mcp_server,
    create_streamable_http_app,
    principal_from_access_token,
)
from termflow_control_plane.plugins.agent_broker.auth import AgentTokenAuthenticator
from termflow_control_plane.plugins.agent_broker.config import AgentBrokerSettings
from termflow_control_plane.plugins.agent_broker.persistence.repositories import (
    AgentRepositoryBundle,
)
from termflow_control_plane.plugins.protocol import RuntimeRef

logger = logging.getLogger(__name__)


class AgentMcpInner:
    """Resolve the lifespan-built MCP ASGI app and dispatch to it (fail closed)."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        root_app = scope.get("app")
        inner = getattr(getattr(root_app, "state", None), "agent_mcp_app", None)
        if inner is None:
            response = Response("Agent Broker MCP endpoint is unavailable", status_code=404)
            await response(scope, receive, send)
            return
        await inner(scope, receive, send)


class AgentMcpMount(Mount):
    """Mount serving the Agent Broker MCP app under ``/api/v1/agent/mcp``.

    Matches both ``/api/v1/agent/mcp`` and ``/api/v1/agent/mcp/`` and rewrites
    the child scope so the inner Streamable HTTP app (built at ``path="/"``)
    always sees its own root route.  Requests before lifespan bootstrap fail
    closed with 404.
    """

    def __init__(self, path: str) -> None:
        super().__init__(path, app=AgentMcpInner())

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] in ("http", "websocket"):
            route_path = get_route_path(scope)
            if route_path == self.path or route_path == f"{self.path}/":
                root_path = scope.get("root_path", "")
                return Match.FULL, {
                    "path": root_path + self.path + "/",
                    "path_params": {},
                    "app_root_path": scope.get("app_root_path", root_path),
                    "root_path": root_path + self.path,
                    "endpoint": self.app,
                }
        return super().matches(scope)


def build_mcp_tool_gate(
    *,
    repositories: AgentRepositoryBundle,
    supervisor: SupervisorConnector | None,
) -> Callable[[], Awaitable[None]]:
    """Build the supervisor's fail-closed MCP tool-call admission gate."""

    async def gate() -> None:
        access_token = get_access_token()
        if access_token is None:
            raise MCPError(
                code=INVALID_REQUEST,
                message="an authenticated agent token is required",
            )
        principal = principal_from_access_token(access_token)
        binding = await repositories.agent_bindings.get_by_id(principal.binding_id)
        if binding is None or not binding.runtime_ref or binding.runtime_epoch is None:
            raise MCPError(
                code=INTERNAL_ERROR,
                message="the binding has no admitted runtime; the tool call fails closed",
                data={"termflow_error_code": TermFlowErrorCode.INTERNAL_ERROR.value},
            )
        if principal.runtime_epoch != binding.runtime_epoch:
            raise MCPError(
                code=INTERNAL_ERROR,
                message="the token carries a stale runtime epoch; the tool call fails closed",
                data={"termflow_error_code": TermFlowErrorCode.INTERNAL_ERROR.value},
            )
        if supervisor is None:
            raise MCPError(
                code=INTERNAL_ERROR,
                message="no runtime supervisor is wired; the tool call fails closed",
                data={"termflow_error_code": TermFlowErrorCode.INTERNAL_ERROR.value},
            )
        try:
            accepted = supervisor.accept_tool_call(
                RuntimeRef(binding.runtime_ref.strip()), binding.runtime_epoch
            )
        except Exception:
            logger.exception("Agent MCP tool gate raised; failing closed")
            accepted = False
        if not accepted:
            raise MCPError(
                code=INTERNAL_ERROR,
                message="the binding runtime is not ready; the tool call fails closed",
                data={"termflow_error_code": TermFlowErrorCode.INTERNAL_ERROR.value},
            )

    return gate


class SupervisorGatedToolPort:
    """Apply the MCP tool-call gate at the boundary of a tool port."""

    def __init__(
        self,
        delegate: object,
        gate: Callable[[], Awaitable[None]],
    ) -> None:
        self._delegate = delegate
        self._gate = gate

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._delegate, name)
        if not callable(attribute):
            return attribute

        async def gated(*args: Any, **kwargs: Any) -> Any:
            await self._gate()
            return await attribute(*args, **kwargs)

        return gated


async def build_agent_mcp_app(
    app: FastAPI,
    *,
    settings: AgentBrokerSettings,
    repositories: AgentRepositoryBundle,
    runtime_backend: AgentRuntimeBackend,
) -> Starlette:
    """Assemble the MCP Streamable HTTP server once lifespan dependencies exist."""
    guardrails = McpGuardrailConfig(
        approval_wait_timeout_seconds=settings.agent_approval_wait_timeout_seconds,
        approval_ttl_seconds=settings.agent_approval_ttl_seconds,
        tool_timeout_seconds=settings.agent_tool_timeout_seconds,
    )
    commands = CommandService(
        repositories=repositories,
        sessions=app.state.session_factory,
        gateway=CommandRouterGateway(app.state.command_router),
        observation=ObservationService(
            app.state.registry,
            cursor_store=ObservationCursorStore(app.state.session_factory),
        ),
        approval_wait_timeout_seconds=settings.agent_approval_wait_timeout_seconds,
        approval_ttl_seconds=settings.agent_approval_ttl_seconds,
        audit=app.state.approval_audit,
        policy=app.state.approval_policy,
    )
    app.state.command_service = commands
    tool_gate = build_mcp_tool_gate(
        repositories=repositories,
        supervisor=getattr(app.state, "agent_runtime_supervisor", None),
    )
    server = build_mcp_server(
        observation=SupervisorGatedToolPort(
            ObservationService(
                app.state.registry,
                cursor_store=ObservationCursorStore(app.state.session_factory),
            ),
            tool_gate,
        ),
        continuation=SupervisorGatedToolPort(
            WatchContinuationService(
                repositories.watches,
                repositories.agent_bindings,
            ),
            tool_gate,
        ),
        policy_checker=repositories,
        token_auth=AgentTokenAuthenticator(repositories),
        sessions=app.state.session_factory,
        commands=SupervisorGatedToolPort(commands, tool_gate),
        guardrails=guardrails,
    )
    registered = {tool.name for tool in await server.list_tools()}
    await runtime_backend.verify_mcp_tool_allowlist(registered)
    return create_streamable_http_app(
        server,
        path="/",
        max_request_bytes=settings.agent_mcp_max_request_bytes,
        allowed_hosts=settings.agent_mcp_allowed_hosts,
    )
