# TermFlow — Coding Agent Guide

Remote `tmux` control plane, outbound Node daemon, optional Agent Broker plugin, and shared Web/Tauri clients. User docs live in [README.md](README.md) and [README_CN.md](README_CN.md).

## 1. Navigation & Pre-Decision Gate (Read First)

- **Decision & Doc Ledger**: [docs/README.md](docs/README.md) — **read before any design choice, contract edit, config change, or deployment/release operation** (lists all `Authority: user-approved` anchors and every active doc with read triggers).
- **Parent / Umbrella Workspace Check**: Directory-based rule loaders stop at `.git`. Before cross-repo integration, scheduling, deployment, or release work, check for a superproject or umbrella workspace `AGENTS.md` via `git rev-parse --show-superproject-working-tree` (or inspect ancestor directories).

## 2. Architecture & Non-Negotiable Invariants

- **Computer A (`apps/node`)**: Authoritative local `tmux` daemon connecting outbound to B via WebSocket/WSS. Disconnects or client closes must never terminate `tmux` sessions ([docs/architecture.md](docs/architecture.md#part-i-user-design)).
- **Control Plane B (`apps/control-plane`)**: Single-worker FastAPI relay for auth, enrollment, and stateless terminal routing (`termflow_control_plane/`). Terminal I/O and replay buffers are never persisted.
- **Agent Broker Plugin (`apps/control-plane/src/termflow_control_plane/plugins/agent_broker/`)**: First-party `BFeaturePlugin` owning Agent ORM tables, repositories, settings (`AgentBrokerSettings`), HTTP/SSE/MCP routers, durable deletion hooks (`DeletionLifecycleRegistry`), and the `AgentRuntimeBackend` protocol (`OpenCodeRuntimeBackend` isolated inside the plugin) ([docs/agent-broker.md](docs/agent-broker.md#part-i-user-design)).
- **Clients (`packages/client-{contracts,core,ui}`, `apps/clients/{web,tauri}`)**: Pure TypeScript `client-core`, shared Vue UI, browser host, and native Tauri host speaking solely public HTTP/WS/SSE ([docs/protocol.md](docs/protocol.md#part-i-user-design)).

**Machine-checked invariants (`tests/test_architecture_boundaries.py`, `scripts/check_docs_architecture.py`):**
- Core modules under `termflow_control_plane/` (outside `plugins/agent_broker/`) must NEVER statically or dynamically import `plugins.agent_broker` or `mcp`, and must NEVER hardcode `opencode`.
- Core resource deletes (`api/computers.py`, `api/terms.py`) notify plugins solely via `FeatureRegistry.deletion_hooks`; scope resolution delegates via `FeatureRegistry.resolve_required_scope`.
- Never commit secrets (`TERMFLOW_ADMIN_TOKEN`, TOTP keys, SSH keys), host machine paths, mirror registry URLs in `uv.lock`/`package-lock.json`, or local `tmux` sockets.
- Every tracked `docs/**/*.md` (excluding `docs/README.md`) must declare `Status:` and `Authority:` within its first 10 lines and appear in [docs/README.md](docs/README.md).

## 3. Contract & Workspace Rules

- Python uses one root `uv` workspace (`packages/protocol`, `apps/control-plane`, `apps/node`); always pass `--frozen` to `uv sync` / `uv run` in verification scripts and keep `uv.lock` on public PyPI.
- Clients use one root `npm` workspace (Node `22.x`, `npm@10.9.8`).
- Any change to `packages/protocol` or public Pydantic API models requires regenerating and verifying TypeScript contracts:
  - `npm run contracts:generate`
  - `npm run contracts:check`

## 4. Verification Commands

```bash
# Sync workspaces
uv sync --frozen --all-packages
npm ci

# Architecture, host-path, and documentation architecture guards
uv run --frozen --all-packages python -m pytest -q tests/test_architecture_boundaries.py
uv run --frozen --all-packages python scripts/check_docs_architecture.py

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

## 5. Pre-Commit Checklist

- [ ] `tests/test_architecture_boundaries.py` and `scripts/check_docs_architecture.py` pass.
- [ ] `npm run contracts:check`, backend `pytest`/`ruff`/`mypy`, and client tests/build are green.
- [ ] [docs/README.md](docs/README.md) and affected Layer 3 docs updated if public behavior or architecture changed.
