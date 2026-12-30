"""Explicit immutable simulation selection and runtime-bound grant validation."""

from __future__ import annotations

import re
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from ._discovery import validate_discovery
from .session import ControlsError


_CATALOG_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_CELL_ID = re.compile(r"[a-z][a-z0-9_-]{0,62}")
_REVISION = re.compile(r"sha256:[a-f0-9]{64}")
_RUNTIME_ID = re.compile(r"[a-f0-9]{32}")


def _one(items: list[dict[str, Any]], key: str, expected: str) -> dict[str, Any]:
    matches = [item for item in items if item[key] == expected]
    if len(matches) != 1:
        raise ControlsError("Discovery must contain exactly one explicitly selected target")
    return matches[0]


@dataclass(frozen=True)
class RuntimeSelection:
    """The exact discovered simulation instance requested from the broker.

    This is an identity, not a reservation. A replacement runtime or changed
    configuration requires a new discovery and an explicit new selection.
    """

    host_id: str
    cell_id: str
    configuration_id: str
    configuration_revision: str
    target_id: str
    runtime_id: str

    def __post_init__(self) -> None:
        patterns = {
            "host_id": _CATALOG_ID, "cell_id": _CELL_ID,
            "configuration_id": _CATALOG_ID, "configuration_revision": _REVISION,
            "target_id": _CATALOG_ID, "runtime_id": _RUNTIME_ID,
        }
        for field, pattern in patterns.items():
            value = getattr(self, field)
            if not isinstance(value, str) or not pattern.fullmatch(value):
                raise ValueError(f"Invalid runtime selection {field}")

    def to_dict(self) -> dict[str, str]:
        """Return a copy of the six public selection fields."""
        return asdict(self)

    @classmethod
    def from_discovery(cls, snapshot: dict[str, Any], *, cell_id: str, host_id: str,
                       configuration_id: str, target_id: str) -> RuntimeSelection:
        """Select one named, fresh simulated target from measured discovery.

        Busy control is allowed here so observers can connect. The broker
        independently checks current readiness and access when connecting.
        No alternate cell, target, revision or runtime is selected implicitly.
        """
        catalog = validate_discovery(snapshot, version=2)
        cell = _one(catalog["cells"], "id", cell_id)
        source = _one(cell["sources"], "host_id", host_id)
        if source["status"] != "ok":
            raise ControlsError("The selected host catalog is unavailable")
        configuration = _one(source["configurations"], "id", configuration_id)
        target = _one(configuration["execution_targets"], "id", target_id)
        components = [_one(configuration["components"], "id", component_id)
                      for component_id in target["component_ids"]]
        if any(component["kind"] != "simulated" for component in components):
            raise ControlsError("The selected target must contain only simulated components")
        readiness = target["readiness"]
        if (not readiness["fresh"] or readiness["runtime_id"] is None
                or readiness["reason"] not in ("ready", "control_busy")
                or any(readiness["checks"][check] is not True for check in
                       ("physics_running", "controls_fresh", "gateway_connected"))):
            raise ControlsError("The selected simulation has no fresh connectable runtime")
        return cls(host_id=host_id, cell_id=cell_id, configuration_id=configuration_id,
                   configuration_revision=configuration["revision"], target_id=target_id,
                   runtime_id=readiness["runtime_id"])


def validate_lease_binding(lease: object) -> dict[str, Any]:
    """Validate a live broker lease identity independently of its transport."""
    invalid = ControlsError("Cell broker returned an invalid lease binding")
    if not isinstance(lease, dict) or set(lease) != {"session_id", "generation", "expires_at"}:
        raise invalid
    try:
        if (str(uuid.UUID(lease["session_id"])) != lease["session_id"]
                or type(lease["generation"]) is not int or not 1 <= lease["generation"] <= 2**53 - 1
                or type(lease["expires_at"]) is not int
                or not 1 <= lease["expires_at"] <= 2**53 - 1):
            raise invalid
    except (ValueError, TypeError, AttributeError):
        raise invalid from None
    if lease["expires_at"] <= datetime.now(timezone.utc).timestamp():
        raise ControlsError("Cell broker returned an expired lease binding")
    return dict(lease)


def validate_runtime_grant(grant: dict[str, Any], selection: RuntimeSelection, access: str,
                           *, lease: dict[str, Any] | None = None) -> None:
    """Reject substituted or malformed broker grants before opening LiveKit."""
    invalid = ControlsError("Cell broker returned an invalid or mismatched runtime grant")
    expected = {"schema_version", "cell_id", "backend", "selection", "access", "permission",
                "expires_at", "station", "livekit"}
    if lease is not None:
        validate_lease_binding(lease)
        expected.add("lease")
    station = f"wc-cell-{selection.cell_id}-{selection.runtime_id}"
    if (set(grant) != expected or type(grant["schema_version"]) is not int
            or grant["schema_version"] != 2 or grant["cell_id"] != selection.cell_id
            or grant["backend"] != "simulation" or grant["selection"] != selection.to_dict()
            or grant["access"] != access or grant["station"] != station
            or (lease is not None and grant.get("lease") != lease)):
        raise invalid
    credentials = grant["livekit"]
    if (not isinstance(credentials, dict)
            or set(credentials) != {"url", "room", "identity", "token"}
            or any(not isinstance(credentials[key], str) or not credentials[key].strip()
                   for key in credentials)
            or credentials["room"] != station
            or not isinstance(grant["permission"], str) or not grant["permission"].strip()):
        raise invalid
    try:
        url = urlparse(credentials["url"])
        if url.scheme != "wss" or not url.hostname or url.username or url.password or url.fragment:
            raise invalid
        expiry = grant["expires_at"]
        if not isinstance(expiry, str):
            raise invalid
        expires_at = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
        if expires_at.tzinfo is None:
            raise invalid
    except (ValueError, TypeError):
        raise invalid from None
    if datetime.now(timezone.utc) >= expires_at:
        raise ControlsError("Cell broker returned an expired runtime grant")
    if lease is not None and expires_at.timestamp() > lease["expires_at"]:
        raise invalid


def validate_runtime_handshake(result: dict[str, Any], selection: RuntimeSelection,
                               *, lease: dict[str, Any] | None = None) -> None:
    expected = {"backend", "selection"} | ({"lease"} if lease is not None else set())
    if (set(result) != expected or result["backend"] != "simulation"
            or result["selection"] != selection.to_dict()
            or (lease is not None and result.get("lease") != lease)):
        raise ControlsError("Cell gateway returned a mismatched runtime; no control was claimed")
