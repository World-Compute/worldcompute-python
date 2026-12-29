"""The installed quickstart selects cells without using the older station route."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import pytest

from worldcompute import quickstart


class Cell:
    """Record only the operations that the quickstart should invoke."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.feedback_fresh = True

    async def status(self) -> dict:
        self.calls.append(("status",))
        if not self.feedback_fresh:
            return {"fresh": False, "age_s": {}}
        return {"fresh": True, "age_s": {"joints": 0.09, "gripper": 0.1, "control": 0.11},
                "joints": {"position_rad": [1.0, -0.2]},
                "gripper": {"opening": 0.5},
                "control": {"mode": "gravity", "active": True, "fault": ""}}

    async def poses(self) -> list[str]:
        self.calls.append(("poses",))
        return ["home"]

    async def goto(self, name: str, *, duration_s: float | None = None) -> str:
        self.calls.append(("goto", name, duration_s))
        return "move-id"

    async def wait(self, request_id: str) -> dict:
        self.calls.append(("wait", request_id))
        return {"state": "succeeded", "confirmed": False}


class Client:
    """Fake website login and broker cell discovery."""

    def __init__(self, **kwargs) -> None:
        self.options = kwargs
        self.access_token = None
        self.login_options: dict = {}
        self.logout_calls = 0
        self.cells_calls = 0
        self.selected: tuple[str, str] | None = None
        self.cell_session = Cell()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_errors):
        return None

    async def login(self, **kwargs):
        self.login_options = kwargs

    async def logout(self):
        self.logout_calls += 1

    async def cells(self) -> list[dict]:
        self.cells_calls += 1
        return [{"id": "yam-lab", "name": "YAM lab", "online": True}]

    @asynccontextmanager
    async def cell(self, cell_id: str, *, access: str):
        self.selected = (cell_id, access)
        yield self.cell_session

    def robot(self, *_args, **_kwargs):
        raise AssertionError("The cell quickstart must not use the SO100 station")


@pytest.mark.asyncio
async def test_quickstart_reads_broker_cell_by_default(monkeypatch, capsys) -> None:
    client = Client()
    monkeypatch.setattr(quickstart.worldcompute, "WorldCompute", lambda **kwargs: client)
    await quickstart.main(["--no-browser"])
    assert client.selected == ("yam-lab", "observe")
    assert client.login_options["physical"] is False
    assert client.login_options["force"] is False
    assert client.cell_session.calls == [("status",), ("poses",)]
    output = capsys.readouterr().out
    assert "YAM lab" in output
    assert "Status: fresh (joints=0.09s, gripper=0.10s, control=0.11s)" in output
    assert "joints rad: [1.000, -0.200]" in output
    assert "gripper opening: 0.500" in output
    assert "mode: gravity; active: True; fault: none" in output
    assert '"position_rad"' not in output


@pytest.mark.asyncio
async def test_verbose_quickstart_keeps_full_status_json(monkeypatch, capsys) -> None:
    client = Client()
    monkeypatch.setattr(quickstart.worldcompute, "WorldCompute", lambda **kwargs: client)

    await quickstart.main(["--verbose"])

    output = capsys.readouterr().out
    assert 'Status: {' in output
    assert '"position_rad"' in output
    assert '"fresh": true' in output


@pytest.mark.asyncio
async def test_explicit_pose_requests_cell_control(monkeypatch) -> None:
    client = Client()
    monkeypatch.setattr(quickstart.worldcompute, "WorldCompute", lambda **kwargs: client)
    await quickstart.main(["--cell", "yam-lab", "--goto", "home", "--duration", "5"])
    assert client.selected == ("yam-lab", "control")
    assert client.login_options["physical"] is True
    assert client.cell_session.calls == [("status",), ("poses",), ("goto", "home", 5),
                                         ("wait", "move-id")]


@pytest.mark.asyncio
async def test_explicit_access_token_skips_login_without_reauth(monkeypatch) -> None:
    client = Client()
    client.access_token = "explicit-token"
    monkeypatch.setattr(quickstart.worldcompute, "WorldCompute", lambda **kwargs: client)

    await quickstart.main([])

    assert client.login_options == {}
    assert client.selected == ("yam-lab", "observe")


@pytest.mark.asyncio
async def test_reauth_overrides_explicit_access_token(monkeypatch) -> None:
    client = Client()
    client.access_token = "explicit-token"
    monkeypatch.setattr(quickstart.worldcompute, "WorldCompute", lambda **kwargs: client)

    await quickstart.main(["--reauth", "--no-browser"])

    assert client.login_options["force"] is True
    assert client.login_options["open_browser"] is False
    assert client.selected == ("yam-lab", "observe")


@pytest.mark.asyncio
async def test_logout_exits_before_cell_access(monkeypatch, capsys) -> None:
    client = Client()
    client.access_token = "explicit-token"
    monkeypatch.setattr(quickstart.worldcompute, "WorldCompute", lambda **kwargs: client)

    await quickstart.main(["--logout"])

    assert client.logout_calls == 1
    assert client.login_options == {}
    assert client.cells_calls == 0
    assert client.selected is None
    assert "Saved World Compute login removed." in capsys.readouterr().out


@pytest.mark.asyncio
async def test_duration_requires_a_pose() -> None:
    with pytest.raises(SystemExit):
        await quickstart.main(["--duration", "5"])


@pytest.mark.asyncio
async def test_quickstart_reports_stale_driver_before_querying_poses(monkeypatch) -> None:
    client = Client()
    client.cell_session.feedback_fresh = False
    monkeypatch.setattr(quickstart.worldcompute, "WorldCompute", lambda **kwargs: client)

    with pytest.raises(quickstart.worldcompute.ControlsError, match="ROS feedback is stale"):
        await quickstart.main(["--cell", "yam-lab", "--no-browser"])

    assert client.cell_session.calls == [("status",)]


def test_cli_hides_livekit_warnings_but_keeps_errors_and_restores_level(monkeypatch, caplog) -> None:
    logger = logging.getLogger("livekit")

    async def fake_main() -> None:
        logger.warning("repeated codec warning")
        logger.error("connection failed")

    monkeypatch.setattr(quickstart, "main", fake_main)
    monkeypatch.setattr(quickstart.sys, "argv", ["worldcompute-quickstart"])
    with caplog.at_level(logging.DEBUG, logger="livekit"):
        before = logger.level
        quickstart.run()
        assert logger.level == before

    assert "repeated codec warning" not in caplog.text
    assert "connection failed" in caplog.text


def test_verbose_cli_keeps_livekit_warnings(monkeypatch, caplog) -> None:
    logger = logging.getLogger("livekit")

    async def fake_main() -> None:
        logger.warning("diagnostic warning")

    monkeypatch.setattr(quickstart, "main", fake_main)
    monkeypatch.setattr(quickstart.sys, "argv", ["worldcompute-quickstart", "--verbose"])
    with caplog.at_level(logging.DEBUG, logger="livekit"):
        before = logger.level
        quickstart.run()
        assert logger.level == before

    assert "diagnostic warning" in caplog.text
