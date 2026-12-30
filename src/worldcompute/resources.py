"""Typed declarations for a code-created simulation session."""

from __future__ import annotations

import dataclasses
import enum
import os
import re
import typing
from urllib.parse import urlparse

import pydantic

if typing.TYPE_CHECKING:
    from .leasing import LeasedSession

_IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]{0,63}")


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase resource identifier")
    return value


class Mode(enum.Enum):
    """Execution modes; only SIM can currently be leased through this API."""

    SIM = "simulation"
    REAL = "physical"


@typing.final
class YAM(pydantic.BaseModel):
    """Request one named YAM role without connecting or reserving a robot.

    This supported declaration has a fixed schema. Cell rejects subclasses and
    revalidates fields even for models made with unchecked construction or copies.
    """

    model_config = pydantic.ConfigDict(
        frozen=True, strict=True, extra="forbid", validate_default=True,
    )

    name: str = pydantic.Field(default="arm", min_length=1, max_length=64)

    @pydantic.field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        return _identifier(value, "YAM name")


class _CellConfig(pydantic.BaseModel):
    """Internal validation schema for the one supported simulation mode."""

    model_config = pydantic.ConfigDict(
        frozen=True, strict=True, extra="forbid", validate_default=True,
    )

    robots: tuple[YAM, ...] = (YAM(),)
    mode: typing.Literal[Mode.SIM] = Mode.SIM
    playground: bool = False
    broker_url: str = "https://api.worldcompute.org"

    @pydantic.field_validator("robots", mode="before")
    @classmethod
    def _valid_robots(cls, value: object) -> tuple[YAM, ...]:
        if not isinstance(value, tuple) or len(value) != 1:
            raise ValueError("This release requires an immutable tuple of exactly one named YAM")
        robot = value[0]
        if type(robot) is not YAM:
            raise ValueError("Cell supports only the exact YAM model, without subclasses")
        fields = dict(vars(robot))
        if set(fields) != {"name"} or robot.model_extra:
            raise ValueError("YAM must contain exactly its supported name field")
        # Validation of existing model instances normally skips their contents.
        # Validate a fresh field snapshot, including unchecked construct/copy data.
        return (YAM.model_validate(fields, strict=True),)

    @pydantic.field_validator("mode", mode="before")
    @classmethod
    def _simulation_only(cls, value: object) -> Mode:
        if value is not Mode.SIM:
            raise ValueError("Only Mode.SIM is supported; physical leasing is unavailable")
        return Mode.SIM

    @pydantic.field_validator("broker_url")
    @classmethod
    def _valid_broker_url(cls, value: str) -> str:
        try:
            if any(character.isspace() for character in value):
                raise ValueError
            parsed = urlparse(value)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                    or parsed.params or parsed.path not in ("", "/")
                    or any(character in value for character in ("?", "#", "\\"))):
                raise ValueError
            parsed.port  # Validate the supplied port without attempting a connection.
        except (TypeError, ValueError):
            raise ValueError("broker_url must be an HTTPS origin") from None
        return value.rstrip("/")


@dataclasses.dataclass(frozen=True, init=False)
class Cell:
    """Declare one simulated cell with a flat, validated Python API.

    Construction is local. Entering ``lease`` reserves the existing GPU-host YAM
    simulation. With ``playground=True``, entering also opens the session page
    and waits for the viewer before the trajectory's context body runs.
    """

    robots: tuple[YAM, ...]
    mode: typing.Literal[Mode.SIM]
    playground: bool
    broker_url: str

    def __init__(self, *, robots: tuple[YAM, ...] = (YAM(),),
                 mode: typing.Literal[Mode.SIM] = Mode.SIM, playground: bool = False,
                 broker_url: str | None = None) -> None:
        config = _CellConfig(
            robots=robots, mode=mode, playground=playground,
            broker_url=(broker_url if broker_url is not None
                        else os.environ.get("WC_BROKER_URL", "https://api.worldcompute.org")),
        )
        object.__setattr__(self, "robots", config.robots)
        object.__setattr__(self, "mode", config.mode)
        object.__setattr__(self, "playground", config.playground)
        object.__setattr__(self, "broker_url", config.broker_url)

    @property
    def host_id(self) -> str:
        """Return the host supporting this simulation mode."""
        return "gpu-pc"

    @property
    def cell_id(self) -> str:
        """Return the enrolled simulation cell."""
        return "yam-sim"

    @property
    def configuration_id(self) -> str:
        """Return the existing host configuration used by this mode."""
        return "yam-simulation"

    def lease(self, *, timeout: float = 120, ttl_s: int = 60) -> LeasedSession:
        """Reserve, connect, and renew this cell until the context exits.

        The context waits for the exact simulation runtime, optionally waits for
        its playground viewer, and releases the lease on exit. It never requests
        physical access or retries uncertain robot commands.
        """
        from .leasing import LeasedSession

        declaration = Cell(robots=self.robots, mode=self.mode, playground=self.playground,
                           broker_url=self.broker_url)
        return LeasedSession(declaration, target=declaration.mode.value, timeout=timeout, ttl_s=ttl_s)
