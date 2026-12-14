"""FastAPI dependency boundaries owned by the Agent Broker plugin."""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials

from termflow_control_plane.api.dependencies import bearer, get_settings
from termflow_control_plane.auth.tokens import secret_text_matches
from termflow_control_plane.config import Settings
from termflow_control_plane.errors import TermFlowError
from termflow_control_plane.plugins.agent_broker.agent.opencode_runtime import (
    OpenCodeRuntimeBackend,
)
from termflow_control_plane.plugins.agent_broker.agent.runtime_backend import (
    AgentRuntimeBackend,
)
from termflow_control_plane.plugins.agent_broker.config import AgentBrokerSettings
from termflow_control_plane.plugins.agent_broker.persistence.repositories import (
    AgentRepositoryBundle,
)


def get_agent_settings(request: Request) -> AgentBrokerSettings:
    existing = getattr(request.app.state, "agent_broker_settings", None)
    if isinstance(existing, AgentBrokerSettings):
        return existing
    loaded = AgentBrokerSettings()
    request.app.state.agent_broker_settings = loaded
    return loaded


def get_agent_repositories(request: Request) -> AgentRepositoryBundle:
    existing = getattr(request.app.state, "agent_repositories", None)
    if isinstance(existing, AgentRepositoryBundle):
        return existing
    bundle = AgentRepositoryBundle(request.app.state.session_factory)
    request.app.state.agent_repositories = bundle
    return bundle


def get_agent_runtime_backend(request: Request) -> AgentRuntimeBackend:
    existing = getattr(request.app.state, "agent_runtime_backend", None)
    if existing is not None:
        return cast(AgentRuntimeBackend, existing)
    backend = OpenCodeRuntimeBackend(get_agent_settings(request))
    request.app.state.agent_runtime_backend = backend
    return backend


def require_agent_schema(request: Request) -> None:
    """Fence every functional Agent API while its schema is unavailable."""
    if not getattr(request.app.state, "agent_schema_ready", True):
        raise TermFlowError(
            "recovery_failed",
            503,
            "Agent recovery is incomplete.",
        )


def _raw_bearer(credentials: HTTPAuthorizationCredentials | None) -> str:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise TermFlowError("unauthorized", 401, "Authentication is required.")
    return credentials.credentials


async def require_cleanup_helper(
    settings: Annotated[Settings, Depends(get_settings)],
    agent_settings: Annotated[AgentBrokerSettings, Depends(get_agent_settings)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    supplied = _raw_bearer(credentials)
    expected = agent_settings.agent_cleanup_helper_token
    if (
        expected is None
        or not expected.get_secret_value()
        or secret_text_matches(supplied, settings.admin_token.get_secret_value())
        or not secret_text_matches(supplied, expected.get_secret_value())
    ):
        raise TermFlowError("unauthorized", 401, "Cleanup helper authentication is required.")
