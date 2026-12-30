"""Declarative resources for a code-created simulation session."""

from __future__ import annotations

import dataclasses
import os
import re
import threading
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
class CellConfig:
    """An immutable local preset for an existing host configuration.

    Frozen dataclass subclasses may override these defaults or add local fields.
    Only the binding fields below select the host configuration and robot roles;
    extra subclass fields never customize or upload a host runtime. Constructing
    or registering a preset performs no network access or allocation.
    """

    host_id: str
    cell_id: str
    configuration_id: str
    robots: tuple[YAM, ...]

    def __post_init__(self) -> None:
        _validate_config(self)


@dataclasses.dataclass(frozen=True)
class YAMSimulationConfig(CellConfig):
    """Preset for the enrolled single-YAM simulation on the GPU host."""

    host_id: str = "gpu-pc"
    cell_id: str = "yam-sim"
    configuration_id: str = "yam-simulation"
    robots: tuple[YAM, ...] = (YAM(),)


def _validate_config(config: CellConfig) -> None:
    if not isinstance(config, CellConfig):
        raise TypeError("config must be a CellConfig instance")
    _identifier(config.host_id, "host_id")
    _identifier(config.cell_id, "cell_id")
    if len(config.cell_id) > 63:
        raise ValueError("cell_id must be at most 63 characters")
    _identifier(config.configuration_id, "configuration_id")
    if (not isinstance(config.robots, tuple) or len(config.robots) != 1
            or not isinstance(config.robots[0], YAM)):
        raise ValueError("This release requires an immutable tuple of exactly one named YAM per simulation cell")
    _identifier(config.robots[0].name, "YAM name")


_ConfigT = typing.TypeVar("_ConfigT", bound=CellConfig)
_PRESETS: dict[str, CellConfig] = {}
_PRESET_LOCK = threading.Lock()


def register_config(name: str, preset: _ConfigT) -> _ConfigT:
    """Register and return a typed preset in this Python process only.

    Names cannot be replaced. Registration neither publishes configuration nor
    establishes host execution support or access; those are checked when leasing.
    Extra subclass fields remain local and are not sent to the broker or host.
    """
    _identifier(name, "preset name")
    _validate_config(preset)
    with _PRESET_LOCK:
        if name in _PRESETS:
            raise ValueError(f"Configuration preset {name!r} is already registered")
        _PRESETS[name] = preset
    return preset


def get_config(name: str) -> CellConfig:
    """Return a registered local preset; raise KeyError for an unknown name."""
    _identifier(name, "preset name")
    with _PRESET_LOCK:
        try:
            return _PRESETS[name]
        except KeyError:
            raise KeyError(f"Unknown configuration preset {name!r}") from None


register_config("yam-simulation", YAMSimulationConfig())


@dataclasses.dataclass(frozen=True)
class Cell:
    """Declare a cell using a typed preset for an existing host configuration.

    Configuration and resource declarations are local. Entering ``lease`` starts
    allocation; local registration alone does not make a configuration executable.
    """

    config: CellConfig = dataclasses.field(default_factory=YAMSimulationConfig)
    broker_url: str | None = None

    def __post_init__(self) -> None:
        _validate_config(self.config)
        origin = (self.broker_url if self.broker_url is not None
                  else os.environ.get("WC_BROKER_URL", "https://api.worldcompute.org"))
        try:
            if not isinstance(origin, str) or any(character.isspace() for character in origin):
                raise ValueError
            parsed = urlparse(origin)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                    or parsed.query or parsed.fragment or parsed.params
                    or parsed.path not in ("", "/") or "\\" in origin):
                raise ValueError
            parsed.port  # Validate a supplied port before any connection attempt.
        except (TypeError, ValueError):
            raise ValueError("broker_url must be an HTTPS origin") from None
        object.__setattr__(self, "broker_url", origin.rstrip("/"))

    @property
    def host_id(self) -> str:
        """Return the preset's host binding."""
        return self.config.host_id

    @property
    def cell_id(self) -> str:
        """Return the preset's cell binding."""
        return self.config.cell_id

    @property
    def robots(self) -> tuple[YAM, ...]:
        """Return the preset's immutable robot roles."""
        return self.config.robots

    def lease(self, *, target: str = "simulation", timeout: float = 120,
              ttl_s: int = 60) -> LeasedSession:
        """Return a context manager that reserves and connects this simulation.

        The context waits for the broker's exact ready runtime, renews the lease
        while active, and releases it on exit. It never requests physical access.
        """
        from .leasing import LeasedSession

        return LeasedSession(self, target=target, timeout=timeout, ttl_s=ttl_s)
