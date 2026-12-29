"""The explicit v2 simulation example reads state without requesting motion."""

from __future__ import annotations

import importlib.util
import pathlib

import httpx
import pytest

from worldcompute import ControlsError, WorldCompute
from test_connect import Harness, discovery, operations


_SPEC = importlib.util.spec_from_file_location(
    "connect_simulation_example", pathlib.Path(__file__).parents[1] / "examples" / "connect_simulation.py")
assert _SPEC is not None and _SPEC.loader is not None
example = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(example)


class ExampleHarness(Harness):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.discovery = discovery()
        self.logins = []
        self.discovery_requests = []

    def respond(self, request):
        if request.url.path == "/v2/discovery":
            self.discovery_requests.append(request)
            return httpx.Response(200, json=self.discovery)
        return super().respond(request)


async def run_example(monkeypatch, h, args=None, *, explicit_token=True):
    async with httpx.AsyncClient(base_url="https://broker.test",
                                 transport=httpx.MockTransport(h.respond)) as http:
        def create(**kwargs):
            wc = WorldCompute(access_token="test-oauth-token", http=http, broker_http=http,
                              room_factory=h.room_factory, **kwargs)
            if not explicit_token:
                wc.access_token = None

            async def login(**options):
                h.logins.append(options)
                wc.access_token = "test-oauth-token"
                return wc
            wc.login = login
            return wc
        monkeypatch.setattr(example, "WorldCompute", create)
        await example.main([] if args is None else args)


async def test_default_example_exact_observer_no_claim_no_motion(monkeypatch, capsys):
    h = ExampleHarness()
    await run_example(monkeypatch, h)
    assert len(h.discovery_requests) == len(h.requests) == 1
    assert operations(h) == ["session.open", "status.get", "poses.list"]
    assert h.room.disconnected and not h.logins
    output = capsys.readouterr().out
    assert "Selected: gpu-pc/yam-sim/yam-simulation/simulation" in output
    assert "Connected: simulation; access: observe" in output
    assert "Saved poses: home" in output and "No motion requested" in output
    assert "test-oauth-token" not in output and "test-permission" not in output


async def test_control_flag_only_claims_reads_and_releases(monkeypatch):
    h = ExampleHarness(access="control")
    await run_example(monkeypatch, h, ["--control"])
    assert operations(h) == ["session.open", "control.claim", "status.get", "poses.list", "control.release"]
    assert h.room.disconnected


async def test_saved_simulation_login_uses_default_scope_and_reauth(monkeypatch):
    h = ExampleHarness()
    await run_example(monkeypatch, h, ["--no-browser"], explicit_token=False)
    assert h.logins == [{"open_browser": False, "force": False}]
    await run_example(monkeypatch, h, ["--reauth"])
    assert h.logins[-1] == {"open_browser": True, "force": True}


async def test_missing_selected_target_does_not_use_other_target(monkeypatch):
    h = ExampleHarness()
    with pytest.raises(ControlsError, match="exactly one"):
        await run_example(monkeypatch, h, ["--target", "other"])
    assert not h.requests and h.created == 0


async def test_legacy_catalog_never_falls_back_to_legacy_connection(monkeypatch):
    h = ExampleHarness()
    h.discovery["schema_version"] = 1
    with pytest.raises(ControlsError, match="unsupported discovery"):
        await run_example(monkeypatch, h)
    assert not h.requests and h.created == 0
