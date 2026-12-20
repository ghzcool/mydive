"""MCP (Model Context Protocol) server management and client support."""

from .client import DEFAULT_PROTOCOL_VERSION, MCPClient, MCPError, MCPTimeoutError
from .manager import (
    DEFAULT_SERVERS_PATH,
    MCPManager,
    MCPServerNotConnected,
    MCPServerNotFound,
    MCPTrustError,
)
from .trust import TRUSTED_SOURCES, check_server_trust, search_mcp_registry

__all__ = [
    "DEFAULT_PROTOCOL_VERSION",
    "DEFAULT_SERVERS_PATH",
    "MCPClient",
    "MCPError",
    "MCPManager",
    "MCPServerNotConnected",
    "MCPServerNotFound",
    "MCPTimeoutError",
    "MCPTrustError",
    "TRUSTED_SOURCES",
    "check_server_trust",
    "search_mcp_registry",
]
