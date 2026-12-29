"""CLI scripts keep one real SDK session and clean up on failures or interrupts."""

from __future__ import annotations

import asyncio
import os
import pathlib
import signal
import subprocess
import sys
import time

import httpx
import pytest

from worldcompute import ControlsError, WorldCompute
from worldcompute import cli
from test_simple_simulation import HoldingServer


async def invoke(monkeypatch, server, arguments):
    constructors, logins = [], []
    async with httpx.AsyncClient(base_url="https://api.worldcompute.org",
                                 transport=httpx.MockTransport(server.respond)) as broker:
        def create(**kwargs):
            constructors.append(kwargs)
            wc = WorldCompute(access_token="test-only-token", broker_http=broker,
                              room_factory=server.room, **kwargs)

            async def login(**options):
                logins.append(options)
                return wc
            wc.login = login
            return wc

        monkeypatch.setattr(cli, "WorldCompute", create)
        await cli.execute(arguments)
    return constructors, logins


async def test_script_commands_use_one_connection_and_hold_saved_coordinates(monkeypatch, tmp_path, capsys):
    script = tmp_path / "demo.py"
    script.write_text('''
robot.move_joints([0, 34, 45, -23, 11, 6], degrees=True)
robot.move_gripper(0.8)
robot.save_pose("my-pose")
robot.move_joints([20, 34, 45, -23, 11, 6], degrees=True)
robot.move_to_pose("my-pose")
assert robot.status()["fresh"] is True
assert robot.info()["backend"] == "simulation"
assert "my-pose" in robot.poses()
assert robot.get_pose("my-pose")["has_gripper"] is True
print("My program finished")
''')
    server = HoldingServer()
    constructors, logins = await invoke(monkeypatch, server, ["run", str(script), "--cell", "yam-sim"])
    assert constructors == [{"broker_url": "https://api.worldcompute.org"}]
    assert logins == [{"open_browser": True, "force": False}]
    assert len(server.rooms) == 1 and server.rooms[0].disconnected
    operations = [call["operation"] for call in server.calls]
    assert operations.count("session.open") == operations.count("control.claim") == 1
    assert operations[-1] == "control.release"
    assert "mode.set" not in operations
    moves = [call["args"] for call in server.calls if call["operation"] == "move.start"]
    assert [move["kind"] for move in moves] == ["joints", "gripper", "joints", "joints", "gripper"]
    assert moves[-2]["joints_rad"] == server.saved["my-pose"]["joints_rad"]
    assert moves[-1]["opening"] == server.saved["my-pose"]["gripper_opening"]
    assert all(move.get("hold_on_success") for move in moves if move["kind"] == "joints")
    assert server.mode == "follow" and not server.gravity
    output = capsys.readouterr().out
    assert "My program finished" in output and "Finished. Control released." in output
    assert "test-only-token" not in output and "test-only-permission" not in output


async def test_script_arguments_sibling_imports_main_module_and_cwd(monkeypatch, tmp_path):
    neighbor = tmp_path / "wc_runner_neighbor.py"
    neighbor.write_text("answer = 42\n")
    script = tmp_path / "arguments.py"
    script.write_text('''
import os
import sys
from dataclasses import dataclass
import wc_runner_neighbor
assert __name__ == "__main__"
assert __file__ == sys.argv[0]
assert sys.argv[1:] == ["--speed", "2", "a b"]
assert wc_runner_neighbor.answer == 42
@dataclass
class Target:
    value: int = 3
assert Target().value == 3
print(os.getcwd())
robot.move_gripper(0.8)
''')
    before = sys.argv, sys.path[:], sys.modules["__main__"], pathlib.Path.cwd()
    server = HoldingServer()
    await invoke(monkeypatch, server, ["run", str(script), "--", "--speed", "2", "a b"])
    assert (sys.argv, sys.path, sys.modules["__main__"], pathlib.Path.cwd()) == before
    assert len(server.rooms) == 1 and server.moves == 1
    sys.modules.pop("wc_runner_neighbor", None)


@pytest.mark.parametrize("contents,missing", [("robot.move_gripper(0.8)\n", True), ("if broken syntax", False)])
async def test_file_checks_happen_before_login_or_connection(monkeypatch, tmp_path, contents, missing):
    script = tmp_path / "bad.py"
    if not missing:
        script.write_text(contents)

    def forbidden(**kwargs):
        raise AssertionError("Invalid scripts must not open a client")
    monkeypatch.setattr(cli, "WorldCompute", forbidden)
    with pytest.raises(SystemExit) as error:
        await cli.execute(["run", str(script)])
    assert error.value.code == 2


async def test_user_exception_preserved_and_no_later_command_sent(monkeypatch, tmp_path):
    script = tmp_path / "fail.py"
    script.write_text('robot.move_joints([0.1] * 6)\nraise RuntimeError("fix my script")\nrobot.move_gripper(0.8)\n')
    server = HoldingServer()
    with pytest.raises(RuntimeError, match="fix my script"):
        await invoke(monkeypatch, server, ["run", str(script)])
    assert server.moves == 1 and server.rooms[0].disconnected
    assert server.calls[-1]["operation"] == "control.release"


async def test_unconfirmed_move_does_not_run_next_statement(monkeypatch, tmp_path):
    script = tmp_path / "unconfirmed.py"
    script.write_text('robot.move_joints([0.1] * 6)\nrobot.save_pose("must-not-save")\n')
    server = HoldingServer()
    server.confirmed = False
    with pytest.raises(ControlsError, match="did not confirm"):
        await invoke(monkeypatch, server, ["run", str(script)])
    assert server.moves == 1 and not server.saved and server.rooms[0].disconnected


async def test_stale_feedback_does_not_execute_script(monkeypatch, tmp_path):
    script = tmp_path / "stale.py"
    script.write_text('raise AssertionError("must not execute")\n')
    server = HoldingServer()
    server.fresh = False
    with pytest.raises(ControlsError, match="stale"):
        await invoke(monkeypatch, server, ["run", str(script)])
    assert server.moves == 0 and server.rooms[0].disconnected


async def test_physical_discovery_target_is_rejected_before_connection(monkeypatch, tmp_path):
    class PhysicalServer(HoldingServer):
        def discovery(self):
            result = super().discovery()
            result["cells"][0]["sources"][0]["configurations"][0]["components"][0]["kind"] = "physical"
            return result

    script = tmp_path / "physical.py"
    script.write_text('raise AssertionError("must not execute")\n')
    server = PhysicalServer()
    with pytest.raises(ControlsError, match="simulated"):
        await invoke(monkeypatch, server, ["run", str(script)])
    assert not server.rooms and not server.moves


async def test_cancellation_cancels_original_submission_and_blocks_further_commands(monkeypatch, tmp_path):
    class WaitingServer(HoldingServer):
        def __init__(self):
            super().__init__()
            self.started = asyncio.Event()

        async def operation(self, payload):
            result = await super().operation(payload)
            if payload["operation"] == "move.start":
                self.started.set()
                await asyncio.Future()
            return result

    stopped = tmp_path / "stopped.txt"
    script = tmp_path / "interrupt.py"
    script.write_text(f'''
from pathlib import Path
try:
    robot.move_joints([0.1] * 6)
except BaseException:
    try:
        robot.move_gripper(0.8)
    except BaseException:
        Path({str(stopped)!r}).write_text("blocked")
''')
    server = WaitingServer()
    task = asyncio.create_task(invoke(monkeypatch, server, ["run", str(script)]))
    await asyncio.wait_for(server.started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(100):
        # The worker creates the file before write_text has written its content.
        # Existence alone can race the write on a busy CI runner.
        if stopped.exists() and stopped.read_text() == "blocked":
            break
        await asyncio.sleep(.01)
    assert stopped.read_text() == "blocked"
    assert server.moves == 1 and server.rooms[0].disconnected
    submitted = next(call["args"]["request_id"] for call in server.calls if call["operation"] == "move.start")
    cancelled = next(call["args"]["request_id"] for call in server.calls if call["operation"] == "move.cancel")
    assert submitted == cancelled
    assert server.calls[-1]["operation"] == "control.release"


async def test_script_exit_code_is_preserved_after_cleanup(monkeypatch, tmp_path):
    script = tmp_path / "exit.py"
    script.write_text("raise SystemExit(7)\n")
    server = HoldingServer()
    with pytest.raises(SystemExit) as error:
        await invoke(monkeypatch, server, ["run", str(script)])
    assert error.value.code == 7
    assert server.rooms[0].disconnected and server.calls[-1]["operation"] == "control.release"


async def test_login_and_discovery_do_not_open_a_room(monkeypatch, capsys):
    server = HoldingServer()
    constructors, logins = await invoke(monkeypatch, server, ["login", "--no-browser", "--reauth"])
    assert logins == [{"open_browser": False, "force": True}]
    assert constructors == [{"broker_url": "https://api.worldcompute.org"}]
    await invoke(monkeypatch, server, ["cells"])
    assert not server.rooms and not server.moves
    output = capsys.readouterr().out
    assert "Signed in to World Compute" in output
    assert "yam-sim" in output and "yam-simulation" in output and "ready (ready)" in output


async def test_broker_environment_and_explicit_override(monkeypatch):
    server = HoldingServer()
    monkeypatch.setenv("WC_BROKER_URL", "https://environment.test")
    constructors, _ = await invoke(monkeypatch, server, ["login"])
    assert constructors == [{"broker_url": "https://environment.test"}]
    constructors, _ = await invoke(monkeypatch, server, ["login", "--broker-url", "https://override.test"])
    assert constructors == [{"broker_url": "https://override.test"}]


@pytest.mark.parametrize("arguments", [["--help"], ["run", "--help"], ["--version"]])
async def test_help_and_version_are_offline(monkeypatch, arguments):
    def forbidden(**kwargs):
        raise AssertionError("Help must not initialize a client")
    monkeypatch.setattr(cli, "WorldCompute", forbidden)
    with pytest.raises(SystemExit) as error:
        await cli.execute(arguments)
    assert error.value.code == 0


@pytest.mark.skipif(os.name == "nt", reason="SIGINT semantics differ on Windows")
def test_ctrl_c_exits_even_when_user_code_is_sleeping(tmp_path):
    ready, cleanup = tmp_path / "ready", tmp_path / "cleanup"
    script = tmp_path / "sleep.py"
    script.write_text(f"import time\nfrom pathlib import Path\nPath({str(ready)!r}).touch()\nwhile True: time.sleep(60)\n")
    bootstrap = tmp_path / "bootstrap.py"
    bootstrap.write_text(f'''
from contextlib import asynccontextmanager
from pathlib import Path
from worldcompute import cli
from test_simulation_roundtrip import Server
class Cell:
    async def status(self): return {{"fresh": True}}
class WC:
    def __init__(self, **kwargs): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def login(self, **kwargs): pass
    async def discover(self, **kwargs): return Server().discovery()
    @asynccontextmanager
    async def connect(self, *args, **kwargs):
        try: yield Cell()
        finally: Path({str(cleanup)!r}).touch()
cli.WorldCompute = WC
raise SystemExit(cli.main(["run", {str(script)!r}]))
''')
    root = pathlib.Path(__file__).parents[1]
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join((str(root / "src"), str(root / "tests")))}
    process = subprocess.Popen([sys.executable, str(bootstrap)], env=environment,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.01)
        assert ready.exists()
        process.send_signal(signal.SIGINT)
        stdout, stderr = process.communicate(timeout=5)
        assert process.returncode == 130, (stdout, stderr)
        assert cleanup.exists() and "Stopped." in stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)
