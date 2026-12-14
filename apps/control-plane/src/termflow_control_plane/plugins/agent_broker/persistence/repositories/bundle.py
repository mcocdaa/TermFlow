"""Agent Broker plugin repository bundle extending core persistence."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from termflow_control_plane.persistence.repositories.bundle import RepositoryBundle

from .cleanup import CleanupJobRepository, DiagnosticsRepository
from .conversations import (
    AgentBackendConversationRepository,
    AgentConversationRepository,
    AgentEventRepository,
    AgentMessageRepository,
    AgentRunRepository,
)
from .inbox import AgentInboxRepository, AgentToolRequestRepository
from .profiles import (
    AgentBindingRepository,
    AgentMemoryScopeRepository,
    AgentProfileRepository,
    AgentProviderDisclosureAcceptanceRepository,
    AgentSetupReceiptRepository,
)
from .runtime_bindings import AgentRuntimeBindingRepository
from .security import (
    AgentTokenRepository,
    ApprovalAuditRepository,
    ApprovalRepository,
    PanePolicyRepository,
)
from .watches import WatchDeliveryRepository, WatchRepository


class AgentRepositoryBundle(RepositoryBundle):
    """Repository bundle for Agent Broker plugin services (extends core bundle)."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        super().__init__(sessions)
        self.agent_profiles = AgentProfileRepository(sessions)
        self.agent_bindings = AgentBindingRepository(sessions)
        self.agent_setup_receipts = AgentSetupReceiptRepository(sessions)
        self.agent_memory_scopes = AgentMemoryScopeRepository(sessions)
        self.agent_conversations = AgentConversationRepository(sessions)
        self.agent_backend_conversations = AgentBackendConversationRepository(sessions)
        self.agent_provider_disclosures = AgentProviderDisclosureAcceptanceRepository(sessions)
        self.agent_runtime_bindings = AgentRuntimeBindingRepository(sessions)
        self.agent_inbox = AgentInboxRepository(sessions)
        self.agent_tool_requests = AgentToolRequestRepository(sessions)
        self.agent_runs = AgentRunRepository(sessions)
        self.agent_messages = AgentMessageRepository(sessions)
        self.agent_events = AgentEventRepository(sessions)
        self.agent_tokens = AgentTokenRepository(sessions)
        self.pane_policies = PanePolicyRepository(sessions)
        self.approvals = ApprovalRepository(sessions)
        self.approval_audit = ApprovalAuditRepository(sessions)
        self.watches = WatchRepository(sessions)
        self.agent_watch_deliveries = WatchDeliveryRepository(sessions)
        self.cleanup_jobs = CleanupJobRepository(sessions)
        self.diagnostics = DiagnosticsRepository(sessions)

    async def purge_agent_expired(self, *, now: datetime) -> dict[str, int]:
        """Purge expired Agent Broker rows according to retention contracts."""
        return {
            "agent_tokens": await self.agent_tokens.purge_expired(now=now),
            "approval_audit": await self.approval_audit.purge_expired(now=now),
            "diagnostics": await self.diagnostics.prune_expired(now=now),
            "watches": await self.watches.purge_expired(now=now),
            "agent_inbox": await self.agent_inbox.purge_terminal(now=now),
            "agent_runs": await self.agent_runs.purge_terminal(now=now),
            "agent_events": await self.agent_events.purge_expired(now=now),
            "agent_messages": await self.agent_messages.purge_expired(now=now),
            "cleanup_jobs": await self.cleanup_jobs.purge_completed(now=now),
        }

    async def purge_expired(self, *, now: datetime) -> dict[str, int]:
        """Delete both core and Agent Broker rows past their retention window."""
        counts = await self.purge_core_expired(now=now)
        counts.update(await self.purge_agent_expired(now=now))
        return counts
