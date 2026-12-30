"""Broker-backed cell operations over the caller-aware LiveKit gateway."""

from __future__ import annotations

import asyncio
import json
import math
import time
import typing
import uuid
from datetime import datetime, timezone
from contextlib import asynccontextmanager

from .session import ControlsError, OutcomeUnknown
from .selection import RuntimeSelection, validate_runtime_grant, validate_runtime_handshake

_TERMINAL = frozenset(("succeeded", "aborted", "canceled", "rejected"))


def _number(value: object, label: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    try:
        result = float(value)
    except OverflowError:
        raise ValueError(f"{label} must be a finite number") from None
    if not math.isfinite(result) or (positive and result <= 0):
        raise ValueError(f"{label} must be {'positive and ' if positive else ''}finite")
    return result


def _positions(values: typing.Sequence[float], *, degrees: bool = False) -> list[float]:
    if type(degrees) is not bool:
        raise ValueError("degrees must be a boolean")
    if not isinstance(values, (list, tuple)) or len(values) != 6:
        raise ValueError("Expected six joint positions")
    result = [_number(value, "joint position") for value in values]
    return [math.radians(value) for value in result] if degrees else result


def _opening(value: object) -> float:
    result = _number(value, "gripper opening")
    if not 0 <= result <= 1:
        raise ValueError("gripper opening must be between zero and one")
    return result


class CellSession:
    """One broker-granted LiveKit participant and local cell control claim.

    Args:
        participant: Connected LiveKit local participant.
        station: Cell participant identity supplied by the broker convention.
        grant: Broker access response with signed permission and expiry.
    """

    def __init__(self, participant: typing.Any, station: str, grant: dict[str, typing.Any],
                 *, selection: RuntimeSelection | None = None, room: typing.Any = None) -> None:
        self.participant = participant
        self.station = station
        self.cell_id = grant["cell_id"]
        self.access = grant["access"]
        self.selection = selection
        self.backend = "simulation" if selection is not None else None
        self._version = 2 if selection is not None else 1
        self._permission = grant["permission"]
        self._lease = dict(grant["lease"]) if "lease" in grant else None
        self._livekit_identity = dict(grant["livekit"]) if "livekit" in grant else None
        self._expires = datetime.fromisoformat(grant["expires_at"].replace("Z", "+00:00"))
        if self._expires.tzinfo is None:
            raise ControlsError("Broker permission expiry must include a timezone")
        self._active_moves: set[str] = set()
        self._claimed = False
        self.closed = False
        self.failure: Exception | None = None
        self._room = room
        self._cameras: set[typing.Any] = set()

    @asynccontextmanager
    async def camera(self, camera_id: str):
        """Receive one named camera from this exact runtime; never claim control."""
        from .camera import CameraStream

        camera = CameraStream(self, camera_id)
        self._cameras.add(camera)
        try:
            await camera.start()
            yield camera
        finally:
            await camera.aclose()
            self._cameras.discard(camera)

    async def _rpc(self, operation: str, args: dict[str, typing.Any] | None = None,
                   *, motion_id: str | None = None) -> dict[str, typing.Any]:
        if self.closed or self.failure:
            raise ControlsError("Cell session is disconnected or closed")
        if datetime.now(timezone.utc) >= self._expires:
            raise ControlsError("Cell permission expired; open a new cell session")
        payload = json.dumps({"version": self._version, "operation": operation,
                              "permission": self._permission, "args": args or {}}, allow_nan=False)
        try:
            raw = await self.participant.perform_rpc(destination_identity=self.station,
                                                     method=f"wc.cell.v{self._version}", payload=payload,
                                                     response_timeout=10)
            response = json.loads(raw)
        except Exception as error:
            if motion_id is not None:
                raise OutcomeUnknown(motion_id) from error
            raise ControlsError(f"Cell RPC failed: {operation}") from error
        if not isinstance(response, dict) or response.get("ok") is not True:
            code = response.get("error", "invalid_response") if isinstance(response, dict) else "invalid_response"
            raise ControlsError(f"Cell rejected {operation}: {code}")
        result = response.get("result")
        if not isinstance(result, dict):
            raise ControlsError("Cell returned an invalid result")
        return result

    async def _open_runtime(self) -> None:
        """Confirm the signed selection at the gateway before claiming control."""
        if self.selection is None:
            raise ControlsError("An explicit runtime selection is required")
        validate_runtime_handshake(await self._rpc("session.open"), self.selection, lease=self._lease)

    def _refresh_lease_permission(self, grant: dict[str, typing.Any],
                                   lease: dict[str, typing.Any]) -> None:
        """Replace only the permission of this exact still-connected lease."""
        if self.selection is None or self._lease is None or self.closed or self.failure:
            raise ControlsError("Cannot renew a closed or unleased cell session")
        validate_runtime_grant(grant, self.selection, self.access, lease=lease)
        if (lease["session_id"] != self._lease["session_id"]
                or lease["generation"] != self._lease["generation"]
                or any(grant["livekit"][key] != self._livekit_identity[key]
                       for key in ("identity", "room", "url"))):
            raise ControlsError("Lease renewal changed the connected runtime or controller identity")
        self._permission = grant["permission"]
        self._expires = datetime.fromisoformat(grant["expires_at"].replace("Z", "+00:00"))
        self._lease = dict(lease)

    async def status(self) -> dict[str, typing.Any]:
        """Return the last ROS state snapshot and its freshness."""
        return await self._rpc("status.get")

    async def info(self) -> dict[str, typing.Any]:
        """Return the device information exposed by the local controls API."""
        return await self._rpc("device.info")

    async def poses(self) -> list[str]:
        """List saved pose names."""
        result = await self._rpc("poses.list")
        if not result.get("success"):
            raise ControlsError(result.get("message", "Could not list poses"))
        return result["names"]

    async def get_pose(self, name: str) -> dict[str, typing.Any]:
        """Read one saved pose without moving the cell."""
        result = await self._rpc("poses.get", {"name": name})
        if not result.get("success"):
            raise ControlsError(result.get("message", "Pose unavailable"))
        return result

    async def save_pose(self, name: str) -> dict[str, typing.Any]:
        """Save the current pose through the existing controls service."""
        self._require_control()
        result = await self._rpc("poses.save", {"name": name})
        if not result.get("success"):
            raise ControlsError(result.get("message", "Could not save pose"))
        return result

    def _require_control(self) -> None:
        if self.access != "control" or not self._claimed:
            raise ControlsError("Cell control claim is required")

    async def claim(self) -> None:
        """Acquire the cell's remote control slot."""
        if self.access != "control":
            raise ControlsError("Control access is required")
        await self._rpc("control.claim")
        self._claimed = True

    async def mode(self, mode: str) -> dict[str, typing.Any]:
        """Set an existing controls mode: gravity, hold, or zero_torque."""
        self._require_control()
        result = await self._rpc("mode.set", {"mode": mode})
        if not result.get("success"):
            raise ControlsError(result.get("message", "Mode change failed"))
        return result

    async def gravity(self) -> dict[str, typing.Any]:
        """Switch to the local gravity mode."""
        return await self.mode("gravity")

    async def hold(self) -> dict[str, typing.Any]:
        """Request the local hold mode."""
        return await self.mode("hold")

    async def zero_torque(self) -> dict[str, typing.Any]:
        """Request the local zero torque mode."""
        return await self.mode("zero_torque")

    async def move(self, kind: str, *, duration_s: float | None = None,
                   request_id: str | None = None, **target: typing.Any) -> str:
        """Submit a native move and return its stable request ID, not completion.

        Args:
            kind: ``named``, ``gripper``, ``joints``, or ``pose``.
            duration_s: Optional native I2RT duration in seconds.
            request_id: Lowercase UUID hex to correlate an uncertain submission.
            **target: Kind-specific target fields.

        Returns:
            Request ID for ``wait`` or ``cancel``.
        """
        self._require_control()
        request_id = request_id or uuid.uuid4().hex
        args = {"request_id": request_id, "kind": kind, **target}
        if duration_s is not None:
            args["duration_s"] = duration_s
        try:
            result = await self._rpc("move.start", args, motion_id=request_id)
        except (OutcomeUnknown, asyncio.CancelledError):
            # The gateway may have accepted the move before its reply was lost.
            # Retain the ID even when this task is canceled during submission,
            # so context cleanup can cancel the original request without replay.
            self._active_moves.add(request_id)
            raise
        if not result.get("ok"):
            raise ControlsError(result.get("message", "Move rejected"))
        if result.get("state") not in _TERMINAL:
            self._active_moves.add(request_id)
        return request_id

    async def goto(self, name: str, *, duration_s: float | None = None) -> str:
        """Move to a saved named pose."""
        return await self.move("named", name=name, duration_s=duration_s)

    async def gripper(self, opening: float, *, duration_s: float | None = None) -> str:
        """Move the gripper to a normalized opening from zero to one."""
        return await self.move("gripper", opening=opening, duration_s=duration_s)

    async def joints(self, positions_rad: list[float], *, duration_s: float | None = None,
                     hold_on_success: bool = False) -> str:
        """Submit six absolute radians; optionally retain the confirmed endpoint.

        Returns a request ID. ``hold_on_success`` requires a supporting gateway
        and native controls worker; its default preserves the existing behavior.
        """
        if type(hold_on_success) is not bool:
            raise ValueError("hold_on_success must be a boolean")
        target = {"joints_rad": positions_rad}
        if hold_on_success:
            target["hold_on_success"] = True
        return await self.move("joints", duration_s=duration_s, **target)

    async def _wait_confirmed(self, request_id: str, timeout: float) -> dict[str, typing.Any]:
        result = await self.wait(request_id, timeout=timeout)
        if (result.get("ok") is not True or result.get("state") != "succeeded"
                or result.get("confirmed") is not True):
            raise ControlsError(f"Move {request_id} did not confirm successful arrival")
        return result

    async def move_joints(self, positions: typing.Sequence[float], *, degrees: bool = False,
                          duration_s: float = 2, timeout: float = 30) -> dict[str, typing.Any]:
        """Move, wait for confirmed arrival, and keep holding the requested joints.

        Positions are six absolute radians, or degrees with ``degrees=True``.
        Returns the terminal move report. An unconfirmed or failed move raises;
        an uncertain outcome is never automatically resubmitted. Uses the current
        control session and the native worker's ``hold_on_success`` support.
        """
        joints = _positions(positions, degrees=degrees)
        duration_s = _number(duration_s, "duration_s", positive=True)
        timeout = _number(timeout, "timeout", positive=True)
        request_id = await self.joints(joints, duration_s=duration_s, hold_on_success=True)
        return await self._wait_confirmed(request_id, timeout)

    async def move_gripper(self, opening: float, *, duration_s: float = 1,
                           timeout: float = 30) -> dict[str, typing.Any]:
        """Move a normalized opening (0–1) and return its confirmed terminal report.

        The arm retains its existing controller target. This does not establish
        an arm hold if the arm was previously in gravity mode.
        """
        opening = _opening(opening)
        duration_s = _number(duration_s, "duration_s", positive=True)
        timeout = _number(timeout, "timeout", positive=True)
        request_id = await self.gripper(opening, duration_s=duration_s)
        return await self._wait_confirmed(request_id, timeout)

    async def move_to_pose(self, name: str, *, duration_s: float = 2,
                           timeout: float = 30) -> dict[str, typing.Any]:
        """Return to saved measured coordinates, then keep the arm held.

        Reads and validates the complete saved pose before moving. The arm and
        optional gripper move sequentially; ``duration_s`` and ``timeout`` apply
        to each move. Returns the final confirmed move report. If either move
        fails, no subsequent move is sent. This resolves the saved coordinates
        once and uses native endpoint hold, rather than capturing a later pose.
        """
        self._require_control()
        if not isinstance(name, str) or not name:
            raise ValueError("name must be a nonempty string")
        duration_s = _number(duration_s, "duration_s", positive=True)
        timeout = _number(timeout, "timeout", positive=True)
        saved = await self.get_pose(name)
        try:
            joints = _positions(saved.get("joints_rad"))
            has_gripper = saved.get("has_gripper")
            if type(has_gripper) is not bool:
                raise ValueError("has_gripper must be a boolean")
            opening = _opening(saved.get("gripper_opening")) if has_gripper else None
        except ValueError as error:
            raise ControlsError(f"Saved pose is invalid: {error}") from error
        result = await self.move_joints(joints, duration_s=duration_s, timeout=timeout)
        if opening is not None:
            result = await self.move_gripper(opening, duration_s=duration_s, timeout=timeout)
        return result

    async def pose(self, xyz: list[float], xyzw: list[float], *, duration_s: float | None = None) -> str:
        """Move to an XYZ meter and XYZW quaternion target."""
        return await self.move("pose", xyz=xyz, xyzw=xyzw, duration_s=duration_s)

    async def move_status(self, request_id: str) -> dict[str, typing.Any]:
        """Read a move's local lifecycle and measured endpoint result."""
        self._require_control()
        result = await self._rpc("move.status", {"request_id": request_id})
        if result.get("state") in _TERMINAL:
            self._active_moves.discard(request_id)
        return result

    async def cancel(self, request_id: str) -> dict[str, typing.Any]:
        """Request cancellation of one active local move."""
        self._require_control()
        result = await self._rpc("move.cancel", {"request_id": request_id})
        if result.get("state") in _TERMINAL:
            self._active_moves.discard(request_id)
        return result

    async def wait(self, request_id: str, *, timeout: float = 60) -> dict[str, typing.Any]:
        """Poll until the local move reaches a terminal state.

        Returns:
            Final report, including ``confirmed`` and endpoint errors. A
            successful action can still have ``confirmed=False``.
        """
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = await self.move_status(request_id)
            if result.get("state") in _TERMINAL:
                return result
            await asyncio.sleep(.1)
        raise OutcomeUnknown(request_id)

    async def close(self) -> None:
        """Cancel tracked moves, release remote ownership, and close the session."""
        if self.closed:
            return
        try:
            for camera in tuple(self._cameras):
                await camera.aclose()
            self._cameras.clear()
            for request_id in tuple(self._active_moves):
                await self.cancel(request_id)
                if request_id in self._active_moves:
                    await self.wait(request_id, timeout=5)
            if self._claimed and not self._active_moves:
                await self._rpc("control.release")
                self._claimed = False
        finally:
            self.closed = True
