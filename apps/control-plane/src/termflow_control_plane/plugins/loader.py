"""Dynamic discovery for B feature plugins and their ORM models.

Core modules discover plugins through standard Python entry points
(``termflow_control_plane.plugins``) and subpackages under
``termflow_control_plane.plugins`` exposing ``create_plugin()`` and
``register_models()``.  Core never statically imports any concrete plugin.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Callable
from importlib.metadata import entry_points
from types import ModuleType

import termflow_control_plane.plugins as plugins_pkg
from termflow_control_plane.plugins.protocol import BFeaturePlugin

PLUGIN_ENTRY_POINT_GROUP = "termflow_control_plane.plugins"


def _iter_plugin_modules() -> list[ModuleType]:
    modules: list[ModuleType] = []
    seen_names: set[str] = set()

    for ep in entry_points(group=PLUGIN_ENTRY_POINT_GROUP):
        loaded = ep.load()
        module = loaded if isinstance(loaded, ModuleType) else importlib.import_module(ep.module)
        if module.__name__ not in seen_names:
            seen_names.add(module.__name__)
            modules.append(module)

    for info in sorted(pkgutil.iter_modules(plugins_pkg.__path__), key=lambda item: item.name):
        if not info.ispkg or info.name.startswith("_"):
            continue
        module_name = f"{plugins_pkg.__name__}.{info.name}.plugin"
        if module_name in seen_names:
            continue
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name == module_name:
                continue
            raise
        seen_names.add(module.__name__)
        modules.append(module)

    return modules


def load_plugin_models() -> None:
    """Import plugin ORM model modules so SQLAlchemy ``Base.metadata`` is complete."""
    for module in _iter_plugin_modules():
        register_models = getattr(module, "register_models", None)
        if callable(register_models):
            register_models()


def discover_plugins() -> tuple[BFeaturePlugin, ...]:
    """Instantiate every discovered B feature plugin in deterministic order."""
    discovered: list[BFeaturePlugin] = []
    seen_factories: set[object] = set()

    for ep in entry_points(group=PLUGIN_ENTRY_POINT_GROUP):
        factory = ep.load()
        if callable(factory) and factory not in seen_factories:
            seen_factories.add(factory)
            plugin = factory()
            if isinstance(plugin, BFeaturePlugin):
                discovered.append(plugin)

    for module in _iter_plugin_modules():
        factory_obj: object = getattr(module, "create_plugin", None)
        if callable(factory_obj) and factory_obj not in seen_factories:
            seen_factories.add(factory_obj)
            factory_fn: Callable[[], object] = factory_obj
            plugin = factory_fn()
            if isinstance(plugin, BFeaturePlugin):
                discovered.append(plugin)

    return tuple(discovered)
