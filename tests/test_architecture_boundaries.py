"""Architectural boundary and repository hygiene guards.

Enforces three machine-checked invariants:
1. Control-plane core modules never statically or dynamically import
   ``plugins.agent_broker`` or MCP packages, and never hardcode ``opencode``.
2. ``agent_parts.py`` delegates runtime calls through ``AgentRuntimeBackend``
   rather than making direct OpenCode HTTP calls.
3. No git-tracked file leaks developer machine home paths.
"""

from __future__ import annotations

import ast
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTROL_PLANE_PKG = ROOT / "apps" / "control-plane" / "src" / "termflow_control_plane"
AGENT_BROKER_ROOT = CONTROL_PLANE_PKG / "plugins" / "agent_broker"
MIGRATIONS_ROOT = CONTROL_PLANE_PKG / "persistence" / "migrations"


@dataclass(frozen=True, slots=True)
class ImportReference:
    module: str
    lineno: int


def _resolve_relative_import(
    current_module: str,
    *,
    is_package_init: bool,
    level: int,
    module: str | None,
) -> str:
    parts = current_module.split(".")
    base = parts if is_package_init else parts[:-1]
    ascend = level - 1
    if ascend > len(base):
        return module or ""
    prefix = base[: len(base) - ascend] if ascend else base
    if module:
        return ".".join([*prefix, *module.split(".")])
    return ".".join(prefix)


def _extract_string_arg(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Add)
        and (left := _extract_string_arg(node.left)) is not None
        and (right := _extract_string_arg(node.right)) is not None
    ):
        return left + right
    return None


def scan_module_imports(
    source: str,
    *,
    current_module: str,
    is_package_init: bool = False,
) -> list[ImportReference]:
    """Return every static, relative, and dynamic import target in ``source``."""
    tree = ast.parse(source)
    refs: list[ImportReference] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                refs.append(ImportReference(module=alias.name, lineno=node.lineno))
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                resolved = _resolve_relative_import(
                    current_module,
                    is_package_init=is_package_init,
                    level=node.level,
                    module=node.module,
                )
                if resolved:
                    refs.append(ImportReference(module=resolved, lineno=node.lineno))
                for alias in node.names:
                    if alias.name != "*":
                        target = f"{resolved}.{alias.name}" if resolved else alias.name
                        refs.append(ImportReference(module=target, lineno=node.lineno))
            elif node.module:
                refs.append(ImportReference(module=node.module, lineno=node.lineno))
                for alias in node.names:
                    if alias.name != "*":
                        refs.append(
                            ImportReference(
                                module=f"{node.module}.{alias.name}",
                                lineno=node.lineno,
                            )
                        )
        elif isinstance(node, ast.Call):
            callee = node.func
            is_dynamic_import = (isinstance(callee, ast.Name) and callee.id == "__import__") or (
                isinstance(callee, ast.Attribute) and callee.attr == "import_module"
            )
            if is_dynamic_import and node.args:
                target = _extract_string_arg(node.args[0])
                if target is not None:
                    refs.append(ImportReference(module=target, lineno=node.lineno))
    return refs


def _matches_prefix(module: str, forbidden_prefix: str) -> bool:
    return module == forbidden_prefix or module.startswith(f"{forbidden_prefix}.")


def _module_name_for(path: Path) -> tuple[str, bool]:
    rel = path.relative_to(CONTROL_PLANE_PKG.parent)
    if rel.name == "__init__.py":
        return ".".join(rel.parts[:-1]), True
    return ".".join(rel.with_suffix("").parts), False


def _iter_core_python_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(CONTROL_PLANE_PKG.rglob("*.py")):
        if AGENT_BROKER_ROOT in path.parents or MIGRATIONS_ROOT in path.parents:
            continue
        files.append(path)
    return files


def test_import_scanner_detects_static_relative_and_dynamic_imports() -> None:
    """Self-test ensuring AST boundary checks cannot be bypassed by import style."""
    sample = """
import termflow_control_plane.plugins.agent_broker.plugin
from ..plugins.agent_broker import cleanup
from . import agent_broker
import importlib
importlib.import_module("termflow_control_plane.plugins." + "agent_broker")
__import__("mcp.server")
"""
    refs = scan_module_imports(
        sample,
        current_module="termflow_control_plane.plugins.registry",
        is_package_init=False,
    )
    targets = {ref.module for ref in refs}
    assert "termflow_control_plane.plugins.agent_broker.plugin" in targets
    assert "termflow_control_plane.plugins.agent_broker" in targets
    assert "termflow_control_plane.plugins.agent_broker.cleanup" in targets
    assert "mcp.server" in targets


def test_core_never_imports_agent_broker_or_mcp() -> None:
    """Control-plane core must never import concrete plugins or MCP SDK packages."""
    forbidden_prefixes = (
        "termflow_control_plane.plugins.agent_broker",
        "mcp",
        "mcp_types",
    )
    violations: list[str] = []
    for path in _iter_core_python_files():
        module_name, is_init = _module_name_for(path)
        for ref in scan_module_imports(
            path.read_text(encoding="utf-8"),
            current_module=module_name,
            is_package_init=is_init,
        ):
            if any(_matches_prefix(ref.module, prefix) for prefix in forbidden_prefixes):
                rel = path.relative_to(ROOT).as_posix()
                violations.append(f"{rel}:{ref.lineno} imports forbidden module {ref.module!r}")
    assert violations == [], "Core-to-plugin import violations:\n" + "\n".join(violations)


def test_core_contains_no_hardcoded_opencode_references() -> None:
    """Control-plane core must stay runtime-agnostic with zero OpenCode references."""
    violations: list[str] = []
    for path in _iter_core_python_files():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if "opencode" in line.lower():
                rel = path.relative_to(ROOT).as_posix()
                violations.append(f"{rel}:{lineno}: {line.strip()}")
    assert violations == [], "Hardcoded runtime reference in core:\n" + "\n".join(violations)


def test_core_has_no_agent_api_or_contract_modules() -> None:
    """Agent HTTP routers and contracts must live inside plugins/agent_broker."""
    core_agent_apis = sorted((CONTROL_PLANE_PKG / "api").glob("agent_*.py"))
    assert core_agent_apis == []
    assert not (CONTROL_PLANE_PKG / "agent_contracts.py").exists()


def test_agent_parts_endpoint_delegates_via_runtime_backend() -> None:
    """agent_parts must use AgentRuntimeBackend rather than direct OpenCode HTTP calls."""
    parts_path = AGENT_BROKER_ROOT / "api" / "agent_parts.py"
    source = parts_path.read_text(encoding="utf-8")
    module_name, is_init = _module_name_for(parts_path)
    refs = scan_module_imports(source, current_module=module_name, is_package_init=is_init)
    assert not any(_matches_prefix(ref.module, "httpx") for ref in refs)
    assert "opencode" not in source.lower()


def test_tracked_files_contain_no_host_path_leaks() -> None:
    """No git-tracked text file may contain developer-machine home paths."""
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
    ).split(b"\x00")

    # Assemble forbidden prefixes dynamically so raw grep over the repo stays clean.
    forbidden_markers = (
        "/" + "home" + "/mcocdaa",
        "/" + "Users" + "/",
        "C:" + "\\" + "Users" + "\\",
        "C:" + "/" + "Users" + "/",
    )
    leaks: list[str] = []
    for raw_rel in tracked:
        if not raw_rel:
            continue
        rel = raw_rel.decode("utf-8")
        full = ROOT / rel
        if not full.is_file() or full.is_symlink():
            continue
        data = full.read_bytes()
        if b"\x00" in data[:8192]:
            continue
        text = data.decode("utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for marker in forbidden_markers:
                if marker in line:
                    leaks.append(f"{rel}:{lineno}: matched {marker!r}")
    assert leaks == [], "Host-path leaks detected in tracked files:\n" + "\n".join(leaks)


def test_ci_and_verify_script_enforce_architecture_boundaries() -> None:
    """Both local verification and GitHub CI must execute the boundary test suite."""
    verify_script = (ROOT / "scripts" / "verify.sh").read_text(encoding="utf-8")
    ci_workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "tests/test_architecture_boundaries.py" in verify_script
    assert "tests/test_architecture_boundaries.py" in ci_workflow
