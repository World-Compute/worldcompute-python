"""Completion-oriented commands use one session and never replay uncertain moves."""

from __future__ import annotations

import asyncio
import copy
import json
import math
from datetime import datetime, timedelta, timezone

import pytest

from worldcompute import CellSession, ControlsError, OutcomeUnknown


class Participant:
    def __init__(self):
        self.calls = []
        self.starts = []
        self.reports = []
        self.results = {}
        self.pose = {"success": True, "joints_rad": [0.1] * 6,
                     "has_gripper": True, "gripper_opening": 0.8}
        self.submission = "normal"
        self.submitted = asyncio.Event()

    async def perform_rpc(self, **kwargs):
        assert kwargs["destination_identity"] == "simulation-station"
        payload = json.loads(kwargs["payload"])
        self.calls.append(payload)
        operation, args = payload["operation"], payload["args"]
        if operation == "move.start":
            self.starts.append(args)
            request_id = args["request_id"]
            self.results[request_id] = (self.reports.pop(0) if self.reports else
                                       {"ok": True, "state": "succeeded", "confirmed": True})
            self.submitted.set()
            if self.submission == "lost":
                raise TimeoutError("response lost")
            if self.submission == "pending":
                await asyncio.Future()
            result = {"ok": True, "state": "queued"}
        elif operation == "move.status":
            result = self.results[args["request_id"]]
        elif operation == "move.cancel":
            result = {"ok": True, "state": "canceled"}
        elif operation == "poses.get":
            result = self.pose
        else:
            result = {"success": True}
        return json.dumps({"ok": True, "result": result})


async def connected():
    participant = Participant()
    grant = {"cell_id": "yam-sim", "access": "control", "permission": "test-permission",
             "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()}
    cell = CellSession(participant, "simulation-station", grant)
    await cell.claim()
    return cell, participant


async def test_commands_wait_on_one_claim_and_keep_native_joint_target():
    cell, participant = await connected()
    assert (await cell.move_joints([-90, 0, 45, 0, 0, 0], degrees=True))["confirmed"]
    await cell.move_gripper(0.8)
    await cell.move_to_pose("saved")
    await cell.close()
    operations = [call["operation"] for call in participant.calls]
    assert operations == ["control.claim", "move.start", "move.status", "move.start", "move.status",
                          "poses.get", "move.start", "move.status", "move.start", "move.status",
                          "control.release"]
    assert participant.starts[0]["joints_rad"] == pytest.approx([-math.pi / 2, 0, math.pi / 4, 0, 0, 0])
    assert participant.starts[0]["duration_s"] == 2
    assert participant.starts[0]["hold_on_success"] is True
    assert participant.starts[1]["opening"] == 0.8
    assert participant.starts[1]["duration_s"] == 1
    assert participant.starts[2]["joints_rad"] == [0.1] * 6
    assert participant.starts[2]["hold_on_success"] is True
    assert len({args["request_id"] for args in participant.starts}) == 4
    assert not cell._active_moves


async def test_submission_api_default_is_unchanged_and_hold_is_explicit():
    cell, participant = await connected()
    first = await cell.joints([0.0] * 6)
    await cell.wait(first)
    second = await cell.joints([0.1] * 6, hold_on_success=True)
    await cell.wait(second)
    assert "hold_on_success" not in participant.starts[0]
    assert "duration_s" not in participant.starts[0]
    assert participant.starts[1]["hold_on_success"] is True
    with pytest.raises(ValueError, match="boolean"):
        await cell.joints([0.1] * 6, hold_on_success=1)
    assert len(participant.starts) == 2


@pytest.mark.parametrize("method,args,kwargs", [
    ("move_joints", ([0] * 5,), {}),
    ("move_joints", ([0, 0, 0, 0, 0, True],), {}),
    ("move_joints", ([math.nan] * 6,), {}),
    ("move_joints", ([math.inf] * 6,), {}),
    ("move_joints", ([10 ** 1000] * 6,), {}),
    ("move_joints", ("000000",), {}),
    ("move_joints", ([0] * 6,), {"degrees": 1}),
    ("move_joints", ([0] * 6,), {"duration_s": 0}),
    ("move_joints", ([0] * 6,), {"duration_s": True}),
    ("move_joints", ([0] * 6,), {"timeout": 0}),
    ("move_gripper", (True,), {}),
    ("move_gripper", (-0.01,), {}),
    ("move_gripper", (1.01,), {}),
    ("move_gripper", (math.nan,), {}),
    ("move_gripper", (0.8,), {"duration_s": math.inf}),
    ("move_gripper", (0.8,), {"timeout": True}),
    ("move_to_pose", ("saved",), {"duration_s": -1}),
    ("move_to_pose", ("saved",), {"timeout": math.inf}),
    ("move_to_pose", ("",), {}),
])
async def test_invalid_input_is_rejected_before_any_rpc(method, args, kwargs):
    cell, participant = await connected()
    with pytest.raises(ValueError):
        await getattr(cell, method)(*args, **kwargs)
    assert [call["operation"] for call in participant.calls] == ["control.claim"]


@pytest.mark.parametrize("report", [
    {"ok": True, "state": "succeeded", "confirmed": False},
    {"ok": True, "state": "aborted", "confirmed": True},
    {"ok": True, "state": "canceled", "confirmed": False},
    {"ok": False, "state": "succeeded", "confirmed": True},
])
async def test_unconfirmed_or_failed_joint_return_stops_before_gripper(report):
    cell, participant = await connected()
    participant.reports = [report]
    with pytest.raises(ControlsError, match="did not confirm"):
        await cell.move_to_pose("saved")
    assert [move["kind"] for move in participant.starts] == ["joints"]
    assert not cell._active_moves


@pytest.mark.parametrize("field,value", [
    ("joints_rad", [0] * 5),
    ("joints_rad", [0, 0, 0, 0, 0, True]),
    ("has_gripper", 1),
    ("has_gripper", None),
    ("gripper_opening", 1.1),
    ("gripper_opening", None),
])
async def test_complete_saved_pose_is_validated_before_joint_motion(field, value):
    cell, participant = await connected()
    participant.pose[field] = value
    with pytest.raises(ControlsError, match="Saved pose is invalid"):
        await cell.move_to_pose("bad")
    assert not participant.starts
    assert [call["operation"] for call in participant.calls] == ["control.claim", "poses.get"]


async def test_saved_pose_without_gripper_moves_only_arm():
    cell, participant = await connected()
    participant.pose = {"success": True, "joints_rad": [0] * 6, "has_gripper": False}
    result = await cell.move_to_pose("arm-only")
    assert result["confirmed"] is True
    assert [move["kind"] for move in participant.starts] == ["joints"]


async def test_unknown_submission_keeps_original_id_and_never_replays():
    cell, participant = await connected()
    participant.submission = "lost"
    with pytest.raises(OutcomeUnknown) as error:
        await cell.move_joints([0.1] * 6)
    assert error.value.request_id == participant.starts[0]["request_id"]
    await cell.close()
    assert len(participant.starts) == 1
    canceled = next(call for call in participant.calls if call["operation"] == "move.cancel")
    assert canceled["args"]["request_id"] == error.value.request_id


async def test_task_cancellation_during_submission_retains_id_for_cleanup():
    cell, participant = await connected()
    participant.submission = "pending"
    task = asyncio.create_task(cell.move_joints([0.1] * 6))
    await participant.submitted.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    request_id = participant.starts[0]["request_id"]
    assert cell._active_moves == {request_id}
    await cell.close()
    assert [call["operation"] for call in participant.calls] == [
        "control.claim", "move.start", "move.cancel", "control.release"]
    assert participant.calls[-2]["args"]["request_id"] == request_id


async def test_inputs_are_copied_and_timeout_keeps_move_available_for_cleanup(monkeypatch):
    cell, participant = await connected()
    positions = [0.1] * 6
    initial = copy.copy(positions)

    async def timeout(request_id, *, timeout):
        assert timeout == 0.2
        positions[:] = [0.2] * 6
        raise OutcomeUnknown(request_id)

    monkeypatch.setattr(cell, "wait", timeout)
    with pytest.raises(OutcomeUnknown):
        await cell.move_joints(positions, timeout=0.2)
    assert participant.starts[0]["joints_rad"] == initial
    await cell.close()
    assert len(participant.starts) == 1


async def test_closed_and_observer_sessions_cannot_submit_convenience_commands():
    cell, participant = await connected()
    cell.access = "observe"
    with pytest.raises(ControlsError, match="claim"):
        await cell.move_joints([0] * 6)
    cell.access = "control"
    await cell.close()
    with pytest.raises(ControlsError, match="claim|closed"):
        await cell.move_gripper(0.5)
    assert not participant.starts
