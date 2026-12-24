# Documentation & Decision Ledger

Single entry point for all binding user decisions and active design, contract, and operations documents in TermFlow. Read this ledger before proposing architecture changes, modifying contracts, or executing deployment and release operations.

## User-Approved Anchors (`Authority: user-approved`)

Binding decisions approved by the owner. Never override silently; surface tradeoffs and obtain explicit approval before changing any row.

| Domain | Binding Decision / Anchor | Scope | Date | Canonical Doc |
| --- | --- | --- | --- | --- |
| Node A Ownership | Computer A owns local private `tmux` servers, authoritative terminal `rows/cols`, and outbound WSS Bridges; CLI detach, client close, or B disconnect never terminates `tmux` sessions. | `apps/node` | 2026-08-01 | [architecture.md](architecture.md#part-i-user-design) |
| Control Plane B Relay | Control Plane B is a single-worker FastAPI relay storing only identity, token hashes, and non-payload audit metadata in SQLite; terminal I/O, snapshots, and replay buffers are never persisted. | `apps/control-plane` | 2026-08-01 | [architecture.md](architecture.md#part-i-user-design) |
| Core vs. Plugin Boundary | Control Plane core never statically or dynamically imports `plugins.agent_broker` or `mcp` and never hardcodes `opencode`; core notifies plugins solely through `BFeaturePlugin`, `FeatureRegistry`, and `DeletionLifecycleRegistry`, while B stays the sole human-approval authority. | `apps/control-plane` | 2026-12-14 | [agent-broker.md](agent-broker.md#part-i-user-design) |
| Protocol-to-TS Contract SSoT | `packages/protocol` and public backend Pydantic models are the single source of truth; `@termflow/client-contracts` is deterministically generated and verified (`npm run contracts:check`), and Web/Tauri clients speak only public HTTP/WS/SSE. | `packages/protocol`, `packages/client-*` | 2026-08-01 | [protocol.md](protocol.md#part-i-user-design) |
| Credentials & Native Isolation | Admin tokens never enter URLs or client persistent storage; Tauri keeps HTTP/WS transport and DPoP signing in Rust; B enforces HTTPS/WSS off loopback, strict Origin allowlists, and fail-closed runtime boundaries. | `apps/control-plane`, `apps/clients/tauri` | 2026-09-16 | [security.md](security.md#part-i-user-design) |
| Strict CI vs. CD Split | `ci.yml` runs fast deterministic code/contract/static checks only on `push`/`pull_request`; Docker image builds, Linux Node bundles, and desktop/mobile installers run strictly in manual or `v*`-tagged CD workflows. | `.github/workflows` | 2026-12-24 | [github-actions.md](github-actions.md) |

## Active Docs Routing Table

Every tracked Markdown document under `docs/` appears here with a concrete task-driven read trigger.

| Document | Status | Authority | When to Read (Trigger) |
| --- | --- | --- | --- |
| [architecture.md](architecture.md) | `active` | `mixed (Part I user-approved; Part II ai-derived)` | Before modifying A/B/C ownership, network bridges, terminal sizing semantics, or single-worker B boundaries. |
| [protocol.md](protocol.md) | `active` | `mixed (Part I user-approved; Part II ai-derived)` | Before adding or changing HTTP/WS/SSE endpoints, Bridge V1 envelopes, auth flows, or regenerating `@termflow/client-contracts`. |
| [agent-broker.md](agent-broker.md) | `active` | `mixed (Part I user-approved; Part II ai-derived)` | Before changing `plugins/agent_broker/`, `AgentRuntimeBackend`, MCP tools, write approvals, retention ceilings, or durable deletion receipts. |
| [security.md](security.md) | `active` | `mixed (Part I user-approved; Part II ai-derived)` | Before altering token/TOTP/OAuth/DPoP flows, Origin or proxy trust, WebSocket close codes, or OpenCode tool/egress boundaries. |
| [web-client.md](web-client.md) | `active` | `ai-derived` | Before changing shared Web/Tauri views, theme behavior, login/enrollment UX, or `packages/client-{contracts,core,ui}` boundaries. |
| [api-examples.md](api-examples.md) | `active` | `ai-derived` | Before scripting or manually testing authenticated HTTP/WS calls or TOTP-scoped CLI token exchange against Control Plane B. |
| [operations.md](operations.md) | `active` | `user-approved` | Before deploying, upgrading, backing up, rotating credentials, resetting TOTP, or auditing Control Plane / Node containers. |
| [github-actions.md](github-actions.md) | `active` | `user-approved` | Before editing `.github/workflows/*.yml`, running manual package builds, cutting a `v*` release tag, or verifying cosign/provenance attestations. |
| [android-release.md](android-release.md) | `active` | `user-approved` | Before provisioning Android signing secrets, building signed release APKs, or verifying upgrade continuity on physical devices. |
| [troubleshooting.md](troubleshooting.md) | `active` | `ai-derived` | Before diagnosing offline Nodes, `tmux` socket/Bridge errors, client log locations, or Release installer verification failures. |
| [runbooks/agent-broker-local.md](runbooks/agent-broker-local.md) | `active` | `user-approved` | Before provisioning, inspecting, or handing off the durable local `termflow-v020-local` B + Web C + OpenCode deployment. |
| [runbooks/agent-broker-live-model.md](runbooks/agent-broker-live-model.md) | `active` | `user-approved` | Before configuring live external model credentials, provider disclosures, or executing the manual live-model verification gate. |
| [releases/v0.2.0.md](releases/v0.2.0.md) | `active` | `ai-derived` | Before finalizing v0.2.0 release notes or checking remaining live-model/container release-readiness gates. |
