"""Registry that owns B feature plugin registration and lifecycle.

The registry preserves registration order, tracks which plugins started,
collects routes/subscriptions/migrations from enabled plugins, coordinates
app-level extension hooks (deletion lifecycle, scope resolution, lifespan
bootstrapping, expired-row purging, auth-epoch sync), and tags every collected
entry with the id of the plugin that contributed it.
"""

from __future__ import annotations

from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from termflow_control_plane.plugins.protocol import (
    BFeatureAppHooks,
    BFeatureContext,
    BFeaturePlugin,
    DeletionLifecycleRegistry,
    EventSubscription,
    InMemoryEventSubscriptionRegistry,
    InMemoryFeatureRouteRegistry,
    MigrationRevision,
    RouteEntry,
    ScopeResolver,
    StaticMigrationManifest,
)


class PluginRegistrationError(Exception):
    """Raised when a plugin cannot be registered (duplicate or invalid)."""


class PluginStartupError(Exception):
    """Aggregate startup failure naming the plugin that failed to start."""

    def __init__(self, plugin_id: str, message: str) -> None:
        super().__init__(message)
        self.plugin_id = plugin_id


class PluginShutdownError(Exception):
    """Aggregate shutdown failure carrying every plugin that failed."""

    def __init__(self, failures: list[tuple[str, Exception]]) -> None:
        self.failures: tuple[tuple[str, Exception], ...] = tuple(failures)
        names = ", ".join(plugin_id for plugin_id, _ in self.failures)
        super().__init__(f"plugins failed to shut down: {names}")


@dataclass(frozen=True, slots=True)
class _PluginRegistration:
    plugin: BFeaturePlugin
    enabled: bool


class FeatureRegistry:
    """Registration-ordered lifecycle manager for B feature plugins."""

    def __init__(self) -> None:
        self._plugins: list[_PluginRegistration] = []
        self._started: list[BFeaturePlugin] = []
        self._deletion_hooks = DeletionLifecycleRegistry()
        self._scope_resolvers: list[ScopeResolver] = []

    @property
    def deletion_hooks(self) -> DeletionLifecycleRegistry:
        return self._deletion_hooks

    def register(self, plugin: BFeaturePlugin, *, enabled: bool = True) -> None:
        if not isinstance(plugin, BFeaturePlugin):
            raise PluginRegistrationError(f"plugin does not satisfy BFeaturePlugin: {plugin!r}")
        for registered in self._plugins:
            if registered.plugin is plugin:
                raise PluginRegistrationError(
                    f"duplicate plugin id: plugin {plugin.id!r} is already registered"
                )
            if registered.plugin.id == plugin.id and registered.plugin.version == plugin.version:
                raise PluginRegistrationError(
                    f"duplicate plugin (id, version): {plugin.id!r} "
                    f"version {plugin.version!r} is already registered"
                )
        self._plugins.append(_PluginRegistration(plugin=plugin, enabled=enabled))

    def mount_app(self, app: Any) -> None:
        """Attach plugin HTTP/ASGI routes, auth scopes, and deletion hooks."""
        for registered in self._plugins:
            plugin = registered.plugin
            if isinstance(plugin, BFeatureAppHooks):
                plugin.mount_app(app, enabled=registered.enabled)
                self._scope_resolvers.extend(plugin.register_scope_resolvers())
                if registered.enabled:
                    plugin.register_deletion_hooks(self._deletion_hooks)

    def resolve_required_scope(self, path: str, method: str) -> str | None:
        """Resolve a plugin-owned API route's required OAuth/CLI scope."""
        for resolver in self._scope_resolvers:
            scope = resolver(path, method)
            if scope is not None:
                return scope
        return None

    async def prepare_lifespan(
        self,
        app: Any,
        *,
        schema_ready: bool,
        schema_reason: str | None,
    ) -> None:
        """Let enabled plugins assemble lifespan-scoped runtime dependencies."""
        for registered in self._plugins:
            if not registered.enabled:
                continue
            plugin = registered.plugin
            if isinstance(plugin, BFeatureAppHooks):
                await plugin.prepare_lifespan(
                    app,
                    schema_ready=schema_ready,
                    schema_reason=schema_reason,
                )

    async def enter_lifespan(self, stack: AsyncExitStack, app: Any) -> None:
        """Enter any async sub-lifespans owned by enabled plugins."""
        for registered in self._plugins:
            if not registered.enabled:
                continue
            plugin = registered.plugin
            if isinstance(plugin, BFeatureAppHooks):
                await plugin.enter_lifespan(stack, app)

    async def purge_expired(self, *, now: datetime) -> dict[str, int]:
        """Run startup retention/expiry sweeps for every enabled plugin."""
        counts: dict[str, int] = {}
        for registered in self._plugins:
            if not registered.enabled:
                continue
            plugin = registered.plugin
            if isinstance(plugin, BFeatureAppHooks):
                counts.update(await plugin.purge_expired(now=now))
        return counts

    async def synchronize_auth_epoch(self, epoch: int) -> None:
        """Propagate authentication epoch advances to every registered plugin."""
        for registered in self._plugins:
            plugin = registered.plugin
            if isinstance(plugin, BFeatureAppHooks):
                await plugin.synchronize_auth_epoch(epoch)

    async def startup(self, context: BFeatureContext) -> None:
        for registered in self._plugins:
            if not registered.enabled:
                continue
            try:
                registered.plugin.register_services(context)
                await registered.plugin.startup(context)
            except Exception as exc:
                raise PluginStartupError(
                    registered.plugin.id,
                    f"plugin {registered.plugin.id!r} failed during startup: {exc}",
                ) from exc
            self._started.append(registered.plugin)

    async def shutdown(self) -> None:
        failures: list[tuple[str, Exception]] = []
        for plugin in reversed(self._started):
            try:
                await plugin.shutdown()
            except Exception as exc:
                failures.append((plugin.id, exc))
        self._started.clear()
        if failures:
            raise PluginShutdownError(failures)

    @property
    def routes(self) -> tuple[RouteEntry, ...]:
        collected: list[RouteEntry] = []
        for registered in self._plugins:
            if not registered.enabled:
                continue
            routes = InMemoryFeatureRouteRegistry()
            registered.plugin.register_routes(routes)
            for entry in routes.routes():
                collected.append(replace(entry, owner=registered.plugin.id))
        return tuple(collected)

    @property
    def subscriptions(self) -> tuple[EventSubscription, ...]:
        collected: list[EventSubscription] = []
        for registered in self._plugins:
            if not registered.enabled:
                continue
            subscriptions = InMemoryEventSubscriptionRegistry()
            registered.plugin.register_event_handlers(subscriptions)
            for entry in subscriptions.subscriptions():
                collected.append(replace(entry, owner=registered.plugin.id))
        return tuple(collected)

    @property
    def migrations(self) -> tuple[MigrationRevision, ...]:
        collected: list[MigrationRevision] = []
        for registered in self._plugins:
            if not registered.enabled:
                continue
            manifest = StaticMigrationManifest()
            registered.plugin.register_migrations(manifest)
            for revision in manifest.revisions():
                collected.append(replace(revision, owner=registered.plugin.id))
        return tuple(collected)
