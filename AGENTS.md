# TermFlow — Coding Agent Guide

User docs live in [README.md](README.md) and [README_CN.md](README_CN.md); living design contracts live under [docs/](docs/).

## 1. Architecture & Core-Plugin Boundary

Read [docs/architecture.md](docs/architecture.md), [docs/protocol.md](docs/protocol.md), and [docs/agent-broker.md](docs/agent-broker.md) before changing cross-layer behavior.

- **Computer A (`apps/node`)**: Authoritative local `tmux` daemon connecting outbound to B via WebSocket/WSS. Disconnects or client closes must never terminate `tmux` sessions.
- **Control Plane B (`apps/control-plane`)**: Core FastAPI relay, auth, device enrollment, and terminal routing (`termflow_control_plane/`).
- **Agent Broker Plugin (`apps/control-plane/src/termflow_control_plane/plugins/agent_broker/`)**: First-party `BFeaturePlugin` owning Agent ORM tables, repositories, settings (`AgentBrokerSettings`), HTTP/SSE/MCP routers, durable deletion hooks (`DeletionLifecycleRegistry`), and the `AgentRuntimeBackend` protocol (with `OpenCodeRuntimeBackend` isolated inside the plugin).
- **Clients (`packages/client-{contracts,core,ui}`, `apps/clients/{web,tauri}`)**: Pure TypeScript `client-core`, shared Vue UI, browser host, and native Tauri host.

**Hard architectural invariants (machine-checked by `tests/test_architecture_boundaries.py`):**
- Core modules under `termflow_control_plane/` (outside `plugins/agent_broker/`) must NEVER statically or dynamically import `plugins.agent_broker` or `mcp`, and must NEVER hardcode `opencode`.
- Core resource deletes (`api/computers.py`, `api/terms.py`) notify plugins solely via `FeatureRegistry.deletion_hooks`; scope resolution delegates via `FeatureRegistry.resolve_required_scope`.
- Never commit secrets (`TERMFLOW_ADMIN_TOKEN`, TOTP keys, SSH keys), host machine paths, mirror registry URLs in `uv.lock`/`package-lock.json`, or local `tmux` sockets.

## 2. Contract & Workspace Rules

- Python uses one root `uv` workspace (`packages/protocol`, `apps/control-plane`, `apps/node`); always pass `--frozen` to `uv sync` / `uv run` in verification scripts and keep `uv.lock` on public PyPI.
- Clients use one root `npm` workspace (Node `22.x`, `npm@10.9.8`).
- Any change to `packages/protocol` or public Pydantic API models requires regenerating and verifying TypeScript contracts:
  - `npm run contracts:generate`
  - `npm run contracts:check`

## 3. Verification Commands

```bash
# Sync workspaces
uv sync --frozen --all-packages
npm ci

# Architecture & host-path boundary guard
uv run --frozen --all-packages python -m pytest -q tests/test_architecture_boundaries.py

# Backend tests, lint, format, strict typecheck
uv run --frozen --all-packages python -m pytest -q
uv run --frozen --all-packages ruff check .
uv run --frozen --all-packages ruff format --check .
uv run --frozen --all-packages mypy packages/protocol/src apps/control-plane/src apps/node/src

# Client contracts, tests, typecheck, build
npm run contracts:check
npm run test:run
npm run typecheck
npm run build --workspaces --if-present

# Full release-grade local gate (requires Node 22.x + Docker)
./scripts/verify.sh
```

## 4. Pre-Commit Checklist

- [ ] `tests/test_architecture_boundaries.py` passes (0 core-plugin leaks, 0 host paths).
- [ ] `npm run contracts:check`, backend `pytest`/`ruff`/`mypy`, and client tests/build are green.
- [ ] `docs/operations.md` / `docs/architecture.md` / `docs/agent-broker.md` updated if public behavior changed.
