"""Server settings, read once from the environment at start-up (``docs/DESIGN.md`` §3.1, §3.5).

Every limit of the session protocol is a field of :class:`Settings`, so a deployment can tighten
them without code changes, and tests can build a server with small limits directly.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass

__all__ = ["Settings"]

DEFAULT_ALLOWED_ORIGINS: tuple[str, ...] = ("http://127.0.0.1:5173", "http://localhost:5173")
"""Origins of the Vite development server, the only browser clients by default."""

_MAX_ORIGINS_CHARS = 4096
"""Largest accepted value of ``FLOWFIELD_ALLOWED_ORIGINS``, in characters."""

_MAX_PORT = 65535


@dataclass(frozen=True)
class Settings:
    """Immutable server configuration.

    Attributes:
        host: Address to bind. Loopback by default, because the API has no authentication.
        port: TCP port, in ``[1, 65535]``.
        allowed_origins: Exact ``Origin`` header values accepted for ``/ws``.
        max_sessions: Number of simultaneous WebSocket sessions, at least 1.
        rate_per_second: Client messages per second per session (token bucket), at least 1.
        idle_timeout: Seconds without any client message before a session is closed, at least 1.
        send_timeout: Seconds a single send may take before the client is considered stalled.
        allow_missing_origin: Whether a connection without an ``Origin`` header is accepted.
            Browsers always send one, so this is for non-browser test clients only.
        ws_max_size: Largest WebSocket message the server accepts, in bytes.

    Raises:
        ValueError: If any field is outside its range.
    """

    host: str = "127.0.0.1"
    port: int = 8765
    allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS
    max_sessions: int = 16
    rate_per_second: int = 60
    idle_timeout: int = 600
    send_timeout: float = 5.0
    allow_missing_origin: bool = False
    ws_max_size: int = 65536

    def __post_init__(self) -> None:
        if not self.host:
            raise ValueError("host must not be empty")
        if not 1 <= self.port <= _MAX_PORT:
            raise ValueError(f"port must be in [1, {_MAX_PORT}], got {self.port}")
        for name, value in (
            ("max_sessions", self.max_sessions),
            ("rate_per_second", self.rate_per_second),
            ("idle_timeout", self.idle_timeout),
            ("ws_max_size", self.ws_max_size),
        ):
            if value < 1:
                raise ValueError(f"{name} must be at least 1, got {value}")
        if not (math.isfinite(self.send_timeout) and self.send_timeout > 0):
            raise ValueError(f"send_timeout must be a positive number, got {self.send_timeout}")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build the settings from ``FLOWFIELD_*`` variables, using defaults for missing ones.

        Args:
            environ: The variables to read. Defaults to :data:`os.environ`.

        Returns:
            The validated settings.

        Raises:
            ValueError: If a variable is malformed or outside its range.
        """
        env = os.environ if environ is None else environ
        defaults = cls()
        return cls(
            host=env.get("FLOWFIELD_HOST", defaults.host),
            port=_env_int(env, "FLOWFIELD_PORT", defaults.port),
            allowed_origins=_env_origins(env, defaults.allowed_origins),
        )


def _env_int(env: Mapping[str, str], name: str, default: int) -> int:
    """Return the integer value of ``name``, or ``default`` if it is not set."""
    raw = env.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _env_origins(env: Mapping[str, str], default: tuple[str, ...]) -> tuple[str, ...]:
    """Parse the comma-separated origin list, ignoring blank entries."""
    raw = env.get("FLOWFIELD_ALLOWED_ORIGINS")
    if raw is None:
        return default
    if len(raw) > _MAX_ORIGINS_CHARS:
        raise ValueError(f"FLOWFIELD_ALLOWED_ORIGINS exceeds {_MAX_ORIGINS_CHARS} characters")
    return tuple(item.strip() for item in raw.split(",") if item.strip())
