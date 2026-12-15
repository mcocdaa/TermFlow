"""Retention ceilings and shared exceptions for Agent Broker repositories."""

from __future__ import annotations

from datetime import timedelta

from termflow_control_plane.plugins.agent_broker.contracts import RETENTION_MATRIX, DataClass

#: Retention window for Agent inbox/run rows in terminal recovery states and
#: for confirmed cleanup tombstones (plan §16.1: the durable timeline and
#: confirmed tombstones are retained 30 days).
AGENT_TERMINAL_RETENTION = timedelta(days=30)

#: Retention window for approval audit metadata (spec §7 and the
#: ``APPROVAL_AUDIT_METADATA`` contract: 90 days, redacted, no raw storage).
AGENT_APPROVAL_AUDIT_RETENTION = timedelta(days=90)

#: §16.1 retention ceilings wired from the executable contract module
#: (``termflow_control_plane.plugins.agent_broker.contracts.RETENTION_MATRIX``): streaming
#: assembly checkpoints (ephemeral ``MESSAGE_DELTA`` events and non-final
#: message checkpoints) live 24 hours; final product messages and the durable
#: timeline live 30 days.  The contract allows a data class whose ceiling is
#: governed elsewhere (``retention is None``); for these two classes the
#: defaults below fall back to the §16.1 table values if the matrix is ever
#: changed to drop the explicit ceiling.


def _matrix_retention(data_class: DataClass, default: timedelta) -> timedelta:
    """A §16.1 ceiling from RETENTION_MATRIX, or ``default`` when governed
    elsewhere (``retention is None``).  An explicit zero retention is honored
    (immediate expiry), never silently replaced by the default."""
    policy = RETENTION_MATRIX[data_class].retention
    return default if policy is None else policy


AGENT_ASSEMBLY_CHECKPOINT_RETENTION = _matrix_retention(
    DataClass.ASSEMBLY_CHECKPOINTS, timedelta(hours=24)
)
AGENT_FINAL_TIMELINE_RETENTION = _matrix_retention(DataClass.FINAL_MESSAGES, timedelta(days=30))


class AgentToolRequestKeyConflict(RuntimeError):
    """The same side-effect request key was replayed with different arguments."""


class AgentProfileNameConflict(RuntimeError):
    """An Agent Profile display name is already in use."""


# Desired binding states that still occupy the one-profile/one-term slot.
# ``disabled`` remains selectable/configured (and therefore must prevent a
# duplicate binding); only terminal ``revoked`` rows are excluded.
_ACTIVE_BINDING_STATES = ("disabled", "enabled")
