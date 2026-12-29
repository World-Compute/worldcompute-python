"""Exercise the editable demo through real SDK admission and session cleanup."""

import importlib.util
from pathlib import Path

import httpx
import pytest

from worldcompute import ControlsError, WorldCompute
from test_simulation_roundtrip import Server


_SPEC = importlib.util.spec_from_file_location(
    "simple_simulation", Path(__file__).parents[1] / "examples" / "simple_simulation.py")
assert _SPEC is not None and _SPEC.loader is not None
example = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(example)


class HoldingServer(Server):
    async def operation(self, payload):
        result = await super().operation(payload)
        if payload["operation"] == "move.status":
            target = self.pending[payload["args"]["request_id"]]
            if self.confirmed and target.get("hold_on_success") is True:
                self.mode, self.gravity = "follow", False
        return result


async def run_demo(monkeypatch, server):
    async with httpx.AsyncClient(base_url="https://api.worldcompute.org",
                                 transport=httpx.MockTransport(server.respond)) as broker:
        def create(**kwargs):
            assert kwargs["broker_url"] == "https://api.worldcompute.org"
            return WorldCompute(access_token="test-only-token", broker_http=broker,
                                room_factory=server.room, **kwargs)

        monkeypatch.setattr(example, "WorldCompute", create)
        await example.main()


async def test_whole_program_uses_one_connection_and_leaves_saved_pose_held(monkeypatch, capsys):
    server = HoldingServer()
    server.saved["existing"] = {"joints_rad": [0] * 6, "has_gripper": False}
    await run_demo(monkeypatch, server)
    assert len(server.rooms) == 1 and server.rooms[0].disconnected
    assert server.rooms[0].access == "control"
    operations = [call["operation"] for call in server.calls]
    assert operations.count("session.open") == operations.count("control.claim") == 1
    assert operations[-1] == "control.release"
    assert "mode.set" not in operations  # Never recapture a potentially drifted pose.
    moves = [call["args"] for call in server.calls if call["operation"] == "move.start"]
    assert [move["kind"] for move in moves] == ["joints", "gripper", "joints", "joints", "gripper"]
    assert all(move["hold_on_success"] for move in moves if move["kind"] == "joints")
    assert len({move["request_id"] for move in moves}) == 5
    assert server.saved["existing"] == {"joints_rad": [0] * 6, "has_gripper": False}
    names = [name for name in server.saved if name != "existing"]
    assert len(names) == 1 and len(names[0]) <= 40
    saved = server.saved[names[0]]
    assert moves[-2]["joints_rad"] == saved["joints_rad"]
    assert moves[-1]["opening"] == saved["gripper_opening"]
    assert server.mode == "follow" and not server.gravity
    output = capsys.readouterr().out
    assert "Returned to the saved pose. Holding." in output
    assert "Control released." in output
    assert "test-only-token" not in output and "test-only-permission" not in output


async def test_unconfirmed_move_stops_before_gripper_or_save(monkeypatch, capsys):
    server = HoldingServer()
    server.confirmed = False
    with pytest.raises(ControlsError):
        await run_demo(monkeypatch, server)
    assert server.moves == 1 and not server.saved
    assert server.rooms[0].disconnected
    assert server.calls[-1]["operation"] == "control.release"
    assert "Holding." not in capsys.readouterr().out


async def test_stale_initial_feedback_sends_no_motion(monkeypatch):
    server = HoldingServer()
    server.fresh = False
    with pytest.raises(ControlsError, match="stale"):
        await run_demo(monkeypatch, server)
    assert not server.moves and not server.saved
    assert server.rooms[0].disconnected
    assert server.calls[-1]["operation"] == "control.release"
