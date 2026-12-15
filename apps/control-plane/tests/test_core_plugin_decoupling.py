"""Decoupling tests for standalone core, deletion hooks, and AgentRuntimeBackend."""

from __future__ import annotations

import base64
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from termflow_control_plane.app import create_app
from termflow_control_plane.config import Settings
from termflow_control_plane.persistence.database import Database
from termflow_control_plane.plugins.agent_broker.agent.opencode_runtime import (
    OpenCodeRuntimeBackend,
)
from termflow_control_plane.plugins.agent_broker.agent.runtime_backend import AgentRuntimeBackend
from termflow_control_plane.plugins.agent_broker.config import AgentBrokerSettings
from termflow_control_plane.plugins.agent_broker.persistence.repositories import (
    AgentRepositoryBundle,
)
from termflow_control_plane.plugins.agent_broker.plugin import AgentBrokerPlugin
from termflow_control_plane.plugins.protocol import (
    BFeatureContext,
    DeletionLifecycleRegistry,
    EventSubscriptionRegistry,
    FeatureRouteRegistry,
    MigrationManifest,
    RuntimeRef,
    ScopeResolver,
)

ADMIN_TOKEN = "admin-token-that-is-long-enough-for-tests"
ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}


def _core_settings(tmp_path: Path, name: str = "core.db") -> Settings:
    return Settings(
        admin_token=ADMIN_TOKEN,
        database_url=f"sqlite+aiosqlite:///{tmp_path / name}",
        allow_insecure_loopback=True,
    )


def _provision_computer_and_term(client: TestClient) -> tuple[UUID, UUID]:
    enrollment = client.post("/api/v1/enrollment-tokens", headers=ADMIN_HEADERS)
    assert enrollment.status_code == 201, enrollment.text
    enrolled = client.post(
        "/api/v1/installations/enroll",
        json={"enrollment_token": enrollment.json()["token"], "hostname": "core-only"},
    )
    assert enrolled.status_code == 201, enrolled.text
    installation_id = UUID(str(enrolled.json()["installation_id"]))
    installation_token = str(enrolled.json()["installation_token"])
    term_id = uuid4()
    registered = client.post(
        "/api/v1/instances/register",
        headers={"Authorization": f"Bearer {installation_token}"},
        json={"instance_id": str(term_id), "name": "core-term"},
    )
    assert registered.status_code == 201, registered.text
    return installation_id, term_id


def test_standalone_core_app_runs_and_deletes_without_agent_plugin(tmp_path: Path) -> None:
    """Core serves health, dashboard, and 204 deletes with zero feature plugins."""
    settings = _core_settings(tmp_path, "standalone.db")
    app = create_app(settings=settings, database=Database(settings.database_url), plugins=())

    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/api/v1/dashboard", headers=ADMIN_HEADERS).status_code == 200
        assert client.get("/api/v1/agent/capabilities").status_code == 404

        installation_id, term_id = _provision_computer_and_term(client)

        deleted_term = client.delete(f"/api/v1/terms/{term_id}", headers=ADMIN_HEADERS)
        assert deleted_term.status_code == 204
        assert client.delete(f"/api/v1/terms/{term_id}", headers=ADMIN_HEADERS).status_code == 404

        deleted_computer = client.delete(
            f"/api/v1/computers/{installation_id}",
            headers=ADMIN_HEADERS,
        )
        assert deleted_computer.status_code == 204
        assert (
            client.delete(
                f"/api/v1/computers/{installation_id}",
                headers=ADMIN_HEADERS,
            ).status_code
            == 404
        )


class _RecordingDeletionHook:
    def __init__(self) -> None:
        self.before_calls: list[tuple[str, UUID, tuple[UUID, ...]]] = []
        self.missing_calls: list[tuple[str, UUID]] = []

    async def on_missing_target(
        self,
        request: Request,
        *,
        target_kind: str,
        target_id: UUID,
    ) -> Response | None:
        del request
        self.missing_calls.append((target_kind, target_id))
        if any(kind == target_kind and tid == target_id for kind, tid, _ in self.before_calls):
            return JSONResponse(
                status_code=202,
                content={"hook": "reused", "target_id": str(target_id)},
            )
        return None

    async def on_before_delete(
        self,
        request: Request,
        *,
        target_kind: str,
        target_id: UUID,
        term_ids: tuple[UUID, ...] = (),
    ) -> Response | None:
        del request
        self.before_calls.append((target_kind, target_id, term_ids))
        return JSONResponse(
            status_code=202,
            content={"hook": "deferred", "target_id": str(target_id)},
        )


class _HookOnlyPlugin:
    id = "hook_only_test"
    version = "0.1.0"
    requires_core_api = "0.2.0"

    def __init__(self, hook: _RecordingDeletionHook) -> None:
        self._hook = hook

    def is_enabled(self) -> bool:
        return True

    def mount_app(self, app: FastAPI, *, enabled: bool) -> None:
        del app, enabled

    def register_deletion_hooks(self, registry: DeletionLifecycleRegistry) -> None:
        registry.register(self.id, self._hook)

    def register_scope_resolvers(self) -> tuple[ScopeResolver, ...]:
        return ()

    async def prepare_lifespan(
        self,
        app: FastAPI,
        *,
        schema_ready: bool,
        schema_reason: str | None,
    ) -> None:
        del app, schema_ready, schema_reason

    async def enter_lifespan(self, stack: AsyncExitStack, app: FastAPI) -> None:
        del stack, app

    async def purge_expired(self, *, now: datetime) -> dict[str, int]:
        del now
        return {}

    async def synchronize_auth_epoch(self, epoch: int) -> None:
        del epoch

    def register_services(self, context: BFeatureContext) -> None:
        del context

    def register_routes(self, routes: FeatureRouteRegistry) -> None:
        del routes

    def register_event_handlers(self, subscriptions: EventSubscriptionRegistry) -> None:
        del subscriptions

    def register_migrations(self, manifest: MigrationManifest) -> None:
        del manifest

    async def startup(self, context: BFeatureContext) -> None:
        del context

    async def shutdown(self) -> None:
        return None


def test_custom_deletion_lifecycle_hook_intercepts_core_deletes(tmp_path: Path) -> None:
    """Core invokes generic DeletionLifecycleHook registrations without plugin imports."""
    hook = _RecordingDeletionHook()
    settings = _core_settings(tmp_path, "hooks.db")
    app = create_app(
        settings=settings,
        database=Database(settings.database_url),
        plugins=(_HookOnlyPlugin(hook),),
    )

    with TestClient(app) as client:
        installation_id, term_id = _provision_computer_and_term(client)

        first = client.delete(f"/api/v1/terms/{term_id}", headers=ADMIN_HEADERS)
        assert first.status_code == 202
        assert first.json() == {"hook": "deferred", "target_id": str(term_id)}
        assert hook.before_calls == [("term", term_id, (term_id,))]

        second = client.delete(f"/api/v1/terms/{term_id}", headers=ADMIN_HEADERS)
        assert second.status_code == 202
        assert second.json() == {"hook": "reused", "target_id": str(term_id)}
        assert hook.missing_calls == [("term", term_id)]

        deleted_comp = client.delete(
            f"/api/v1/computers/{installation_id}",
            headers=ADMIN_HEADERS,
        )
        assert deleted_comp.status_code == 202
        assert hook.before_calls[-1] == ("installation", installation_id, ())


class _FakeRuntimeBackend:
    """Minimal AgentRuntimeBackend verifying zero OpenCode coupling in API handlers."""

    backend_kind = "fake-runtime"
    default_runtime_ref = "fake-agent-runtime"

    def __init__(self, settings: AgentBrokerSettings) -> None:
        self._delegate = OpenCodeRuntimeBackend(settings)
        self.part_calls: list[tuple[str, int]] = []

    @property
    def bootstrap_mcp_token(self) -> SecretStr | None:
        return self._delegate.bootstrap_mcp_token

    def resolve_endpoint(self, runtime_ref: RuntimeRef) -> tuple[str, str]:
        return self._delegate.resolve_endpoint(runtime_ref)

    def create_adapter(
        self,
        *,
        base_url: str,
        directory: str,
        provider_id: str,
        model_id: str,
        runtime_id: str | None = None,
        binding_capability_epoch: int = 0,
    ) -> Any:
        return self._delegate.create_adapter(
            base_url=base_url,
            directory=directory,
            provider_id=provider_id,
            model_id=model_id,
            runtime_id=runtime_id,
            binding_capability_epoch=binding_capability_epoch,
        )

    def build_supervisor(self, *, repositories: AgentRepositoryBundle) -> Any:
        return self._delegate.build_supervisor(repositories=repositories)

    async def list_session_parts(
        self,
        provider_ref: str,
        *,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        self.part_calls.append((provider_ref, limit))
        return [{"type": "text", "id": "p-1", "role": "assistant", "text": "hello from backend"}]

    async def verify_mcp_tool_allowlist(self, registered_tools: set[str]) -> None:
        del registered_tools


def test_agent_parts_delegates_to_injected_runtime_backend(tmp_path: Path) -> None:
    """``agent_parts`` calls AgentRuntimeBackend without direct HTTP calls."""
    agent_settings = AgentBrokerSettings()
    fake_backend = _FakeRuntimeBackend(agent_settings)
    assert isinstance(fake_backend, AgentRuntimeBackend)

    settings = _core_settings(tmp_path, "runtime-backend.db")
    app = create_app(
        settings=settings,
        database=Database(settings.database_url),
        plugins=(AgentBrokerPlugin(settings=agent_settings, runtime_backend=fake_backend),),
    )

    with TestClient(app) as client:
        _installation_id, term_id = _provision_computer_and_term(client)

        async def seed_conversation() -> UUID:
            repos: AgentRepositoryBundle = client.app.state.agent_repositories
            profile = await repos.agent_profiles.create(
                display_name="fake-backend-profile",
                backend_kind="fake-runtime",
                config='{"model_id":"deepseek-v4-flash","provider_id":"deepseek"}',
            )
            binding = await repos.agent_bindings.create(
                profile_id=profile.id,
                term_id=term_id,
            )
            conversation = await repos.agent_conversations.create(
                binding_id=binding.id,
                title="parts-test",
            )
            await repos.agent_backend_conversations.create(
                conversation_id=conversation.id,
                backend_kind="fake-runtime",
                backend_version="1.0.0",
                runtime_id="fake-runtime-1",
                binding_capability_epoch=1,
                provider_ref="fake-session-42",
            )
            return conversation.id

        conversation_id = client.portal.call(seed_conversation)
        response = client.get(
            f"/api/v1/agent/conversations/{conversation_id}/parts",
            headers=ADMIN_HEADERS,
        )
        assert response.status_code == 200, response.text
        assert fake_backend.part_calls == [("fake-session-42", 50)]
        assert response.json() == {
            "parts": [
                {
                    "type": "text",
                    "id": "p-1",
                    "role": "assistant",
                    "text": "hello from backend",
                }
            ]
        }


@pytest.mark.asyncio
async def test_opencode_runtime_backend_projects_parts_with_basic_auth() -> None:
    """OpenCodeRuntimeBackend owns Basic Auth headers and bounded part projection."""
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json=[
                {
                    "info": {"role": "assistant"},
                    "parts": [
                        {"type": "text", "id": "t1", "text": "checked pane"},
                        {
                            "type": "tool",
                            "id": "tool1",
                            "tool": "pane_read",
                            "state": {
                                "status": "completed",
                                "input": {
                                    "params": {
                                        "pane_id": "%0",
                                        "conversation_id": "conv-1",
                                        "max_bytes": 65536,
                                    }
                                },
                                "output": "ok",
                            },
                        },
                    ],
                }
            ],
        )

    backend = OpenCodeRuntimeBackend(
        AgentBrokerSettings(
            agent_opencode_base_url="http://runtime.invalid:4096",
            agent_opencode_directory="/workspace",
            agent_opencode_username="termflow",
            agent_opencode_password=SecretStr("secret-pass"),
        ),
        transport=httpx.MockTransport(handler),
    )

    parts = await backend.list_session_parts("sess-9", limit=12)
    expected_auth = "Basic " + base64.b64encode(b"termflow:secret-pass").decode("ascii")
    assert captured["authorization"] == expected_auth
    assert captured["url"] == (
        "http://runtime.invalid:4096/session/sess-9/message?directory=%2Fworkspace&limit=12"
    )
    assert parts[0] == {"type": "text", "id": "t1", "role": "assistant", "text": "checked pane"}
    assert parts[1]["type"] == "tool"
    assert parts[1]["tool"] == "pane_read"
    assert sorted(parts[1]["input_omitted"]) == ["conversation_id", "max_bytes"]  # type: ignore[arg-type]
