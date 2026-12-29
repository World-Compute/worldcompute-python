"""Run the simulation example over the real SDK with isolated broker/LiveKit doubles."""

from __future__ import annotations

import copy
import datetime
import importlib.util
import json
import pathlib
import sys
import uuid

import httpx
import pytest
import worldcompute


_SPEC = importlib.util.spec_from_file_location(
    "simulation_roundtrip_example", pathlib.Path(__file__).parents[1] / "examples" / "simulation_roundtrip.py")
assert _SPEC is not None and _SPEC.loader is not None
example = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = example
_SPEC.loader.exec_module(example)


class Server:
    """One simulated runtime shared by independent operator room connections."""

    def __init__(self) -> None:
        self.runtime_id = uuid.uuid4().hex
        self.backend = "simulation"
        self.device_id = "yam-sim"
        self.fresh = True
        self.active = True
        self.opening = 0.5
        self.positions = [0.2, 0.6, 0.8, -0.4, 0.2, 0.1]
        self.saved: dict[str, dict] = {}
        self.calls: list[dict] = []
        self.rooms: list[Room] = []
        self.pending: dict[str, dict] = {}
        self.confirmed = True
        self.fail_submission = False
        self.stale_after_move = False
        self.restart_on_control = False
        self.moves = 0
        self.mode = "gravity"
        self.gravity = True
        self.reject_hold = False
        self.ignore_hold = False
        self.hold_feedback_mode = "follow"
        self.hold_feedback_gravity = False
        self.release_to_gravity = False
        self.opening_drift_on_release = 0.0

    def room(self):
        room = Room(self)
        self.rooms.append(room)
        return room

    def selection(self):
        return {"host_id": "gpu-pc", "cell_id": "yam-sim", "configuration_id": "yam-simulation",
                "configuration_revision": "sha256:" + "2" * 64, "target_id": "simulation",
                "runtime_id": self.runtime_id}

    def discovery(self):
        return {"schema_version": 2, "cells": [{
            "id": "yam-sim", "name": "YAM simulation", "access": "control", "sources": [{
                "host_id": "gpu-pc", "status": "ok", "checked_at": "2026-12-26T00:00:00Z",
                "loaded_at": "2026-12-26T00:00:00Z", "catalog_revision": "sha256:" + "1" * 64,
                "configurations": [{"id": "yam-simulation", "name": "YAM simulation", "description": "",
                    "revision": "sha256:" + "2" * 64,
                    "components": [{"id": "arm", "kind": "simulated"}],
                    "execution_targets": [{"id": "simulation", "component_ids": ["arm"],
                        "readiness": {"state": "ready", "reason": "ready", "fresh": True,
                            "observed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                            "age_s": .1, "max_age_s": 10, "runtime_id": self.runtime_id,
                            "configuration_revision": "sha256:" + "2" * 64, "admission": "not_reserved",
                            "checks": dict.fromkeys(("physics_running", "controls_fresh",
                                                     "gateway_connected", "control_available"), True)}}]}]}]}]}

    def respond(self, request):
        assert request.headers["authorization"] == "Bearer test-only-token"
        if request.url.path == "/v2/discovery":
            return httpx.Response(200, json=self.discovery())
        assert request.url.path == "/v2/cells/yam-sim/access"
        body = json.loads(request.content)
        assert body["selection"] == self.selection()
        access = body["access"]
        station = f"wc-cell-yam-sim-{self.runtime_id}"
        return httpx.Response(200, json={
            "schema_version": 2, "backend": "simulation", "selection": self.selection(), "station": station,
            "cell_id": "yam-sim", "access": access, "permission": "test-only-permission",
            "expires_at": (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=5)).isoformat(),
            "livekit": {"url": "wss://live.test", "room": station, "identity": "operator",
                        "token": access + "-test-token"}})

    async def operation(self, payload: dict) -> dict:
        assert payload["permission"] == "test-only-permission"
        self.calls.append(payload)
        operation, args = payload["operation"], payload["args"]
        if operation == "session.open":
            return {"backend": self.backend, "selection": self.selection()}
        if operation == "device.info":
            return {"backend": self.backend, "device_id": self.device_id, "runtime_id": self.runtime_id,
                    "active": self.active, "model": "yam"}
        if operation == "status.get":
            return {"fresh": self.fresh and not (self.stale_after_move and self.moves),
                    "age_s": {"joints": 0.05, "gripper": 0.05, "control": 0.05},
                    "joints": {"name": [f"joint{i}" for i in range(1, 7)], "position_rad": self.positions},
                    "gripper": {"opening": self.opening, "enabled": True},
                    "control": {"active": self.active, "device_id": self.device_id, "fault": "",
                                "mode": self.mode, "gravity": self.gravity}}
        if operation == "mode.set":
            assert args["mode"] == "hold"
            if self.reject_hold:
                return {"success": False, "message": "test-only hold rejected"}
            if not self.ignore_hold:
                self.mode, self.gravity = self.hold_feedback_mode, self.hold_feedback_gravity
            return {"success": True}
        if operation == "control.release":
            if self.release_to_gravity:
                self.mode, self.gravity = "gravity", True
            self.opening += self.opening_drift_on_release
            return {"success": True}
        if operation == "poses.list":
            return {"success": True, "names": list(self.saved)}
        if operation == "poses.save":
            self.saved[args["name"]] = {"joints_rad": list(self.positions), "has_gripper": True,
                                         "gripper_opening": self.opening}
            return {"success": True}
        if operation == "poses.get":
            return {"success": True, "name": args["name"], **self.saved[args["name"]]}
        if operation == "move.start":
            self.moves += 1
            self.pending[args["request_id"]] = args
            if args["kind"] != "gripper":
                self.mode, self.gravity = "follow", False
            if self.fail_submission:
                raise TimeoutError("test-only lost reply")
            return {"ok": True, "state": "queued"}
        if operation == "move.status":
            target = self.pending[args["request_id"]]
            if self.confirmed:
                if target["kind"] == "joints":
                    self.positions = [value + 0.001 for value in target["joints_rad"]]
                elif target["kind"] == "gripper":
                    self.opening = target["opening"] - 0.001
                else:
                    saved = self.saved[target["name"]]
                    self.positions = list(saved["joints_rad"])
                    self.opening = saved["gripper_opening"]
            # Native joint/named moves restore gravity after completion. Gripper
            # moves retain the arm mode established by the preceding hold.
            if target["kind"] != "gripper":
                self.mode, self.gravity = "gravity", True
            return {"ok": True, "state": "succeeded", "confirmed": self.confirmed}
        if operation == "move.cancel":
            return {"ok": True, "state": "canceled"}
        return {"success": True}


class Room:
    def __init__(self, server: Server) -> None:
        self.server = server
        self.station = f"wc-cell-yam-sim-{server.runtime_id}"
        self.remote_participants = {self.station: object()}
        self.local_participant = self
        self.disconnected = False
        self.access = ""

    async def connect(self, url, token, *, options):
        assert options.auto_subscribe is False
        assert url == "wss://live.test"
        self.access = token.split("-", 1)[0]
        if self.access == "control" and self.server.restart_on_control:
            self.server.runtime_id = uuid.uuid4().hex

    async def disconnect(self):
        self.disconnected = True

    async def perform_rpc(self, **kwargs):
        assert kwargs["destination_identity"] == self.station
        assert kwargs["method"] == "wc.cell.v2"
        payload = json.loads(kwargs["payload"])
        assert payload["version"] == 2
        result = await self.server.operation(payload)
        return json.dumps({"ok": True, "result": result})


async def run_example(monkeypatch, server: Server, argv: list[str] | None = None) -> None:
    constructor = worldcompute.WorldCompute
    async with httpx.AsyncClient(base_url="https://broker.test", transport=httpx.MockTransport(server.respond)) as broker:
        def create(**kwargs):
            return constructor(access_token="test-only-token", broker_url=kwargs["broker_url"] or "https://broker.test",
                               broker_http=broker, room_factory=server.room)
        monkeypatch.setattr(example.worldcompute, "WorldCompute", create)
        await example.main([] if argv is None else argv)


@pytest.mark.asyncio
async def test_real_sdk_roundtrip_uses_measured_saved_pose_and_releases(monkeypatch, capsys):
    server = Server()
    await run_example(monkeypatch, server, ["--name", "acceptance"])
    assert server.moves == 5
    saved = server.saved["acceptance"]
    assert saved["joints_rad"] != [0.28, 0.6, 0.84, -0.4, 0.2, 0.1]
    assert server.positions == saved["joints_rad"]
    assert server.opening == saved["gripper_opening"]
    assert [room.access for room in server.rooms] == ["observe", "control", "observe"]
    assert all(room.disconnected for room in server.rooms)
    assert server.mode == "follow" and server.gravity is False
    operations = [call["operation"] for call in server.calls]
    assert operations.index("device.info") < operations.index("control.claim")
    assert operations.count("mode.set") == 3
    release = operations.index("control.release")
    final_hold = max(i for i, operation in enumerate(operations) if operation == "mode.set")
    assert final_hold < release < operations.index("session.open", release)
    assert "status.get" in operations[release + 1:]
    assert operations.count("control.claim") == 1
    output = capsys.readouterr().out
    assert "Selected: gpu-pc/yam-sim/yam-simulation/simulation" in output
    assert "PASS: measured return" in output
    assert "held" in output
    assert "test-only-token" not in output and "test-only-permission" not in output


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("backend", "physical"), ("backend", None),
                                        ("device_id", "yam"), ("active", False),
                                        ("fresh", False), ("runtime_id", "")])
async def test_failed_preflight_never_claims_control_or_moves(monkeypatch, field, value):
    server = Server()
    setattr(server, field, value)
    with pytest.raises(worldcompute.ControlsError):
        await run_example(monkeypatch, server)
    assert server.moves == 0
    assert not any(call["operation"] == "control.claim" for call in server.calls)
    assert len(server.rooms) <= 1 and all(room.disconnected for room in server.rooms)


@pytest.mark.asyncio
async def test_unconfirmed_terminal_result_prevents_save_and_later_moves(monkeypatch):
    server = Server()
    server.confirmed = False
    with pytest.raises(worldcompute.ControlsError, match="was not confirmed"):
        await run_example(monkeypatch, server)
    assert server.moves == 1 and not server.saved
    assert server.calls[-1]["operation"] == "control.release"
    assert not any(call["operation"] == "mode.set" for call in server.calls)
    assert all(room.disconnected for room in server.rooms)


@pytest.mark.asyncio
async def test_lost_submission_uses_sdk_cancel_before_release_without_replay(monkeypatch):
    server = Server()
    server.fail_submission = True
    with pytest.raises(worldcompute.OutcomeUnknown):
        await run_example(monkeypatch, server)
    assert server.moves == 1 and not server.saved
    assert [call["operation"] for call in server.calls][-2:] == ["move.cancel", "control.release"]
    assert not any(call["operation"] == "mode.set" for call in server.calls)
    assert all(room.disconnected for room in server.rooms)


@pytest.mark.asyncio
async def test_stale_feedback_after_first_move_stops_before_hold_or_capture(monkeypatch):
    server = Server()
    server.stale_after_move = True
    with pytest.raises(worldcompute.ControlsError, match="feedback is stale"):
        await run_example(monkeypatch, server)
    assert server.moves == 1 and not server.saved
    assert not any(call["operation"] == "mode.set" for call in server.calls)


@pytest.mark.asyncio
async def test_changed_runtime_between_observation_and_claim_cannot_move(monkeypatch):
    server = Server()
    server.restart_on_control = True
    with pytest.raises(worldcompute.ControlsError, match="mismatched runtime"):
        await run_example(monkeypatch, server)
    assert server.moves == 0 and not server.saved
    assert server.calls[-1]["operation"] == "session.open"
    assert not any(call["operation"] == "control.claim" for call in server.calls)
    assert all(room.disconnected for room in server.rooms)


@pytest.mark.asyncio
async def test_return_after_restart_reads_persisted_measurement(monkeypatch, capsys):
    server = Server()
    original = {"joints_rad": [0.281, 0.601, 0.841, -0.399, 0.201, 0.101],
                "has_gripper": True, "gripper_opening": 0.649}
    server.saved["persisted"] = copy.deepcopy(original)
    await run_example(monkeypatch, server, ["--return", "persisted", "--previous-runtime", uuid.uuid4().hex])
    assert server.moves == 1
    assert server.saved["persisted"] == original
    assert server.positions == original["joints_rad"]
    assert server.opening == original["gripper_opening"]
    assert server.mode == "follow" and server.gravity is False
    assert [room.access for room in server.rooms] == ["observe", "control", "observe"]
    assert all(room.disconnected for room in server.rooms)
    assert sum(call["operation"] == "mode.set" for call in server.calls) == 1
    output = capsys.readouterr().out
    assert "different simulation runtime" in output and "held" in output


def return_server() -> Server:
    server = Server()
    server.saved["persisted"] = {"joints_rad": [0.281, 0.601, 0.841, -0.399, 0.201, 0.101],
                                 "has_gripper": True, "gripper_opening": 0.649}
    return server


def immediate_confirmation_deadline(monkeypatch):
    """Exercise the real feedback checks once without waiting for a known failure."""
    confirm = example.confirm_feedback

    async def bounded(cell, device_id, runtime_id, target, timeout, **kwargs):
        return await confirm(cell, device_id, runtime_id, target, 0, **kwargs)

    monkeypatch.setattr(example, "confirm_feedback", bounded)


@pytest.mark.asyncio
async def test_return_hold_rejection_releases_without_success_or_retry(monkeypatch, capsys):
    server = return_server()
    server.reject_hold = True
    with pytest.raises(worldcompute.ControlsError, match="hold rejected"):
        await run_example(monkeypatch, server, ["--return", "persisted"])
    assert server.moves == 1
    assert [room.access for room in server.rooms] == ["observe", "control"]
    assert all(room.disconnected for room in server.rooms)
    assert server.calls[-1]["operation"] == "control.release"
    assert sum(call["operation"] == "mode.set" for call in server.calls) == 1
    assert "PASS: measured return" not in capsys.readouterr().out


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("ignore_hold", True),
    ("hold_feedback_mode", "gravity"),
    ("hold_feedback_mode", None),
    ("hold_feedback_gravity", True),
    ("hold_feedback_gravity", None),
])
async def test_hold_acknowledgment_requires_complete_hold_feedback(monkeypatch, capsys, field, value):
    server = return_server()
    setattr(server, field, value)
    immediate_confirmation_deadline(monkeypatch)
    with pytest.raises(worldcompute.ControlsError):
        await run_example(monkeypatch, server, ["--return", "persisted"])
    assert server.moves == 1
    assert [room.access for room in server.rooms] == ["observe", "control"]
    assert all(room.disconnected for room in server.rooms)
    assert server.calls[-1]["operation"] == "control.release"
    assert sum(call["operation"] == "mode.set" for call in server.calls) == 1
    assert "PASS: measured return" not in capsys.readouterr().out


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("release_to_gravity", True),
    ("opening_drift_on_release", .1),
])
async def test_post_release_observer_rejects_lost_hold_or_gripper_drift(monkeypatch, capsys, field, value):
    server = return_server()
    setattr(server, field, value)
    immediate_confirmation_deadline(monkeypatch)
    with pytest.raises(worldcompute.ControlsError):
        await run_example(monkeypatch, server, ["--return", "persisted"])
    assert server.moves == 1
    assert [room.access for room in server.rooms] == ["observe", "control", "observe"]
    assert all(room.disconnected for room in server.rooms)
    operations = [call["operation"] for call in server.calls]
    assert operations.count("control.claim") == 1
    assert operations.count("mode.set") == 1
    assert "status.get" in operations[operations.index("control.release") + 1:]
    assert "PASS: measured return" not in capsys.readouterr().out


@pytest.mark.asyncio
async def test_same_runtime_after_requested_restart_never_claims(monkeypatch):
    server = Server()
    with pytest.raises(worldcompute.ControlsError, match="did not change"):
        await run_example(monkeypatch, server, ["--return", "persisted", "--previous-runtime", server.runtime_id])
    assert server.moves == 0
    assert not any(call["operation"] == "control.claim" for call in server.calls)


@pytest.mark.asyncio
async def test_duplicate_pose_name_never_claims_or_overwrites(monkeypatch):
    server = Server()
    server.saved["duplicate"] = {"joints_rad": [0.1] * 6, "has_gripper": True, "gripper_opening": 0.4}
    original = copy.deepcopy(server.saved)
    with pytest.raises(worldcompute.ControlsError, match="already exists"):
        await run_example(monkeypatch, server, ["--name", "duplicate"])
    assert server.saved == original and server.moves == 0
    assert not any(call["operation"] == "control.claim" for call in server.calls)


@pytest.mark.asyncio
async def test_incomplete_saved_pose_cannot_trigger_return(monkeypatch):
    server = Server()
    server.saved["incomplete"] = {"joints_rad": [0.1] * 6, "has_gripper": False}
    with pytest.raises(worldcompute.ControlsError, match="gripper opening"):
        await run_example(monkeypatch, server, ["--return", "incomplete"])
    assert server.moves == 0


@pytest.mark.parametrize("arguments", [["--duration", "nan"], ["--duration", "0"],
                                       ["--name", "bad/name"], ["--return", "home", "--name", "new"],
                                       ["--previous-runtime", uuid.uuid4().hex]])
@pytest.mark.asyncio
async def test_invalid_cli_never_constructs_client(monkeypatch, arguments):
    def forbidden(**kwargs):
        raise AssertionError("Client construction is not allowed")
    monkeypatch.setattr(example.worldcompute, "WorldCompute", forbidden)
    with pytest.raises(SystemExit) as failure:
        await example.main(arguments)
    assert failure.value.code == 2
