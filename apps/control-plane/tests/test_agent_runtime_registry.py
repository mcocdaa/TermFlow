"""AgentRuntimeRegistry tests (M4.5 spec §1/§6 binding-scoped runtime mapping).

The registry resolves each ``AgentBinding`` to a dedicated adapter instance
(base_url/directory/runtime_id/binding_capability_epoch), attests the runtime
through the supervisor's fail-closed ``register``/``accept_activation`` gates,
refuses a second binding that would share a runtime endpoint (plan gate 6),
and owns the per-binding ``AgentPipelineService`` lifecycle (``start_all`` /
``stop_all`` / ``pipeline_for``).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError
from termflow_control_plane.persistence.database import Database
from termflow_control_plane.plugins.agent_broker.agent.backend import (
    AgentBackendCapabilities,
    CancelScope,
    ConcurrencyMode,
    ContextMode,
    ReplayMode,
    RuntimeIsolation,
    SubmitMode,
    ToolCallIdentity,
)
from termflow_control_plane.plugins.agent_broker.agent.pipeline import (
    AgentPipelineService,
)
from termflow_control_plane.plugins.agent_broker.agent.provider_catalog import (
    ProviderCatalog,
    ProviderCatalogEntry,
)
from termflow_control_plane.plugins.agent_broker.agent.runtime_registry import (
    PINNED_OPENCODE_BACKEND_VERSION,
    AgentRuntimeRegistry,
    RuntimeShutdownError,
)
from termflow_control_plane.plugins.agent_broker.agent.runtime_supervisor import (
    RuntimeNotReadyError,
    SupervisorConnector,
)
from termflow_control_plane.plugins.agent_broker.agent.stream_hub import AgentStreamHub
from termflow_control_plane.plugins.agent_broker.config import (
    AgentBrokerSettings as Settings,
)
from termflow_control_plane.plugins.agent_broker.persistence.models import AgentBinding
from termflow_control_plane.plugins.agent_broker.persistence.repositories import (
    AgentRepositoryBundle as RepositoryBundle,
)
from termflow_control_plane.plugins.protocol import (
    BackendOperationOutcome,
    BackendOperationResult,
    DrainStatus,
    RuntimeHealth,
    RuntimeRef,
    RuntimeStatus,
)

RUNTIME_REF = "runtime-1"
CAPABILITY_REF = "capability-1"
CANONICAL_PROFILE_CONFIG = '{"model_id":"deepseek-v4-flash","provider_id":"deepseek"}'
TEST_PROVIDER_CATALOG = ProviderCatalog(
    (
        ProviderCatalogEntry(
            provider_id="deepseek",
            model_ids=frozenset({"deepseek-v4-flash", "deepseek-reasoner"}),
            endpoint_origin="https://api.deepseek.com",
            region="global",
            retention_terms="no more than 30 days",
            retention_version="2026-09-01",
            no_training=True,
            credential_source="OPENAI_API_KEY",
            policy_version="2026-09-01",
        ),
    )
)


async def valid_profile_config(profile_id: UUID) -> object | None:
    del profile_id
    return CANONICAL_PROFILE_CONFIG


# ---------------------------------------------------------------------------
# Test doubles.
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def repositories(tmp_path) -> RepositoryBundle:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'registry.db'}")
    await database.initialize()
    bundle = RepositoryBundle(database.session_factory)
    # Test seam: let tests open ad-hoc sessions against the same database.
    bundle.session_factory = database.session_factory  # type: ignore[attr-defined]
    try:
        yield bundle
    finally:
        await database.dispose()


@pytest.fixture
def settings() -> Settings:
    return Settings()


@pytest.fixture
def hub() -> AgentStreamHub:
    return AgentStreamHub()


def make_binding(
    *,
    binding_id: UUID | None = None,
    profile_id: UUID | None = None,
    runtime_ref: str | None = RUNTIME_REF,
    runtime_epoch: int | None = 1,
    capability_ref: str | None = CAPABILITY_REF,
) -> AgentBinding:
    return AgentBinding(
        id=binding_id or uuid4(),
        profile_id=profile_id or uuid4(),
        term_id=uuid4(),
        status="ready",
        runtime_ref=runtime_ref,
        runtime_epoch=runtime_epoch,
        capability_ref=capability_ref,
    )


class FakeRuntimeClient:
    """Minimal runtime-manager double: only ``health`` is exercised by the gate."""

    def __init__(self, *, ready: bool = True, epoch: int = 1) -> None:
        self._ready = ready
        self._epoch = epoch
        self._removed: set[RuntimeRef] = set()

    async def health(self, runtime_ref: RuntimeRef) -> RuntimeHealth:
        if runtime_ref in self._removed:
            return RuntimeHealth(
                status=RuntimeStatus.UNKNOWN,
                epoch=self._epoch,
                observed_at=datetime.now(UTC),
            )
        return RuntimeHealth(
            status=RuntimeStatus.READY if self._ready else RuntimeStatus.NOT_READY,
            epoch=self._epoch,
            observed_at=datetime.now(UTC),
        )

    async def quiesce(self, runtime_ref: RuntimeRef, deadline: datetime) -> DrainStatus:
        del runtime_ref, deadline
        return DrainStatus.DRAINED

    async def restart(
        self, runtime_ref: RuntimeRef, epoch: int, capability_secret: str
    ) -> RuntimeHealth:
        del runtime_ref, epoch, capability_secret
        return await self.health(RuntimeRef(RUNTIME_REF))

    async def cleanup(self, runtime_ref: RuntimeRef) -> BackendOperationResult:
        self._removed.add(runtime_ref)
        return BackendOperationResult(outcome=BackendOperationOutcome.CONFIRMED)


def make_supervisor(*, ready: bool = True, epoch: int = 1) -> SupervisorConnector:
    return SupervisorConnector(
        FakeRuntimeClient(ready=ready, epoch=epoch),
        lambda capability_ref, epoch: f"secret-{epoch}",
        health_poll_delay_seconds=0.0,
    )


class FakeAdapter:
    """Adapter double recording its constructor kwargs and close calls.

    ``events`` never yields (a hanging subscription) so a started pipeline's
    SSE consumer idles until ``stop()`` cancels it; no registry test needs to
    drive real backend events.
    """

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.closed = False
        self.directory = kwargs.get("directory", "/workspace")
        self.runtime_id = kwargs.get("runtime_id") or "runtime-1"

    async def capabilities(self) -> AgentBackendCapabilities:
        return AgentBackendCapabilities(
            context_mode=ContextMode.LOST_ON_RESTART,
            submit_mode=SubmitMode.NON_IDEMPOTENT,
            cancel_scope=CancelScope.CONVERSATION,
            replay_mode=ReplayMode.NONE,
            concurrency_mode=ConcurrencyMode.SERIALIZED,
            tool_call_identity=ToolCallIdentity.BINDING,
            runtime_isolation=RuntimeIsolation.BINDING,
        )

    async def events(self, scope):  # pragma: no cover - hanging subscription
        del scope
        if False:
            yield

    async def close(self) -> None:
        self.closed = True


def make_registry(
    settings: Settings,
    repositories: RepositoryBundle,
    hub: AgentStreamHub,
    *,
    supervisor: SupervisorConnector | None = None,
    endpoint_provider=None,
    adapter_factory=None,
    profile_config_provider=valid_profile_config,
    provider_catalog: ProviderCatalog = TEST_PROVIDER_CATALOG,
) -> AgentRuntimeRegistry:
    return AgentRuntimeRegistry(
        settings=settings,
        repositories=repositories,
        sessions=repositories.session_factory,
        hub=hub,
        supervisor=supervisor,
        endpoint_provider=endpoint_provider,
        adapter_factory=adapter_factory,
        profile_config_provider=profile_config_provider,
        provider_catalog=provider_catalog,
    )


# ---------------------------------------------------------------------------
# Tests: binding -> adapter mapping.
# ---------------------------------------------------------------------------


async def test_production_profile_provider_loads_selected_config_from_repository(
    settings: Settings,
    repositories: RepositoryBundle,
    hub: AgentStreamHub,
) -> None:
    profile = await repositories.agent_profiles.create(
        display_name="repository-backed-profile",
        backend_kind="opencode",
        config=CANONICAL_PROFILE_CONFIG,
    )
    received: dict[str, Any] = {}

    def factory(**kwargs: Any) -> FakeAdapter:
        received.update(kwargs)
        return FakeAdapter(**kwargs)

    registry = AgentRuntimeRegistry(
        settings=settings,
        repositories=repositories,
        sessions=repositories.session_factory,
        hub=hub,
        supervisor=None,
        adapter_factory=factory,
        provider_catalog=TEST_PROVIDER_CATALOG,
    )

    await registry.build_pipeline(make_binding(profile_id=profile.id))

    assert received["provider_id"] == "deepseek"
    assert received["model_id"] == "deepseek-v4-flash"
    await registry.stop_all()


async def test_selected_profile_config_is_forwarded_to_adapter_factory(
    settings: Settings,
    repositories: RepositoryBundle,
    hub: AgentStreamHub,
) -> None:
    profile_id = uuid4()
    requested_profile_ids: list[UUID] = []
    received: dict[str, Any] = {}

    async def selected_profile_config(selected_profile_id: UUID) -> object | None:
        requested_profile_ids.append(selected_profile_id)
        return {"provider_id": "deepseek", "model_id": "deepseek-reasoner"}

    def factory(**kwargs: Any) -> FakeAdapter:
        received.update(kwargs)
        return FakeAdapter(**kwargs)

    registry = make_registry(
        settings,
        repositories,
        hub,
        profile_config_provider=selected_profile_config,
        adapter_factory=factory,
    )

    await registry.build_pipeline(make_binding(profile_id=profile_id))

    assert requested_profile_ids == [profile_id]
    assert received["provider_id"] == "deepseek"
    assert received["model_id"] == "deepseek-reasoner"
    await registry.stop_all()


async def test_missing_repository_profile_fails_before_adapter_or_publish(
    settings: Settings,
    repositories: RepositoryBundle,
    hub: AgentStreamHub,
) -> None:
    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = AgentRuntimeRegistry(
        settings=settings,
        repositories=repositories,
        sessions=repositories.session_factory,
        hub=hub,
        supervisor=None,
        adapter_factory=factory,
        provider_catalog=TEST_PROVIDER_CATALOG,
    )
    binding = make_binding()

    with pytest.raises(
        RuntimeNotReadyError,
        match=r"^agent profile is missing; activation fails closed$",
    ):
        await registry.build_pipeline(binding)

    assert created == []
    assert registry.pipeline_for(binding.id) is None


async def test_unexpected_profile_provider_error_propagates_without_publish(
    settings: Settings,
    repositories: RepositoryBundle,
    hub: AgentStreamHub,
) -> None:
    created: list[FakeAdapter] = []
    programming_error = RuntimeError("programming-secret-placeholder")

    async def failed_profile_config(profile_id: UUID) -> object | None:
        del profile_id
        raise programming_error

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(
        settings,
        repositories,
        hub,
        profile_config_provider=failed_profile_config,
        adapter_factory=factory,
    )
    binding = make_binding()

    with pytest.raises(RuntimeError) as captured:
        await registry.build_pipeline(binding)

    assert captured.value is programming_error
    assert not isinstance(captured.value, RuntimeNotReadyError)
    assert created == []
    assert registry.pipeline_for(binding.id) is None


async def test_sqlalchemy_profile_lookup_failure_is_stable_without_publish(
    settings: Settings,
    repositories: RepositoryBundle,
    hub: AgentStreamHub,
) -> None:
    created: list[FakeAdapter] = []
    database_error = SQLAlchemyError("database-secret-placeholder")

    async def failed_profile_config(profile_id: UUID) -> object | None:
        del profile_id
        raise database_error

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(
        settings,
        repositories,
        hub,
        profile_config_provider=failed_profile_config,
        adapter_factory=factory,
    )
    binding = make_binding()

    with pytest.raises(
        RuntimeNotReadyError,
        match=r"^agent profile lookup failed; activation fails closed$",
    ) as captured:
        await registry.build_pipeline(binding)

    assert "database-secret-placeholder" not in str(captured.value)
    assert created == []
    assert registry.pipeline_for(binding.id) is None


async def test_legacy_profile_config_fails_before_adapter_or_publish(
    settings: Settings,
    repositories: RepositoryBundle,
    hub: AgentStreamHub,
) -> None:
    created: list[FakeAdapter] = []
    secret = "legacy-secret-placeholder"

    async def legacy_profile_config(profile_id: UUID) -> object | None:
        del profile_id
        return f'{{"model":"default","credential":"{secret}"}}'

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(
        settings,
        repositories,
        hub,
        profile_config_provider=legacy_profile_config,
        adapter_factory=factory,
    )
    binding = make_binding()

    with pytest.raises(
        RuntimeNotReadyError,
        match=(r"^agent profile configuration is invalid; activation fails closed$"),
    ) as captured:
        await registry.build_pipeline(binding)

    assert secret not in str(captured.value)
    assert created == []
    assert registry.pipeline_for(binding.id) is None


@pytest.mark.parametrize(
    "profile_config",
    [
        {"provider_id": "unknown-provider", "model_id": "deepseek-v4-flash"},
        {"provider_id": "deepseek", "model_id": "unknown-model"},
    ],
)
async def test_unknown_profile_provider_or_model_fails_before_adapter_or_publish(
    settings: Settings,
    repositories: RepositoryBundle,
    hub: AgentStreamHub,
    profile_config: dict[str, str],
) -> None:
    created: list[FakeAdapter] = []

    async def selected_profile_config(profile_id: UUID) -> object | None:
        del profile_id
        return profile_config

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(
        settings,
        repositories,
        hub,
        profile_config_provider=selected_profile_config,
        adapter_factory=factory,
    )
    binding = make_binding()

    with pytest.raises(
        RuntimeNotReadyError,
        match=(
            r"^agent profile provider or model is unavailable; "
            r"activation fails closed$"
        ),
    ):
        await registry.build_pipeline(binding)

    assert created == []
    assert registry.pipeline_for(binding.id) is None


async def test_incomplete_provider_catalog_fails_before_adapter_or_publish(
    settings: Settings,
    repositories: RepositoryBundle,
    hub: AgentStreamHub,
) -> None:
    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(
        settings,
        repositories,
        hub,
        provider_catalog=ProviderCatalog(()),
        adapter_factory=factory,
    )
    binding = make_binding()

    with pytest.raises(
        RuntimeNotReadyError,
        match=(
            r"^agent profile provider or model is unavailable; "
            r"activation fails closed$"
        ),
    ):
        await registry.build_pipeline(binding)

    assert created == []
    assert registry.pipeline_for(binding.id) is None


async def test_default_incomplete_settings_catalog_fails_closed(
    settings: Settings,
    repositories: RepositoryBundle,
    hub: AgentStreamHub,
) -> None:
    profile = await repositories.agent_profiles.create(
        display_name="profile-with-incomplete-deployment-catalog",
        backend_kind="opencode",
        config=CANONICAL_PROFILE_CONFIG,
    )
    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = AgentRuntimeRegistry(
        settings=settings,
        repositories=repositories,
        sessions=repositories.session_factory,
        hub=hub,
        supervisor=None,
        adapter_factory=factory,
    )
    binding = make_binding(profile_id=profile.id)

    with pytest.raises(
        RuntimeNotReadyError,
        match=(
            r"^agent profile provider or model is unavailable; "
            r"activation fails closed$"
        ),
    ):
        await registry.build_pipeline(binding)

    assert created == []
    assert registry.pipeline_for(binding.id) is None


async def test_different_profile_configs_produce_different_adapter_model_kwargs(
    settings: Settings,
    repositories: RepositoryBundle,
    hub: AgentStreamHub,
) -> None:
    first_profile_id = uuid4()
    second_profile_id = uuid4()
    configs: dict[UUID, object] = {
        first_profile_id: {
            "provider_id": "deepseek",
            "model_id": "deepseek-v4-flash",
        },
        second_profile_id: {
            "provider_id": "deepseek",
            "model_id": "deepseek-reasoner",
        },
    }
    created: list[FakeAdapter] = []

    async def selected_profile_config(profile_id: UUID) -> object | None:
        return configs.get(profile_id)

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    def endpoint_provider(runtime_ref: RuntimeRef) -> tuple[str, str]:
        return (
            f"http://endpoint/{runtime_ref}",
            f"/workspaces/{runtime_ref}",
        )

    registry = make_registry(
        settings,
        repositories,
        hub,
        profile_config_provider=selected_profile_config,
        endpoint_provider=endpoint_provider,
        adapter_factory=factory,
    )

    await registry.build_pipeline(
        make_binding(profile_id=first_profile_id, runtime_ref="runtime-flash")
    )
    await registry.build_pipeline(
        make_binding(profile_id=second_profile_id, runtime_ref="runtime-reasoner")
    )

    assert [adapter.kwargs["provider_id"] for adapter in created] == [
        "deepseek",
        "deepseek",
    ]
    assert [adapter.kwargs["model_id"] for adapter in created] == [
        "deepseek-v4-flash",
        "deepseek-reasoner",
    ]
    await registry.stop_all()


async def test_build_pipeline_maps_binding_to_adapter(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    registry = make_registry(settings, repositories, hub)
    binding = make_binding(runtime_ref=RUNTIME_REF, runtime_epoch=3)

    pipeline = await registry.build_pipeline(binding)

    assert isinstance(pipeline, AgentPipelineService)
    adapter = pipeline.adapter
    assert adapter.base_url == settings.agent_opencode_base_url
    assert adapter.directory == settings.agent_opencode_directory
    assert adapter.runtime_id == RUNTIME_REF
    assert adapter.binding_capability_epoch == 3
    assert adapter.backend_version == PINNED_OPENCODE_BACKEND_VERSION
    assert registry.pipeline_for(binding.id) is pipeline
    assert pipeline.started is False  # build constructs; start_all starts
    await registry.stop_all()


async def test_build_pipeline_applies_configured_reconcile_attempt_limit(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    configured = settings.model_copy(update={"agent_pipeline_reconcile_attempts": 9})
    registry = make_registry(configured, repositories, hub)

    pipeline = await registry.build_pipeline(make_binding())

    assert pipeline._reconcile_attempts == 9
    await registry.stop_all()


async def test_injected_endpoint_provider_resolves_runtime(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    def provider(runtime_ref: RuntimeRef) -> tuple[str, str]:
        return (f"http://endpoint/{runtime_ref}", f"/workspaces/{runtime_ref}")

    registry = make_registry(settings, repositories, hub, endpoint_provider=provider)
    binding = make_binding(runtime_ref=RUNTIME_REF, runtime_epoch=1)

    pipeline = await registry.build_pipeline(binding)

    assert pipeline.adapter.base_url == "http://endpoint/runtime-1"
    assert pipeline.adapter.directory == "/workspaces/runtime-1"
    await registry.stop_all()


async def test_start_all_activates_and_starts_each_binding(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    # The settings-based default provider serves ONE binding: a multi-binding
    # test injects a provider with per-binding directories (M4.5 spec §6).
    def provider(runtime_ref: RuntimeRef) -> tuple[str, str]:
        return (f"http://endpoint/{runtime_ref}", f"/workspaces/{runtime_ref}")

    registry = make_registry(settings, repositories, hub, endpoint_provider=provider)
    first = make_binding()
    second = make_binding(runtime_ref="runtime-2", runtime_epoch=5)

    await registry.start_all([first, second])

    first_pipeline = registry.pipeline_for(first.id)
    second_pipeline = registry.pipeline_for(second.id)
    assert isinstance(first_pipeline, AgentPipelineService)
    assert isinstance(second_pipeline, AgentPipelineService)
    assert first_pipeline.started is True
    assert second_pipeline.started is True
    assert first_pipeline.adapter.runtime_id == RUNTIME_REF
    assert first_pipeline.adapter.binding_capability_epoch == 1
    assert second_pipeline.adapter.runtime_id == "runtime-2"
    assert second_pipeline.adapter.binding_capability_epoch == 5
    await registry.stop_all()
    assert first_pipeline.started is False
    assert second_pipeline.started is False


# ---------------------------------------------------------------------------
# Tests: plan gate 6 - a shared runtime endpoint is refused fail closed.
# ---------------------------------------------------------------------------


async def test_second_binding_sharing_settings_endpoint_is_refused(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    # The default provider resolves every runtime to the same base_url +
    # directory, so a second binding must never be admitted: it would observe
    # the first binding's events on the shared global stream (plan gate 6).
    registry = make_registry(settings, repositories, hub)
    first = make_binding(runtime_ref="runtime-1")
    second = make_binding(runtime_ref="runtime-2")

    await registry.start_all([first, second])

    assert registry.pipeline_for(first.id) is not None
    assert registry.pipeline_for(second.id) is None
    assert second.id in registry.unavailable_bindings
    assert "same runtime endpoint" in registry.unavailable_bindings[second.id]
    await registry.stop_all()


async def test_injected_provider_sharing_one_endpoint_is_refused(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    # The guard is not specific to the settings default: any provider that
    # maps two different bindings onto one (base_url, directory) pair is
    # refused, because directory isolation is the two-binding boundary.
    def provider(runtime_ref: RuntimeRef) -> tuple[str, str]:
        return ("http://shared", "/workspace")

    registry = make_registry(settings, repositories, hub, endpoint_provider=provider)
    first = make_binding(runtime_ref="runtime-1")
    second = make_binding(runtime_ref="runtime-2", runtime_epoch=2)

    await registry.start_all([first, second])

    assert registry.pipeline_for(first.id) is not None
    assert registry.pipeline_for(second.id) is None
    assert second.id in registry.unavailable_bindings
    assert "same runtime endpoint" in registry.unavailable_bindings[second.id]
    await registry.stop_all()


async def test_two_bindings_on_distinct_endpoints_do_not_conflict(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    # Two containers that happen to share a directory name are isolated by
    # their base_url: only the full (base_url, directory) pair is guarded.
    def provider(runtime_ref: RuntimeRef) -> tuple[str, str]:
        return (f"http://endpoint-{runtime_ref}", "/workspace")

    registry = make_registry(settings, repositories, hub, endpoint_provider=provider)
    first = make_binding(runtime_ref="runtime-1")
    second = make_binding(runtime_ref="runtime-2", runtime_epoch=2)

    await registry.start_all([first, second])

    assert registry.pipeline_for(first.id) is not None
    assert registry.pipeline_for(second.id) is not None
    await registry.stop_all()


async def test_same_binding_rebuild_is_not_a_conflict(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(settings, repositories, hub, adapter_factory=factory)
    binding = make_binding()

    await registry.build_pipeline(binding)
    await registry.build_pipeline(binding)  # same binding: no endpoint conflict

    assert registry.pipeline_for(binding.id) is not None
    await registry.stop_all()  # closes the currently mapped (second) adapter
    # The superseded first adapter is no longer registry-owned; the test
    # closes it explicitly so no fake client leaks.
    await created[0].close()
    assert all(adapter.closed for adapter in created)


# ---------------------------------------------------------------------------
# Tests: supervisor register attestation (fail closed).
# ---------------------------------------------------------------------------


async def test_build_pipeline_drives_supervisor_register_attestation(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    supervisor = make_supervisor(ready=True, epoch=2)
    registry = make_registry(settings, repositories, hub, supervisor=supervisor)
    binding = make_binding(runtime_epoch=2)

    pipeline = await registry.build_pipeline(binding)

    assert registry.pipeline_for(binding.id) is pipeline
    # The supervisor now attests the runtime with the binding's identity.
    assert supervisor.accept_activation(RuntimeRef(RUNTIME_REF), 2) is True
    assert supervisor.accept_tool_call(RuntimeRef(RUNTIME_REF), 2) is True
    await registry.stop_all()


async def test_not_ready_runtime_is_rejected_fail_closed(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    supervisor = make_supervisor(ready=False)
    registry = make_registry(settings, repositories, hub, supervisor=supervisor)
    binding = make_binding()

    with pytest.raises(RuntimeNotReadyError):
        await registry.build_pipeline(binding)

    assert registry.pipeline_for(binding.id) is None


async def test_epoch_mismatch_is_rejected_fail_closed(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    supervisor = make_supervisor(epoch=2)
    registry = make_registry(settings, repositories, hub, supervisor=supervisor)
    binding = make_binding(runtime_epoch=1)

    with pytest.raises(RuntimeNotReadyError):
        await registry.build_pipeline(binding)

    assert registry.pipeline_for(binding.id) is None
    assert binding.id not in registry.unavailable_bindings  # recorded by start_all


async def test_unknown_runtime_is_rejected_fail_closed(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    client = FakeRuntimeClient()
    await client.cleanup(RuntimeRef(RUNTIME_REF))
    supervisor = SupervisorConnector(
        client,
        lambda capability_ref, epoch: f"secret-{epoch}",
        health_poll_delay_seconds=0.0,
    )
    registry = make_registry(settings, repositories, hub, supervisor=supervisor)

    with pytest.raises(RuntimeNotReadyError):
        await registry.build_pipeline(make_binding())


async def test_start_all_records_supervisor_rejection_per_binding(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    supervisor = make_supervisor(ready=False)
    registry = make_registry(settings, repositories, hub, supervisor=supervisor)
    broken = make_binding()

    await registry.start_all([broken])

    assert registry.pipeline_for(broken.id) is None
    assert broken.id in registry.unavailable_bindings
    assert "attestation failed" in registry.unavailable_bindings[broken.id]
    await registry.stop_all()


async def test_post_attestation_activation_rejection_closes_adapter(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    class RejectActivationSupervisor(SupervisorConnector):
        """Attests on register but keeps the activation gate closed."""

        def __init__(self) -> None:
            super().__init__(
                FakeRuntimeClient(),
                lambda capability_ref, epoch: f"secret-{epoch}",
                health_poll_delay_seconds=0.0,
            )

        def accept_activation(self, runtime_ref: RuntimeRef, epoch: int) -> bool:
            del runtime_ref, epoch
            return False

    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(
        settings,
        repositories,
        hub,
        supervisor=RejectActivationSupervisor(),
        adapter_factory=factory,
    )
    binding = make_binding()

    with pytest.raises(RuntimeNotReadyError):
        await registry.build_pipeline(binding)

    # The attestation succeeded, the adapter was built, and the rejection
    # closed it (no leaked HTTP client) without mapping the binding.
    assert len(created) == 1
    assert created[0].closed is True
    assert registry.pipeline_for(binding.id) is None


async def test_supervisor_none_skips_gate(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    registry = make_registry(settings, repositories, hub)
    binding = make_binding()

    pipeline = await registry.build_pipeline(binding)

    assert registry.pipeline_for(binding.id) is pipeline
    await registry.stop_all()


# ---------------------------------------------------------------------------
# Tests: fail-closed bindings without a runtime.
# ---------------------------------------------------------------------------


async def test_binding_without_runtime_ref_fails_closed(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    registry = make_registry(settings, repositories, hub)

    with pytest.raises(RuntimeNotReadyError):
        await registry.build_pipeline(make_binding(runtime_ref=None, runtime_epoch=None))


async def test_binding_without_runtime_epoch_fails_closed(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    registry = make_registry(settings, repositories, hub)

    with pytest.raises(RuntimeNotReadyError):
        await registry.build_pipeline(make_binding(runtime_epoch=None))


async def test_binding_without_capability_ref_fails_closed(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(settings, repositories, hub, adapter_factory=factory)

    with pytest.raises(RuntimeNotReadyError):
        await registry.build_pipeline(make_binding(capability_ref=None))

    # The capability guard fires before any adapter is allocated.
    assert created == []


async def test_start_all_keeps_runtimeless_binding_disabled(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    registry = make_registry(settings, repositories, hub)
    ok = make_binding()
    broken = make_binding(runtime_ref=None, runtime_epoch=None)

    await registry.start_all([ok, broken])

    assert registry.pipeline_for(ok.id) is not None
    assert registry.pipeline_for(broken.id) is None
    assert broken.id in registry.unavailable_bindings
    assert "runtime_ref" in registry.unavailable_bindings[broken.id]
    await registry.stop_all()


# ---------------------------------------------------------------------------
# Tests: pipeline/adapter lifecycle.
# ---------------------------------------------------------------------------


async def test_stop_all_stops_pipelines_and_closes_every_adapter(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    def provider(runtime_ref: RuntimeRef) -> tuple[str, str]:
        return (f"http://endpoint/{runtime_ref}", f"/workspaces/{runtime_ref}")

    registry = make_registry(
        settings, repositories, hub, endpoint_provider=provider, adapter_factory=factory
    )
    await registry.start_all([make_binding(), make_binding(runtime_ref="runtime-2")])
    assert len(created) == 2
    assert all(not adapter.closed for adapter in created)

    await registry.stop_all()

    assert all(adapter.closed for adapter in created)
    assert registry.pipeline_for(uuid4()) is None


async def test_stop_binding_only_stops_the_selected_pipeline(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    def provider(runtime_ref: RuntimeRef) -> tuple[str, str]:
        return (f"http://endpoint/{runtime_ref}", f"/workspaces/{runtime_ref}")

    registry = make_registry(
        settings,
        repositories,
        hub,
        endpoint_provider=provider,
        adapter_factory=factory,
    )
    first = make_binding()
    second = make_binding(runtime_ref="runtime-2")
    await registry.start_all([first, second])

    assert await registry.stop_binding(first.id) is True
    assert created[0].closed is True
    assert created[1].closed is False
    assert registry.pipeline_for(first.id) is None
    assert registry.pipeline_for(second.id) is not None
    assert await registry.stop_binding(uuid4()) is False

    await registry.stop_all()
    assert created[1].closed is True


async def test_stop_bindings_unmaps_all_and_continues_after_one_shutdown_failure(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    created: list[FakeAdapter] = []

    class FailingCloseAdapter(FakeAdapter):
        async def close(self) -> None:
            self.closed = True
            raise RuntimeError("shutdown-secret-placeholder")

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter: FakeAdapter
        if not created:
            adapter = FailingCloseAdapter(**kwargs)
        else:
            adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    def provider(runtime_ref: RuntimeRef) -> tuple[str, str]:
        return (f"http://endpoint/{runtime_ref}", f"/workspaces/{runtime_ref}")

    registry = make_registry(
        settings,
        repositories,
        hub,
        endpoint_provider=provider,
        adapter_factory=factory,
    )
    first = make_binding()
    second = make_binding(runtime_ref="runtime-2")
    await registry.start_all([first, second])
    registry.unavailable_bindings[first.id] = "stale"
    registry.unavailable_bindings[second.id] = "stale"

    with pytest.raises(RuntimeShutdownError) as captured:
        await registry.stop_bindings((first.id, second.id))

    assert captured.value.failure_count == 1
    assert "shutdown-secret-placeholder" not in str(captured.value)
    assert registry.pipeline_for(first.id) is None
    assert registry.pipeline_for(second.id) is None
    assert first.id not in registry.unavailable_bindings
    assert second.id not in registry.unavailable_bindings
    assert created[0].closed is True
    assert created[1].closed is True


async def test_stop_all_continues_after_one_shutdown_failure(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    created: list[FakeAdapter] = []

    class FailingCloseAdapter(FakeAdapter):
        async def close(self) -> None:
            self.closed = True
            raise RuntimeError("shutdown-secret-placeholder")

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter: FakeAdapter
        if not created:
            adapter = FailingCloseAdapter(**kwargs)
        else:
            adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    def provider(runtime_ref: RuntimeRef) -> tuple[str, str]:
        return (f"http://endpoint/{runtime_ref}", f"/workspaces/{runtime_ref}")

    registry = make_registry(
        settings,
        repositories,
        hub,
        endpoint_provider=provider,
        adapter_factory=factory,
    )
    first = make_binding()
    second = make_binding(runtime_ref="runtime-2")
    await registry.start_all([first, second])

    with pytest.raises(RuntimeShutdownError) as captured:
        await registry.stop_all()

    assert captured.value.failure_count == 1
    assert "shutdown-secret-placeholder" not in str(captured.value)
    assert registry.pipeline_for(first.id) is None
    assert registry.pipeline_for(second.id) is None
    assert created[0].closed is True
    assert created[1].closed is True


async def test_fake_adapter_receives_expected_constructor_kwargs(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    received: dict[str, Any] = {}

    def factory(**kwargs: Any) -> FakeAdapter:
        received.update(kwargs)
        return FakeAdapter(**kwargs)

    registry = make_registry(settings, repositories, hub, adapter_factory=factory)
    binding = make_binding(runtime_ref=RUNTIME_REF, runtime_epoch=7)

    await registry.build_pipeline(binding)

    assert received["base_url"] == settings.agent_opencode_base_url
    assert received["directory"] == settings.agent_opencode_directory
    assert received["backend_version"] == PINNED_OPENCODE_BACKEND_VERSION
    assert received["provider_id"] == "deepseek"
    assert received["model_id"] == "deepseek-v4-flash"
    assert received["runtime_id"] == RUNTIME_REF
    assert received["binding_capability_epoch"] == 7
    await registry.stop_all()


async def test_configured_basic_auth_is_forwarded_to_adapter_factory(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    received: dict[str, Any] = {}

    def factory(**kwargs: Any) -> FakeAdapter:
        received.update(kwargs)
        return FakeAdapter(**kwargs)

    configured = settings.model_copy(
        update={
            "agent_opencode_username": "termflow",
            "agent_opencode_password": SecretStr("secret"),
        }
    )
    registry = make_registry(configured, repositories, hub, adapter_factory=factory)
    await registry.build_pipeline(make_binding())

    assert received["username"] == "termflow"
    assert received["password"] == "secret"
    await registry.stop_all()


async def test_supervisor_register_receives_binding_identity(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    supervisor = make_supervisor(epoch=1)
    registry = make_registry(settings, repositories, hub, supervisor=supervisor)
    binding = make_binding(runtime_epoch=1, capability_ref=CAPABILITY_REF)

    await registry.build_pipeline(binding)

    # The connector attested the runtime under the binding's own identity
    # (register is the one-binding-per-runtime enforcement point).
    assert supervisor.accept_activation(RuntimeRef(RUNTIME_REF), 1) is True
    await registry.stop_all()


# ---------------------------------------------------------------------------
# Tests: atomic candidate construction/start/publication (v0.2.0 Task 7).
# ---------------------------------------------------------------------------


async def test_candidate_is_not_visible_until_pipeline_started(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    registry = make_registry(settings, repositories, hub)
    binding = make_binding()

    candidate = await registry.build_candidate(binding)

    assert registry.pipeline_for(binding.id) is None
    assert candidate.pipeline.started is False

    await registry.start_candidate(candidate)
    assert registry.pipeline_for(binding.id) is None

    await registry.publish_started(binding.id, candidate)
    assert registry.pipeline_for(binding.id) is candidate.pipeline
    await registry.stop_all()


async def test_start_failure_closes_candidate_and_keeps_old_mapping(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(settings, repositories, hub, adapter_factory=factory)
    binding = make_binding()
    await registry.start_all([binding])
    old_pipeline = registry.pipeline_for(binding.id)
    assert old_pipeline is not None

    candidate = await registry.build_candidate(binding)

    async def fail_start() -> None:
        raise RuntimeError("candidate-start-failed")

    candidate.pipeline.start = fail_start  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="candidate-start-failed"):
        await registry.start_candidate(candidate)

    assert registry.pipeline_for(binding.id) is old_pipeline
    assert created[-1].closed is True
    await registry.stop_all()


async def test_same_binding_replace_stops_old_runtime_after_publish(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(settings, repositories, hub, adapter_factory=factory)
    binding = make_binding()
    await registry.start_all([binding])
    old_pipeline = registry.pipeline_for(binding.id)
    assert old_pipeline is not None

    old_adapter = created[0]
    candidate = await registry.build_candidate(binding)
    await candidate.pipeline.start()

    observed_mapping_during_old_close: list[object | None] = []
    original_close = old_adapter.close

    async def close_old() -> None:
        observed_mapping_during_old_close.append(registry.pipeline_for(binding.id))
        await original_close()

    old_adapter.close = close_old  # type: ignore[method-assign]
    await registry.publish_started(binding.id, candidate)

    assert registry.pipeline_for(binding.id) is candidate.pipeline
    assert observed_mapping_during_old_close == [candidate.pipeline]
    assert old_adapter.closed is True
    await registry.stop_all()


async def test_stop_all_closes_started_unpublished_candidate(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(settings, repositories, hub, adapter_factory=factory)
    binding = make_binding()
    candidate = await registry.build_candidate(binding)
    await registry.start_candidate(candidate)

    assert registry.pipeline_for(binding.id) is None
    assert created[0].closed is False
    await registry.stop_all()

    assert created[0].closed is True


async def test_publish_failure_discards_and_closes_candidate(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    created: list[FakeAdapter] = []

    def factory(**kwargs: Any) -> FakeAdapter:
        adapter = FakeAdapter(**kwargs)
        created.append(adapter)
        return adapter

    registry = make_registry(settings, repositories, hub, adapter_factory=factory)
    binding = make_binding()
    candidate = await registry.build_candidate(binding)

    with pytest.raises(RuntimeError, match="must be started"):
        await registry.publish_started(binding.id, candidate)

    assert created[0].closed is True
    assert registry.pipeline_for(binding.id) is None
    await registry.stop_all()


async def test_duplicate_publish_does_not_stop_already_live_candidate(
    settings: Settings, repositories: RepositoryBundle, hub: AgentStreamHub
) -> None:
    registry = make_registry(settings, repositories, hub)
    binding = make_binding()
    candidate = await registry.build_candidate(binding)
    await registry.start_candidate(candidate)

    results = await asyncio.gather(
        registry.publish_started(binding.id, candidate),
        registry.publish_started(binding.id, candidate),
        return_exceptions=True,
    )

    assert sum(isinstance(result, AgentPipelineService) for result in results) == 1
    assert sum(isinstance(result, RuntimeError) for result in results) == 1
    assert registry.pipeline_for(binding.id) is candidate.pipeline
    assert candidate.pipeline.started is True
    await registry.stop_all()
