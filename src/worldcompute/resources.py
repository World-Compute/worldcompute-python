"""Declarative resources for a code-created simulation session."""

from __future__ import annotations

import dataclasses
import os
import re
import typing
from urllib.parse import urlparse

if typing.TYPE_CHECKING:
    from .leasing import LeasedSession

_IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]{0,63}")


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase resource identifier")
    return value


@dataclasses.dataclass(frozen=True)
class YAM:
    """Request one named YAM role; constructing this object reserves nothing."""

    name: str = "arm"

    def __post_init__(self) -> None:
        _identifier(self.name, "YAM name")


@dataclasses.dataclass(frozen=True)
class Cell:
    """Describe an enrolled simulation configuration and its robot roles.

    ``config`` names a host-published configuration, not arbitrary scene code.
    The first leased-session release supports one simulated YAM. Configuration
    and resource declarations are local; allocation starts on entering ``lease``.
    """

    config: str = "yam-simulation"
    robots: typing.Sequence[YAM] = (YAM(),)
    cell_id: str = "yam-sim"
    host_id: str = "gpu-pc"
    broker_url: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.config, "config")
        _identifier(self.cell_id, "cell_id")
        if len(self.cell_id) > 63:
            raise ValueError("cell_id must be at most 63 characters")
        _identifier(self.host_id, "host_id")
        if (not isinstance(self.robots, (list, tuple)) or len(self.robots) != 1
                or not isinstance(self.robots[0], YAM)):
            raise ValueError("This release supports exactly one named YAM per simulation cell")
        object.__setattr__(self, "robots", tuple(self.robots))
        origin = self.broker_url or os.environ.get("WC_BROKER_URL", "https://api.worldcompute.org")
        try:
            if not isinstance(origin, str):
                raise ValueError
            parsed = urlparse(origin)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                    or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("broker_url must be an HTTPS origin") from None
        object.__setattr__(self, "broker_url", origin.rstrip("/"))

    def lease(self, *, target: str = "simulation", timeout: float = 120,
              ttl_s: int = 60) -> LeasedSession:
        """Return a context manager that reserves and connects this simulation.

        The context waits for the broker's exact ready runtime, renews the lease
        while active, and releases it on exit. It never requests physical access.
        """
        from .leasing import LeasedSession

        return LeasedSession(self, target=target, timeout=timeout, ttl_s=ttl_s)
