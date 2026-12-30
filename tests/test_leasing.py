"""Ordinary Python lease programs against isolated HTTP and LiveKit doubles."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from worldcompute import Cell, ControlsError, Mode, WorldCompute, YAM
from worldcompute import leasing
from worldcompute.selection import validate_lease_binding
from test_simple_simulation import HoldingServer


class LeaseServer(HoldingServer):
    def __init__(self):
        super().__init__()
        self.requests = []
        self.id = None
        self.name = "arm"
        self.binding = {"host_id": "gpu-pc", "cell_id": "yam-sim", "configuration_id": "yam-simulation"}
        self.state = "ready"
        self.generation = 1
        self.viewer = False
        self.ready_after = 0
        self.status_reads = 0
        self.expires = datetime.now(timezone.utc) + timedelta(seconds=60)
        self.renew_after = 20
        self.renewed = threading.Event()
        self.renew_count = 0
        self.renew_error = False
        self.renew_substitution = None
        self.create_timeout = False
        self.bad_view = None
        self.bad_handshake = False
        self.permissions = {}
        self.raw_calls = []
        self.http = None

    def selection(self):
        return {**super().selection(), **self.binding}

    def room(self):
        room = super().room()
        room.station = f"wc-cell-{self.binding['cell_id']}-{self.runtime_id}"
        room.remote_participants = {room.station: object()}
        return room

    def view(self):
        result = {
            "schema_version": 1, "id": self.id, "state": self.state, "reason": None,
            "selection": self.selection() if self.state == "ready" else None,
            "robots": [{"name": self.name, "kind": "yam", "component_id": "arm"}],
            "playground_url": f"https://broker.test/playground/sessions/{self.id}",
            "expires_at": self.expires.isoformat(), "renew_after_s": self.renew_after,
            "generation": self.generation, "viewer_connected": self.viewer,
        }
        if self.bad_view:
            result.update(self.bad_view)
        return result

    def respond(self, request):
        self.requests.append(request)
        assert request.headers["authorization"] == "Bearer test-only-token"
        path = request.url.path
        if path == "/v2/sessions":
            assert request.method == "POST"
            self.id = request.headers["idempotency-key"]
            body = json.loads(request.content)
            assert body == {**self.binding, "target_id": "simulation",
                            "robots": [{"name": self.name, "kind": "yam"}], "ttl_s": 60}
            if self.create_timeout:
                raise httpx.ReadTimeout("test lost create reply", request=request)
            return httpx.Response(201, json=self.view())
        assert path.startswith(f"/v2/sessions/{self.id}")
        suffix = path.removeprefix(f"/v2/sessions/{self.id}")
        if suffix == "" and request.method == "DELETE":
            self.state = "released"
            return httpx.Response(200, json={"schema_version": 1, "id": self.id, "state": self.state})
        if suffix == "" and request.method == "GET":
            self.status_reads += 1
            if self.ready_after and self.status_reads >= self.ready_after:
                self.state = "ready"
            return httpx.Response(200, json=self.view())
        if suffix == "/renew":
            assert request.method == "POST" and json.loads(request.content) == {}
            self.renew_count += 1
            if self.renew_error:
                self.renewed.set()
                return httpx.Response(409, json={"error": "lease_expired"})
            self.expires = datetime.now(timezone.utc) + timedelta(seconds=60)
            return httpx.Response(200, json=self.view())
        assert suffix == "/access" and request.method == "POST"
        assert json.loads(request.content) == {"access": "control"}
        station = f"wc-cell-{self.binding['cell_id']}-{self.runtime_id}"
        permission = f"lease-permission-{len(self.permissions)}"
        lease = {"session_id": self.id, "generation": self.generation,
                 "expires_at": int(self.expires.timestamp())}
        self.permissions[permission] = lease
        grant = {
            "schema_version": 2, "backend": "simulation", "selection": self.selection(),
            "cell_id": self.binding["cell_id"], "access": "control", "permission": permission,
            "expires_at": datetime.fromtimestamp(lease["expires_at"], timezone.utc).isoformat(),
            "station": station, "lease": lease,
            "livekit": {"url": "wss://live.test", "room": station,
                        "identity": f"wc-operator-session-{self.id}", "token": "control-test-token"},
        }
        if self.renew_count:
            if self.renew_substitution == "identity":
                grant["livekit"]["identity"] = "different-controller"
            elif self.renew_substitution == "runtime":
                grant["selection"]["runtime_id"] = "f" * 32
            elif self.renew_substitution == "generation":
                grant["lease"]["generation"] += 1
            self.renewed.set()
        return httpx.Response(200, json=grant)

    async def operation(self, payload):
        self.raw_calls.append(payload)
        permission = payload["permission"]
        assert permission in self.permissions
        result = await super().operation({**payload, "permission": "test-only-permission"})
        if payload["operation"] == "session.open":
            result["lease"] = dict(self.permissions[permission])
            if self.bad_handshake:
                result["lease"]["generation"] += 1
        return result


@pytest.fixture
def server(monkeypatch):
    server = LeaseServer()

    def client(**kwargs):
        assert kwargs == {"broker_url": "https://broker.test"}
        http = httpx.AsyncClient(base_url="https://broker.test",
                                 transport=httpx.MockTransport(server.respond))
        server.http = http
        result = WorldCompute(access_token="test-only-token", http=http, broker_http=http,
                              room_factory=server.room, **kwargs)
        result._owns_broker_http = True
        return result

    monkeypatch.setattr(leasing, "WorldCompute", client)
    monkeypatch.setattr(leasing, "_POLL_INTERVAL", 0.005)
    return server


def cell(*, playground=False):
    return Cell(robots=(YAM(name="arm"),), mode=Mode.SIM, playground=playground,
                broker_url="https://broker.test")


def wait_for(predicate, timeout=1):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            pytest.fail("Timed out waiting for the isolated network loop")
        time.sleep(0.005)


def test_unsupported_leases_are_rejected_before_login():
    spec = Cell()
    with pytest.raises(TypeError, match="target"):
        spec.lease(target="physical")
    for value in (True, 0, 29, 121):
        with pytest.raises(ValueError, match="ttl_s"):
            spec.lease(ttl_s=value)


def test_direct_cell_params_keep_supported_binding_and_named_role_through_renewal(server):
    server.name = "tool"
    server.renew_after = 0.02
    with Cell(robots=(YAM(name="tool"),), mode=Mode.SIM,
              broker_url="https://broker.test").lease() as session:
        assert session.selection.host_id == "gpu-pc"
        assert session.selection.cell_id == "yam-sim"
        assert session.selection.configuration_id == "yam-simulation"
        assert session.robots.names == ("tool",)
        assert server.renewed.wait(timeout=1)
        session.robots["tool"].move_gripper(0.8)
    assert len(server.rooms) == 1 and server.moves == 1 and server.state == "released"


@pytest.mark.parametrize("field", ["host_id", "cell_id", "configuration_id"])
def test_cell_rejects_a_different_admitted_binding_before_transport(server, field):
    server.bad_view = {"selection": {**server.selection(), field: "different-binding"}}
    with pytest.raises(ControlsError, match="mismatched leased session"):
        with cell().lease():
            pass
    assert not server.rooms and server.state == "released"


@pytest.mark.parametrize("field", ["generation", "expires_at"])
@pytest.mark.parametrize("value", [2**53, 2**10000])
def test_oversized_lease_numbers_fail_as_contract_errors(field, value):
    binding = {"session_id": "12345678-1234-4123-8123-123456789abc", "generation": 1,
               "expires_at": int(time.time()) + 60}
    binding[field] = value
    with pytest.raises(ControlsError, match="invalid lease binding"):
        validate_lease_binding(binding)


def test_unsafe_session_generation_is_rejected_before_transport(server):
    server.bad_view = {"generation": 2**53}
    with pytest.raises(ControlsError, match="mismatched leased session"):
        with cell().lease():
            pass
    assert not server.rooms and server.state == "released"


def test_normal_python_uses_one_claim_and_named_handle_and_releases(server, capsys):
    context = cell().lease()
    with context as session:
        (arm,) = session.robots
        assert arm is session.robots["arm"]
        assert session.robots.names == ("arm",)
        assert session.playground_url.endswith(session.id)
        with pytest.raises(KeyError):
            session.robots["right"]
        arm.move_joints([0, 34, 45, -23, 11, 6], degrees=True)
        arm.move_gripper(0.8)
    assert server.moves == 2 and server.state == "released"
    assert len(server.rooms) == 1 and server.rooms[0].disconnected
    operations = [call["operation"] for call in server.calls]
    assert operations.count("session.open") == operations.count("control.claim") == 1
    assert operations[-1] == "control.release"
    assert server.http.is_closed and not context._network.thread.is_alive()
    with pytest.raises(ControlsError, match="not active"):
        arm.move_gripper(0.2)
    with pytest.raises(ControlsError, match="only be entered once"):
        with context:
            pass
    output = capsys.readouterr().out
    assert session.playground_url in output
    assert "test-only-token" not in output and "lease-permission" not in output


def test_waits_for_exact_ready_runtime_before_claiming(server):
    server.state = "preparing"
    server.ready_after = 2
    with cell().lease() as session:
        assert server.status_reads >= 2
        assert session.selection.runtime_id == server.runtime_id
    assert server.state == "released"


def test_viewer_wait_opens_session_page_and_never_moves(server, monkeypatch):
    opened = []

    def open_browser(url, *, new):
        opened.append((url, new))
        server.viewer = True
        return True

    monkeypatch.setattr(leasing.webbrowser, "open", open_browser)
    with cell().lease() as session:
        assert session.open_playground(wait=True) == session.playground_url
        assert opened == [(session.playground_url, 2)]
    assert server.status_reads == 1 and server.moves == 0


def test_playground_option_opens_and_waits_before_entering_user_code_while_renewing(server, monkeypatch):
    opened = []
    server.renew_after = 0.02

    def open_browser(url, *, new):
        opened.append((url, new))
        # Waiting for browser sign-in must not stop lease renewal.
        assert server.renewed.wait(timeout=1)
        server.viewer = True
        return True

    monkeypatch.setattr(leasing.webbrowser, "open", open_browser)
    declaration = cell(playground=True)
    assert not opened and not server.requests
    with declaration.lease() as session:
        assert opened == [(session.playground_url, 2)]
        assert server.status_reads >= 1 and server.viewer and server.renew_count >= 1
        assert server.moves == 0
    assert server.state == "released" and server.rooms[0].disconnected


def test_playground_false_does_not_open_or_wait_for_a_viewer(server, monkeypatch):
    def unexpected_open(*args, **kwargs):
        pytest.fail("Headless cells must not open a browser")

    monkeypatch.setattr(leasing.webbrowser, "open", unexpected_open)
    with cell().lease() as session:
        assert session.robots.names == ("arm",)
    assert not server.viewer and server.status_reads == 0 and server.state == "released"


def test_automatic_playground_timeout_releases_before_user_code(server, monkeypatch):
    monkeypatch.setattr(leasing.webbrowser, "open", lambda *args, **kwargs: False)
    with pytest.raises(ControlsError, match="playground observer"):
        with cell(playground=True).lease(timeout=0.02):
            pytest.fail("Viewer timeout must prevent entry into trajectory code")
    assert server.state == "released" and server.moves == 0
    assert server.rooms[0].disconnected and server.http.is_closed


@pytest.mark.parametrize("failure", [RuntimeError("browser unavailable"), KeyboardInterrupt()])
def test_automatic_playground_error_or_interrupt_releases_before_user_code(server, monkeypatch, failure):
    def fail_open(*args, **kwargs):
        raise failure

    monkeypatch.setattr(leasing.webbrowser, "open", fail_open)
    with pytest.raises(type(failure)) as caught:
        with cell(playground=True).lease():
            pytest.fail("Failed browser startup must prevent entry into trajectory code")
    assert caught.value is failure
    assert server.state == "released" and server.moves == 0
    assert server.rooms[0].disconnected and server.http.is_closed


def test_renewal_failure_during_automatic_viewer_wait_releases_before_user_code(server, monkeypatch):
    server.renew_after = 0.01
    server.renew_error = True
    monkeypatch.setattr(leasing.webbrowser, "open", lambda *args, **kwargs: True)
    with pytest.raises(ControlsError, match="session ended"):
        with cell(playground=True).lease(timeout=1):
            pytest.fail("Lost lease authority must prevent entry into trajectory code")
    assert server.renew_count >= 1 and server.state == "released" and server.moves == 0
    assert server.rooms[0].disconnected and server.http.is_closed


def test_viewer_timeout_releases_without_a_move(server, monkeypatch):
    monkeypatch.setattr(leasing.webbrowser, "open", lambda *args, **kwargs: False)
    with pytest.raises(ControlsError, match="playground observer"):
        with cell().lease() as session:
            session.open_playground(timeout=0.02)
            session.robots[0].move_gripper(0.8)
    assert server.state == "released" and server.moves == 0


def test_waiting_timeout_releases_without_a_transport(server):
    server.state = "queued"
    server.generation = 0
    with pytest.raises(ControlsError, match="become ready"):
        with cell().lease(timeout=0.02):
            pytest.fail("A queued cell cannot yield handles")
    assert not server.rooms and server.state == "released"


def test_lost_create_reply_is_deleted_using_the_same_known_id_without_replay(server):
    server.create_timeout = True
    with pytest.raises(ControlsError, match="Cannot reach"):
        with cell().lease():
            pass
    assert [(r.method, r.url.path) for r in server.requests] == [
        ("POST", "/v2/sessions"), ("DELETE", f"/v2/sessions/{server.id}")]
    assert not server.rooms and server.state == "released"


def test_background_renewal_refreshes_permission_without_reconnecting(server):
    server.renew_after = 0.02
    with cell().lease() as session:
        arm = session.robots[0]
        assert server.renewed.wait(timeout=1)
        wait_for(lambda: arm._cell._permission != "lease-permission-0")
        arm.move_gripper(0.8)
        assert server.raw_calls[-1]["permission"] != "lease-permission-0"
    assert len(server.rooms) == 1
    assert [c["operation"] for c in server.calls].count("control.claim") == 1


@pytest.mark.parametrize("substitution", ["identity", "runtime", "generation"])
def test_renewal_rejects_rebinding_and_revokes_all_robot_handles(server, substitution):
    server.renew_after = 0.02
    server.renew_substitution = substitution
    with pytest.raises(ControlsError, match="session ended"):
        with cell().lease() as session:
            arm = session.robots[0]
            assert server.renewed.wait(timeout=1)
            wait_for(lambda: session._failure is not None)
            arm.move_gripper(0.8)
    assert server.moves == 0 and server.rooms[0].disconnected and server.state == "released"


def test_renewal_failure_is_reported_on_clean_context_exit(server):
    server.renew_after = 0.02
    server.renew_error = True
    with pytest.raises(ControlsError, match="lease ended"):
        with cell().lease() as session:
            assert server.renewed.wait(timeout=1)
            wait_for(lambda: session._failure is not None)
    assert server.state == "released" and server.moves == 0


@pytest.mark.parametrize("url", [
    "https://attacker.test/playground/sessions/x", "https://broker.test/?token=secret",
    "javascript:alert(1)", "https://user:secret@broker.test/playground/sessions/x",
])
def test_untrusted_playground_url_is_rejected_before_connection(server, monkeypatch, url):
    def unexpected_open(*args, **kwargs):
        pytest.fail("Untrusted playground URLs must not open a browser")

    monkeypatch.setattr(leasing.webbrowser, "open", unexpected_open)
    server.bad_view = {"playground_url": url}
    with pytest.raises(ControlsError, match="mismatched leased session"):
        with cell(playground=True).lease():
            pass
    assert not server.rooms and server.state == "released"


def test_lease_handshake_mismatch_never_claims_control(server):
    server.bad_handshake = True
    with pytest.raises(ControlsError, match="mismatched runtime"):
        with cell().lease():
            pass
    assert not any(c["operation"] == "control.claim" for c in server.calls)
    assert server.rooms[0].disconnected and server.state == "released"


@pytest.mark.parametrize("failure", [RuntimeError("user script failed"), KeyboardInterrupt()])
def test_user_failure_and_interrupt_preserve_error_and_release(server, failure):
    with pytest.raises(type(failure)) as caught:
        with cell().lease() as session:
            session.robots[0].move_gripper(0.8)
            raise failure
    assert caught.value is failure
    assert server.state == "released" and server.rooms[0].disconnected


def test_sigint_cancels_original_uncertain_move_before_releasing_lease(tmp_path):
    """A real Ctrl-C interrupts the caller while its network loop stays alive for cleanup."""
    marker = tmp_path / "events.txt"
    script = tmp_path / "interrupt_lease.py"
    tests = str(Path(__file__).parent)
    script.write_text(f'''
import asyncio
import json
from pathlib import Path
import sys
import httpx
sys.path.insert(0, {tests!r})
from test_leasing import LeaseServer
from worldcompute import Cell, WorldCompute
from worldcompute import leasing

events = Path({str(marker)!r})
def record(value):
    with events.open("a") as stream:
        stream.write(value + "\\n")
        stream.flush()

class WaitingServer(LeaseServer):
    def respond(self, request):
        result = super().respond(request)
        if request.method == "DELETE":
            record("released")
        return result

    async def operation(self, payload):
        result = await super().operation(payload)
        if payload["operation"] == "move.start":
            record("submitted:" + payload["args"]["request_id"])
            await asyncio.Future()
        if payload["operation"] == "move.cancel":
            record("canceled:" + payload["args"]["request_id"])
        return result

server = WaitingServer()
def create(**kwargs):
    http = httpx.AsyncClient(base_url="https://broker.test", transport=httpx.MockTransport(server.respond))
    client = WorldCompute(access_token="test-only-token", http=http, broker_http=http,
                          room_factory=server.room, **kwargs)
    client._owns_broker_http = True
    return client
leasing.WorldCompute = create

try:
    with Cell(broker_url="https://broker.test").lease() as session:
        session.robots[0].move_joints([0.1] * 6)
        record("unexpected-next-command")
except KeyboardInterrupt:
    record("interrupted")
''')
    process = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, env=os.environ.copy())
    try:
        wait_for(lambda: marker.exists() and any(line.startswith("submitted:") and len(line) == 42
                                                for line in marker.read_text().splitlines()), timeout=5)
        process.send_signal(signal.SIGINT)
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 0, stdout + stderr
        lines = marker.read_text().splitlines()
        submitted = next(line.partition(":")[2] for line in lines if line.startswith("submitted:"))
        assert lines == [f"submitted:{submitted}", f"canceled:{submitted}", "released", "interrupted"]
        assert "test-only-token" not in stdout + stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)
