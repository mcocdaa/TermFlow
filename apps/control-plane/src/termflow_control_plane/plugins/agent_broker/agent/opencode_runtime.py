"""Concrete OpenCode implementation of :class:`AgentRuntimeBackend`.

Encapsulates all OpenCode-specific HTTP Basic Auth calls, health/MCP probes,
adapter construction, bounded session-part display projection, and pinned
MCP tool-allowlist drift checks inside the Agent Broker plugin.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
from pydantic import SecretStr

from termflow_control_plane.plugins.agent_broker.agent.backend import AgentBackend
from termflow_control_plane.plugins.agent_broker.agent.http_runtime_client import (
    HttpHealthRuntimeClient,
    resolve_binding_runtime_epoch,
    settings_capability_secret_provider,
)
from termflow_control_plane.plugins.agent_broker.agent.opencode import OpenCodeAdapter
from termflow_control_plane.plugins.agent_broker.agent.runtime_supervisor import (
    SupervisorConnector,
)
from termflow_control_plane.plugins.agent_broker.api.mcp_server import (
    check_tool_config_drift,
    pinned_allowlist_from_fixture,
)
from termflow_control_plane.plugins.agent_broker.config import AgentBrokerSettings
from termflow_control_plane.plugins.agent_broker.persistence.repositories import (
    AgentRepositoryBundle,
)
from termflow_control_plane.plugins.protocol import RuntimeRef

#: Pinned OpenCode HTTP contract version negotiated by the adapter.
PINNED_OPENCODE_BACKEND_VERSION = "0.1.0"

_MAX_TEXT = 8192
_MAX_INPUT = 4096
_MAX_ERROR = 2048


def _bounded(value: object, limit: int) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            return None
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（已截断）"


def _tool_input_view(raw: object) -> tuple[object, list[str]]:
    """Hide constant/default tool params so the display card shows real choices."""
    payload = raw
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return raw, []
    if not isinstance(payload, dict):
        return raw, []
    params = payload.get("params")
    if not isinstance(params, dict):
        return raw, []
    omitted = [
        key
        for key, value in params.items()
        if (
            key == "conversation_id"
            or (key == "submit" and value is True)
            or (key == "max_bytes" and value == 65536)
        )
    ]
    if omitted:
        payload = {**payload, "params": {k: v for k, v in params.items() if k not in omitted}}
    return payload, omitted


def project_opencode_session_parts(raw: object) -> list[dict[str, object]]:
    """Normalize raw OpenCode ``/session/{id}/message`` items to bounded display parts."""
    if not isinstance(raw, list):
        return []
    parts: list[dict[str, object]] = []
    for message in raw[-30:]:
        if not isinstance(message, dict):
            continue
        info = message.get("info")
        role = info.get("role") if isinstance(info, dict) else None
        for part in message.get("parts") or []:
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if kind in ("text", "reasoning"):
                parts.append(
                    {
                        "type": kind,
                        "id": part.get("id"),
                        "role": role,
                        "text": _bounded(part.get("text"), _MAX_TEXT),
                    }
                )
            elif kind == "tool":
                raw_state = part.get("state")
                state = raw_state if isinstance(raw_state, dict) else {}
                input_view, input_omitted = _tool_input_view(state.get("input"))
                parts.append(
                    {
                        "type": "tool",
                        "id": part.get("id"),
                        "tool": part.get("tool"),
                        "status": state.get("status"),
                        "input": _bounded(input_view, _MAX_INPUT),
                        "input_omitted": input_omitted,
                        "output": _bounded(state.get("output"), _MAX_TEXT),
                        "error": _bounded(state.get("error"), _MAX_ERROR),
                    }
                )
            elif kind in ("step-start", "step-finish"):
                parts.append(
                    {
                        "type": kind,
                        "id": part.get("id"),
                        "reason": part.get("reason"),
                        "cost": part.get("cost"),
                        "tokens": part.get("tokens"),
                    }
                )
    return parts


class OpenCodeRuntimeBackend:
    """Reference OpenCode runtime backend configured via :class:`AgentBrokerSettings`."""

    backend_kind: str = "opencode"
    default_runtime_ref: str = "opencode-agent"

    def __init__(
        self,
        settings: AgentBrokerSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport

    @property
    def bootstrap_mcp_token(self) -> SecretStr | None:
        return self._settings.agent_opencode_mcp_token

    def _basic_auth(self) -> tuple[str, str] | None:
        username = self._settings.agent_opencode_username
        password = self._settings.agent_opencode_password
        if username is not None and password is not None:
            return (username, password.get_secret_value())
        return None

    def resolve_endpoint(self, runtime_ref: RuntimeRef) -> tuple[str, str]:
        del runtime_ref
        return (
            self._settings.agent_opencode_base_url,
            self._settings.agent_opencode_directory,
        )

    def create_adapter(
        self,
        *,
        base_url: str,
        directory: str,
        provider_id: str,
        model_id: str,
        runtime_id: str | None = None,
        binding_capability_epoch: int = 0,
    ) -> AgentBackend:
        auth = self._basic_auth()
        return OpenCodeAdapter(
            base_url=base_url,
            directory=directory,
            backend_version=PINNED_OPENCODE_BACKEND_VERSION,
            provider_id=provider_id,
            model_id=model_id,
            runtime_id=runtime_id,
            binding_capability_epoch=binding_capability_epoch,
            username=auth[0] if auth is not None else None,
            password=auth[1] if auth is not None else None,
        )

    def build_supervisor(
        self,
        *,
        repositories: AgentRepositoryBundle,
    ) -> SupervisorConnector:
        async def resolve_epoch(runtime_ref: RuntimeRef) -> int:
            return await resolve_binding_runtime_epoch(
                runtime_ref,
                get_by_runtime_ref=repositories.agent_bindings.get_by_runtime_ref,
            )

        auth = self._basic_auth()
        client = HttpHealthRuntimeClient(
            base_url=self._settings.agent_opencode_base_url,
            username=auth[0] if auth is not None else None,
            password=auth[1] if auth is not None else None,
            directory=self._settings.agent_opencode_directory,
            epoch_resolver=resolve_epoch,
            transport=self._transport,
        )

        def token_getter() -> str | None:
            token = self._settings.agent_opencode_mcp_token
            return token.get_secret_value() if token is not None else None

        return SupervisorConnector(
            client,
            settings_capability_secret_provider(token_getter),
        )

    async def list_session_parts(
        self,
        provider_ref: str,
        *,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        base = str(self._settings.agent_opencode_base_url).rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=10, transport=self._transport) as client:
                response = await client.get(
                    f"{base}/session/{provider_ref}/message",
                    params={"directory": self._settings.agent_opencode_directory, "limit": limit},
                    auth=self._basic_auth(),
                )
        except httpx.HTTPError:
            return []
        if response.status_code != 200:
            return []
        return project_opencode_session_parts(response.json())

    async def verify_mcp_tool_allowlist(
        self,
        registered_tools: set[str],
    ) -> None:
        config_path = self._settings.opencode_config_path
        if not config_path:
            return
        allowlist = pinned_allowlist_from_fixture(
            await asyncio.to_thread(lambda: Path(config_path).read_text(encoding="utf-8"))
        )
        check_tool_config_drift(registered_tools, allowlist)
