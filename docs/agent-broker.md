# Agent Broker Architecture & Contracts

> Status: active | Authority: mixed (Part I user-approved; Part II ai-derived)

## Part I: User Design

*Persistent owner intent (`Authority: user-approved`). Never silently overwrite, dilute, or drop these architectural boundaries.*

- **First-party isolated plugin**: Agent Broker lives strictly inside `plugins/agent_broker/` behind `BFeaturePlugin`; Control Plane core operates standalone without it and never imports `plugins.agent_broker`, `mcp`, or concrete runtime adapters.
- **Sole human authorization authority**: Control Plane B owns all terminal write authorization, fresh-auth checks, and provider disclosure policy (`no_training=true` fail-closed); agent runtimes may only propose scoped MCP tool calls and never touch Node A `tmux` sockets directly.
- **No auto-retry on uncertain writes & durable deletion**: Uncertain Node A write outcomes settle to `unknown` without automatic retry, and parent resource deletes propagate through `DeletionLifecycleRegistry` with receipt-verified cleanup tombstones (`202 Accepted` until confirmed).

## Part II: AI-Derived Implementation

*Replaceable implementation layer (`Authority: ai-derived`) serving Part I.*

The Agent Broker is a trusted, first-party Control Plane feature plugin (`plugins/agent_broker/`) registered through `BFeaturePlugin`. Control Plane core owns terminal relay, identity, TOTP/OAuth authentication, and computer/term lifecycle; it never imports `plugins.agent_broker` or any concrete agent runtime.

### Plugin Boundary & Runtime Abstraction

- **Unidirectional dependency**: `plugins/agent_broker/` owns its configuration (`AgentBrokerSettings`), SQLAlchemy ORM tables (`plugins/agent_broker/persistence/models.py`), domain repositories (`AgentRepositoryBundle`), REST/SSE/MCP routes (`plugins/agent_broker/api/`), and lifecycle orchestration (`AgentBrokerPlugin`). Core communicates with plugins exclusively through `BFeaturePlugin`, `FeatureRegistry`, `DeletionLifecycleRegistry`, and auth-epoch synchronization hooks.
- **Standalone core operation**: Control Plane B starts and operates without the Agent Broker enabled (`TERMFLOW_AGENT_BROKER_ENABLED=false`) or installed. When enabled, `/api/v1/agent/capabilities` reports `starting | ready | degraded | disabled` without requiring authentication so clients hide or show Agent UI explicitly instead of guessing from `404` responses.
- **Runtime backend protocol (`AgentRuntimeBackend`)**: Runtime-specific transport, Basic-Auth health/MCP probes, session-part inspection (`/api/v1/agent/conversations/{id}/parts`), MCP allowlist drift verification, and `AgentBackend` adapter construction sit behind `AgentRuntimeBackend`. `OpenCodeRuntimeBackend` is the reference concrete adapter inside `plugins/agent_broker/`.
- **Single-binding runtime isolation**: Every active binding gets its own adapter and `AgentPipelineService` (`(base_url, directory)` uniqueness enforced fail-closed). Two bindings never share a runtime directory.

### Authority, Desired State, and Observed Readiness

Control Plane B remains the sole authorization authority. An agent runtime may propose terminal reads or writes over scoped MCP tools, never authorize them.

- **Canonical Profile config**: `AgentProfile.config` stores only `{"provider_id", "model_id"}`. Endpoints, regions, retention terms, `no_training` claims, and credential source names live in the server-owned `ProviderCatalog` (fail-closed unless complete and `no_training=true`).
- **Desired vs. observed state**:
  - `AgentBinding` holds administrator intent (`disabled | enabled | revoked`), server-owned runtime identity (`runtime_ref`, `runtime_epoch`, `capability_ref`), and `config_revision`.
  - `AgentRuntimeBinding` holds controller-observed readiness (`unprovisioned | reconciling | ready | not_ready | blocked | disabled`) and separate `provider_readiness` (`configured_unverified | verified | failed`).
  - `runtime_epoch` rotates only on authority invalidation (revoke, runtime replacement, capability rotation), never on an ordinary Control Plane restart.
- **Fresh authentication**: Approving writes, activating bindings, accepting provider disclosures, and mutating runtime authority require a recent strong authentication (`AdminAuthContext.is_fresh`, default 300s). Deny, disable, and revoke remain available without step-up.

### MCP Tools, Assisted Writes, and Watches

- **Observation & watches**: Scoped MCP read/watch tools run behind the fail-closed runtime-supervisor gate (`accept_tool_call(runtime_ref, runtime_epoch)`). Durable watches (`output_contains`, `output_idle`, `pane_exited`) persist cursors and enqueue idempotent `WatchTriggered` inbox items.
- **Approval-gated writes**: `termflow_pane_send_text` and `termflow_pane_send_keys` compute a deterministic `canonical_hash`, persist a single-use `ApprovalRequest`, and wait synchronously (bounded below the MCP tool timeout) for an explicit human decision. Uncertain Node A outcomes settle to `unknown` and are never auto-retried. Raw write payloads are never persisted in approval audit rows.
- **Delegated Write Grants**: Schema-reserved and disabled by default (`agent_delegated_write_grants_enabled=false`).

### Startup Fencing, Retention, and Durable Deletion

1. **Two-stage database startup**: Core migrations (`0001`–`0005`) run first; Agent migrations (`0006`+) run in a separate transaction so an Agent schema failure degrades only the Agent plugin while core terminal service remains up.
2. **Deterministic restart recovery**: Before activating watch loops or binding pipelines, `run_agent_recovery` fences stale inbox claims, marks in-flight `running` runs `unknown`, retries pending cleanup tombstones, and sweeps orphaned approvals.
3. **Data retention ceilings (`RETENTION_MATRIX`)**:
   - Final messages and durable timeline events: 30 days.
   - Streaming assembly checkpoints (`ephemeral` deltas / non-final messages): 24 hours.
   - Terminal/watch excerpts and unknown-event diagnostics: 24 hours (redacted, bounded ≤ 64 KiB; diagnostics metadata-only).
   - Approval audit metadata: 90 days (hash/redacted metadata only).
   - Confirmed cleanup tombstones: 30 days; container logs: 7 days; runtime volume follows conversation policy.
4. **Durable deletion manifests**: Deleting a Computer, Term, Profile, Binding, or Conversation cancels active runs/watches and records an `AgentCleanupJob` with per-artifact `AgentCleanupReceipt` rows (`pending | confirmed | not_applicable | dead_letter`) before cascading parent rows. Core Computer/Term deletion triggers this through `DeletionLifecycleRegistry` without importing the plugin. A deletion returns `202 Accepted` (`deletion_pending`) until every required receipt is confirmed or explicitly policy-`not_applicable`.
