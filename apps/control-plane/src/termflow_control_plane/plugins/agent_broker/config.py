"""Environment-backed settings owned by the Agent Broker feature plugin."""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from termflow_control_plane.config import normalize_web_origin

#: One ``agent_mcp_allowed_hosts`` entry: a hostname/IPv4 (or bracketed IPv6)
#: with an optional ``:port`` or ``:*`` suffix.  Mirrors the MCP SDK's
#: DNS-rebinding matcher, which does exact matches and ``host:*`` wildcards
#: (no host wildcards, no schemes).
_ALLOWED_HOST_ENTRY = re.compile(
    r"^(?P<host>[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9a-fA-F:.]+\])"
    r"(?::(?P<port>\*|[0-9]{1,5}))?$"
)


class AgentBrokerSettings(BaseSettings):
    """Plugin-owned settings loaded from ``TERMFLOW_*`` deployment variables."""

    model_config = SettingsConfigDict(
        env_prefix="TERMFLOW_",
        extra="ignore",
        hide_input_in_errors=True,
    )

    agent_broker_enabled: bool = True
    # Deployment-owned OpenCode config path feeding the startup MCP tool-allowlist
    # drift guard, plus transport bounds for the Streamable HTTP MCP endpoint.
    opencode_config_path: str | None = None
    agent_mcp_allowed_hosts: Annotated[tuple[str, ...], NoDecode] = (
        "127.0.0.1:*",
        "localhost:*",
        "[::1]:*",
    )
    agent_mcp_max_request_bytes: int = Field(default=256 * 1024, ge=1)
    # Approval flow timeouts: synchronous wait stays below the MCP tool budget.
    agent_approval_wait_timeout_seconds: float = Field(default=280.0, gt=0)
    agent_approval_ttl_seconds: float = Field(default=300.0, gt=0)
    agent_tool_timeout_seconds: float = Field(default=310.0, gt=0)
    # Delegated Write Grants stay disabled in 0.2.0 and are surfaced only for C.
    agent_delegated_write_grants_enabled: bool = False
    # Reference OpenCode runtime backend settings (single-binding deployment).
    agent_opencode_base_url: str = "http://opencode-agent:4096"
    agent_opencode_directory: str = "/workspace"
    agent_opencode_username: str | None = None
    agent_opencode_password: SecretStr | None = None
    agent_opencode_mcp_token: SecretStr | None = None
    agent_cleanup_helper_token: SecretStr | None = None
    # Server-owned DeepSeek provider catalog.  Policy claims remain None by
    # default so the catalog fails closed until complete verified policy is supplied.
    agent_provider_deepseek_endpoint_origin: str = "https://api.deepseek.com"
    agent_provider_deepseek_model_ids: Annotated[tuple[str, ...], NoDecode] = ("deepseek-v4-flash",)
    agent_provider_deepseek_region: str | None = None
    agent_provider_deepseek_retention_terms: str | None = None
    agent_provider_deepseek_retention_version: str | None = None
    agent_provider_deepseek_no_training: bool | None = None
    # Environment-variable/source label only, never the credential itself.
    agent_provider_deepseek_credential_source: str | None = "OPENAI_API_KEY"
    agent_provider_deepseek_policy_version: str | None = None
    agent_pipeline_reconcile_attempts: int = Field(default=5, ge=1)
    agent_watch_deadline_tick_seconds: float = Field(default=1.0, gt=0)
    agent_runtime_health_tick_seconds: float = Field(default=5.0, gt=0)
    agent_sensitive_action_max_age_seconds: int = Field(default=300, ge=0, le=300)

    @field_validator("agent_mcp_allowed_hosts", mode="before")
    @classmethod
    def parse_agent_mcp_allowed_hosts(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("agent_provider_deepseek_model_ids", mode="before")
    @classmethod
    def parse_agent_provider_model_ids(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("agent_provider_deepseek_endpoint_origin")
    @classmethod
    def validate_agent_provider_endpoint_origin(cls, value: str) -> str:
        return normalize_web_origin(value)

    @field_validator("agent_mcp_allowed_hosts")
    @classmethod
    def validate_agent_mcp_allowed_hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            raise ValueError("agent_mcp_allowed_hosts must not be empty")
        for entry in value:
            match = _ALLOWED_HOST_ENTRY.fullmatch(entry)
            if match is None:
                raise ValueError(
                    f"agent MCP allowed host {entry!r} must be 'host', "
                    "'host:port', or 'host:*' (bracketed IPv6 allowed)"
                )
            port = match.group("port")
            if port is not None and port != "*" and not 1 <= int(port) <= 65535:
                raise ValueError(f"agent MCP allowed host {entry!r} has an invalid port")
        return value

    @field_validator(
        "agent_opencode_username",
        "agent_opencode_password",
        mode="before",
    )
    @classmethod
    def normalize_empty_opencode_basic_auth(cls, value: object) -> object:
        if isinstance(value, str) and value == "":
            return None
        return value

    @model_validator(mode="after")
    def validate_combined_settings(self) -> AgentBrokerSettings:
        if (self.agent_opencode_username is None) != (self.agent_opencode_password is None):
            raise ValueError(
                "agent_opencode_username and agent_opencode_password must be set together"
            )
        return self
