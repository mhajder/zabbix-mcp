#!/usr/bin/env python3
"""
Zabbix MCP Server

Provides a Model Context Protocol (MCP) server exposing tools that interact with the Zabbix API.
"""

import logging
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastmcp import FastMCP
from fastmcp import settings
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.middleware.rate_limiting import SlidingWindowRateLimitingMiddleware
from fastmcp.server.transforms.search import BM25SearchTransform
from fastmcp.server.transforms.search import RegexSearchTransform
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from zabbix_mcp.sentry_init import init_sentry
from zabbix_mcp.tools import register_tools
from zabbix_mcp.utils import HEALTH_PATH
from zabbix_mcp.utils import HTTP_TRANSPORTS
from zabbix_mcp.utils import TRANSPORT_ALIASES
from zabbix_mcp.utils import VALID_TRANSPORTS
from zabbix_mcp.zabbix_client import ZabbixClient
from zabbix_mcp.zabbix_client import get_transport_config_from_env
from zabbix_mcp.zabbix_client import get_zabbix_config_from_env

# Load environment variables
load_dotenv()

# Configure FastMCP defaults
settings.show_server_banner = False
settings.check_for_updates = "off"

# Configure logging. An unknown or lowercase LOG_LEVEL must not take the server
# down, so resolve it leniently and fall back to INFO. Blank counts as unset.
_requested_log_level = (os.getenv("LOG_LEVEL") or "").strip().upper() or "INFO"
_resolved_log_level = logging.getLevelNamesMapping().get(_requested_log_level)
logging.basicConfig(
    level=_resolved_log_level if _resolved_log_level is not None else logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

# Initialize optional Sentry monitoring. This runs after logging is configured
# so that its "enabled" message is not dropped.
init_sentry()

if _resolved_log_level is None:
    logger.warning(
        "Unknown LOG_LEVEL %r - falling back to INFO. Valid values: %s",
        _requested_log_level,
        ", ".join(logging.getLevelNamesMapping()),
    )

# Get package version
try:
    __version__ = version("zabbix-mcp")
except PackageNotFoundError:
    __version__ = "0.0.1"

try:
    ZABBIX_CONFIG = get_zabbix_config_from_env()
    TRANSPORT_CONFIG = get_transport_config_from_env()
except Exception as e:
    logger.error(f"Invalid configuration: {e}")
    raise

# Create auth provider if bearer token is configured
auth_provider = None
if TRANSPORT_CONFIG.http_bearer_token:
    auth_provider = StaticTokenVerifier(
        tokens={
            TRANSPORT_CONFIG.http_bearer_token: {
                "client_id": "authenticated-client",
                "scopes": ["read", "write"],
            }
        }
    )


@asynccontextmanager
async def zabbix_lifespan(_server: FastMCP) -> AsyncGenerator[dict]:
    """Log out of Zabbix when the server stops.

    Tools share one Zabbix connection that is never closed per call, so without
    this a user/password login would linger until Zabbix's auto-logout.
    """
    try:
        yield {}
    finally:
        await ZabbixClient(ZABBIX_CONFIG).close()


# The instructions deliberately name no tool that READ_ONLY_MODE or
# DISABLED_TAGS can withhold. The client already sends the model the tools it
# can call; a second, static list here contradicts that one whenever tools are
# hidden, and a model trusts a list of tool names over a caveat in front of it.
_READ_ONLY_NOTICE = """\
## This server is running in READ-ONLY mode
It cannot change anything in Zabbix, whatever the user confirms: no write tool
is registered. Changes must be made by an operator outside this server.

"""

_INSTRUCTIONS = """\
This MCP server connects to the Zabbix API. Its tools cover hosts, host
groups, templates, triggers, items, history and trends, problems, events,
users, proxies, maintenance periods, and more. The server configuration
decides which of them you can call: your tool list is the authority, not
this description.

## Working with the Zabbix API
- Objects are referenced by numeric IDs (host, group, item, trigger IDs).
  Resolve names to IDs first; lookups take `search` for a LIKE match, e.g.
  {'host': 'web'}. An ID filter given as an empty list matches nothing - omit
  it to match everything.
- Metric data is read by item ID: find a host's items first, then read history
  (raw values) or trends (hourly min/avg/max, cheaper for long ranges).
- Times (`time_from`, `time_till`, `clock` in results) are Unix timestamps in
  seconds.
- List results report `count`, `total` and `has_more`; page with `limit` and
  `offset`. When only the number matters, `count_output` returns just the
  total."""


def _build_instructions() -> str:
    """Assemble the server instructions for the configuration actually in force."""

    notice = _READ_ONLY_NOTICE if ZABBIX_CONFIG.read_only_mode else ""
    return notice + _INSTRUCTIONS


# Initialize FastMCP server
mcp = FastMCP(
    name="Zabbix MCP Server",
    version=__version__,
    instructions=_build_instructions(),
    auth=auth_provider,
    lifespan=zabbix_lifespan,
)

# Register all tools
register_tools(mcp, ZABBIX_CONFIG)


@mcp.custom_route(HEALTH_PATH, methods=["GET"], include_in_schema=False)
async def health(_request: Request) -> PlainTextResponse:
    """Liveness probe for the HTTP transports.

    Answering proves the server handles requests, which a TCP connect does not:
    the kernel completes the handshake even while the event loop is stuck. It
    deliberately does not call Zabbix, so an outage there does not get a
    healthy MCP server restarted. FastMCP serves custom routes outside the
    bearer-token auth, so the container healthcheck needs no token.
    """
    return PlainTextResponse("ok")


def configure_component_visibility() -> None:
    """Apply server-level visibility transforms for read-only and disabled tags."""

    if ZABBIX_CONFIG.read_only_mode:
        logger.info("Read-only mode is enabled - restricting to read-only components")
        mcp.enable(tags={"read-only"}, only=True)

    if ZABBIX_CONFIG.disabled_tags:
        logger.info(
            "Disabled tags configured: %s - disabling matching components",
            ZABBIX_CONFIG.disabled_tags,
        )
        mcp.disable(tags=ZABBIX_CONFIG.disabled_tags)


def configure_tool_search() -> None:
    """Apply the optional FastMCP tool-search transform."""

    if not ZABBIX_CONFIG.tool_search_enabled:
        return

    strategy = ZABBIX_CONFIG.tool_search_strategy
    max_results = ZABBIX_CONFIG.tool_search_max_results

    if strategy == "regex":
        mcp.add_transform(RegexSearchTransform(max_results=max_results))
    else:
        mcp.add_transform(BM25SearchTransform(max_results=max_results))

    logger.info(
        "Tool search is enabled - strategy=%s, max_results=%s",
        strategy,
        max_results,
    )


configure_component_visibility()
configure_tool_search()

# Optional rate limiting
if ZABBIX_CONFIG.rate_limit_enabled:
    logger.info("Rate limiting is enabled - applying middleware")
    mcp.add_middleware(
        SlidingWindowRateLimitingMiddleware(
            max_requests=ZABBIX_CONFIG.rate_limit_max_requests,
            window_minutes=ZABBIX_CONFIG.rate_limit_window_minutes,
        )
    )


def main():
    # A typo must not fall back to stdio: the HTTP port would never open while
    # the container healthcheck, which skips non-HTTP transports, kept reporting
    # healthy. Checked here rather than at import, because `fastmcp run` imports
    # this module but picks the transport itself.
    if TRANSPORT_CONFIG.transport_type not in VALID_TRANSPORTS:
        logger.error(
            "Unknown MCP_TRANSPORT %r. Valid values: %s",
            TRANSPORT_CONFIG.transport_type,
            ", ".join([*sorted(VALID_TRANSPORTS), *TRANSPORT_ALIASES]),
        )
        raise SystemExit(1)

    # Basic validation - need either token OR user/password
    has_token = bool(ZABBIX_CONFIG.token)
    has_user_pass = bool(ZABBIX_CONFIG.user and ZABBIX_CONFIG.password)

    if not ZABBIX_CONFIG.zabbix_url:
        logger.error("Missing required Zabbix URL (ZABBIX_URL). Check your .env file.")
        raise SystemExit(1)

    # zabbix_utils silently prepends http:// to a URL with no scheme, which would
    # put the API token on the wire in cleartext without anyone noticing.
    scheme = urlparse(ZABBIX_CONFIG.zabbix_url).scheme.lower()
    if scheme not in {"http", "https"}:
        logger.error(
            "ZABBIX_URL must start with https:// or http:// (got %r). Without a scheme "
            "the client defaults to plaintext http://, sending your API token in the clear.",
            ZABBIX_CONFIG.zabbix_url,
        )
        raise SystemExit(1)
    if scheme == "http":
        logger.warning(
            "ZABBIX_URL uses plaintext http://. The API token is sent in the "
            "Authorization header on every request - use https:// outside a trusted network."
        )

    if not has_token and not has_user_pass:
        logger.error(
            "Missing Zabbix authentication. Provide either ZABBIX_TOKEN or both ZABBIX_USER and ZABBIX_PASSWORD."
        )
        raise SystemExit(1)

    if (
        TRANSPORT_CONFIG.transport_type in HTTP_TRANSPORTS
        and not TRANSPORT_CONFIG.http_bearer_token
    ):
        logger.warning(
            "WARNING: MCP_HTTP_BEARER_TOKEN is not set. The MCP server will run WITHOUT authentication. "
            "Ensure the server is not exposed to untrusted networks (e.g. bind to 127.0.0.1 instead of 0.0.0.0)."
        )

    auth_method = "token" if has_token else "user/password"
    logger.info(
        f"Starting Zabbix MCP Server connecting to {ZABBIX_CONFIG.zabbix_url} (auth: {auth_method})..."
    )

    # Choose transport based on configuration
    if TRANSPORT_CONFIG.transport_type == "sse":
        logger.info(
            f"Using HTTP SSE transport on {TRANSPORT_CONFIG.http_host}:{TRANSPORT_CONFIG.http_port}"
        )
        if TRANSPORT_CONFIG.http_bearer_token:
            logger.info("Bearer token authentication enabled for SSE transport")

        # Run with HTTP SSE transport
        mcp.run(
            transport="sse",
            host=TRANSPORT_CONFIG.http_host,
            port=TRANSPORT_CONFIG.http_port,
        )
    elif TRANSPORT_CONFIG.transport_type == "http":
        logger.info(
            f"Using HTTP Streamable transport on {TRANSPORT_CONFIG.http_host}:{TRANSPORT_CONFIG.http_port}"
        )
        if TRANSPORT_CONFIG.http_bearer_token:
            logger.info("Bearer token authentication enabled for Streamable transport")

        # Run with HTTP Streamable transport
        mcp.run(
            transport="http",
            host=TRANSPORT_CONFIG.http_host,
            port=TRANSPORT_CONFIG.http_port,
        )
    else:
        # STDIO transport
        logger.info("Using STDIO transport")
        mcp.run()


if __name__ == "__main__":
    main()
