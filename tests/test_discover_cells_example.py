"""Discovery stays on HTTPS and distinguishes inventory from runtime readiness."""

from __future__ import annotations

import copy
import importlib.util
import json
import pathlib

import httpx
import pytest

from worldcompute import ControlsError
from test_discovery_v2 import snapshot as measured_snapshot


_SPEC = importlib.util.spec_from_file_location(
    "discover_cells_example", pathlib.Path(__file__).parents[1] / "examples" / "discover_cells.py")
assert _SPEC is not None and _SPEC.loader is not None
example = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(example)


def catalog() -> dict:
    return {
        "schema_version": 1,
        "cells": [{
            "id": "yam-lab", "name": "YAM lab", "access": "control",
            "sources": [{
                "host_id": "gpu-pc", "status": "ok",
                "checked_at": "2026-12-25T00:00:00Z",
                "loaded_at": "2026-12-24T00:00:00Z",
                "catalog_revision": "sha256:" + "1" * 64,
                "configurations": [{
                    "id": "yam-simulation", "name": "YAM simulation (planned)",
                    "description": "Runtime is not implemented yet.",
                    "revision": "sha256:" + "2" * 64,
                    "components": [{"id": "simulated-arm", "kind": "simulated"}],
                    "execution_targets": [{
                        "id": "simulation", "component_ids": ["simulated-arm"],
                        "readiness": {"state": "unknown", "reason": "runtime_not_checked"},
                    }],
                }],
            }],
        }],
    }


class Client:
    def __init__(self, snapshot: dict | None = None) -> None:
        self.access_token = None
        self.snapshot = snapshot if snapshot is not None else catalog()
        self.calls: list[tuple] = []
        self.options: dict = {}
        self.login_message: str | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_errors):
        self.calls.append(("close",))

    async def login(self, **kwargs):
        self.calls.append(("login", kwargs))
        if self.login_message:
            print(self.login_message)

    async def discover(self, *, version: int = 1) -> dict:
        self.calls.append(("discover", version))
        return copy.deepcopy(self.snapshot)

    def cells(self):
        raise AssertionError("Discovery must not fetch legacy LiveKit presence")

    def cell(self, *_args, **_kwargs):
        raise AssertionError("Discovery must not join a cell")

    def robot(self, *_args, **_kwargs):
        raise AssertionError("Discovery must not connect to a robot")


def install_client(monkeypatch, client: Client) -> None:
    def create(**kwargs):
        client.options = kwargs
        return client
    monkeypatch.setattr(example, "WorldCompute", create)


@pytest.mark.asyncio
async def test_lists_declared_config_and_unknown_readiness_without_connecting(monkeypatch, capsys):
    client = Client()
    install_client(monkeypatch, client)

    await example.main(["--no-browser", "--broker-url", "https://broker.example.test", "--version", "1"])

    assert client.options == {"broker_url": "https://broker.example.test"}
    assert client.calls == [("login", {"physical": False, "open_browser": False, "force": False}),
                            ("discover", 1), ("close",)]
    output = capsys.readouterr().out
    assert "Cell: yam-lab (YAM lab); access: control" in output
    assert "Host: gpu-pc; catalog: ok" in output
    assert "Configuration: yam-simulation (YAM simulation (planned))" in output
    assert "Target: simulation; readiness: unknown (runtime_not_checked)" in output
    assert "ready to run" not in output


@pytest.mark.asyncio
async def test_explicit_access_token_skips_login_and_reauth_overrides_it(monkeypatch):
    client = Client()
    client.access_token = "test-only-token"
    install_client(monkeypatch, client)

    await example.main([])
    assert client.calls == [("discover", 2), ("close",)]
    assert client.options == {"broker_url": None}

    client.calls.clear()
    await example.main(["--reauth"])
    assert client.calls == [("login", {"physical": False, "open_browser": True, "force": True}),
                            ("discover", 2), ("close",)]


@pytest.mark.asyncio
async def test_json_keeps_full_snapshot_and_login_instructions_off_stdout(monkeypatch, capsys):
    client = Client()
    client.login_message = "Complete your sign-in in the browser."
    install_client(monkeypatch, client)

    await example.main(["--json"])

    output = capsys.readouterr()
    assert json.loads(output.out) == client.snapshot
    assert output.err == "Complete your sign-in in the browser.\n"


def test_empty_grants_are_distinct_from_missing_host_bindings_and_empty_catalogs(capsys):
    example.print_discovery({"schema_version": 1, "cells": []})
    assert capsys.readouterr().out == "No cells are granted to this account.\n"

    snapshot = catalog()
    snapshot["cells"][0]["sources"] = []
    example.print_discovery(snapshot)
    output = capsys.readouterr().out
    assert "No host bindings configured." in output
    assert "No configurations advertised." not in output

    snapshot = catalog()
    snapshot["cells"][0]["sources"][0]["configurations"] = []
    example.print_discovery(snapshot)
    output = capsys.readouterr().out
    assert "catalog: ok" in output
    assert "No configurations advertised." in output
    assert "readiness:" not in output


def test_partial_failure_preserves_other_sources_without_prompting_for_signin(capsys):
    snapshot = catalog()
    snapshot["cells"][0]["sources"].insert(0, {
        "host_id": "other-host", "status": "unavailable", "reason": "auth_failed",
        "checked_at": "2026-12-25T00:00:00Z",
    })

    example.print_discovery(snapshot)

    output = capsys.readouterr().out
    assert "Host: other-host; catalog: unavailable (auth_failed)" in output
    assert "Configuration: yam-simulation" in output
    assert "No configurations advertised." not in output
    assert "sign in" not in output.lower()


def test_each_target_keeps_its_own_readiness(capsys):
    snapshot = catalog()
    targets = snapshot["cells"][0]["sources"][0]["configurations"][0]["execution_targets"]
    targets.append({"id": "second-target", "component_ids": ["simulated-arm"],
                    "readiness": {"state": "unknown", "reason": "runtime_not_checked"}})

    example.print_discovery(snapshot)

    output = capsys.readouterr().out
    assert "Target: simulation; readiness: unknown (runtime_not_checked)" in output
    assert "Target: second-target; readiness: unknown (runtime_not_checked)" in output


@pytest.mark.asyncio
async def test_default_v2_displays_evidence_without_claiming_control(monkeypatch, capsys):
    client = Client(measured_snapshot())
    install_client(monkeypatch, client)

    await example.main([])

    assert client.calls == [("login", {"physical": False, "open_browser": True, "force": False}),
                            ("discover", 2), ("close",)]
    output = capsys.readouterr().out
    assert "Cell: yam-sim" in output
    assert "readiness: ready (ready)" in output
    assert "age: 0.100s; fresh: true; max age: 10s" in output
    assert "Runtime: 144f81c42c2744e1afab2c15606d7299; admission: not_reserved" in output
    assert "Configuration revision: sha256:" + "b" * 64 in output
    assert "physics_running=true" in output
    assert "control_available=true" in output


def test_stale_and_missing_v2_evidence_are_explicitly_unobserved(capsys):
    snapshot = measured_snapshot()
    target = snapshot['cells'][0]['sources'][0]['configurations'][0]['execution_targets'][0]
    target['readiness'].update(state='unavailable', reason='observation_stale', age_s=10.5,
                               fresh=False, checks=dict.fromkeys(target['readiness']['checks']))
    example.print_discovery(snapshot)
    output = capsys.readouterr().out
    assert "readiness: unavailable (observation_stale)" in output
    assert "age: 10.500s; fresh: false" in output
    assert "controls_fresh=unobserved" in output

    target['readiness'].update(state='unknown', reason='observation_missing', age_s=None,
                               runtime_id=None, observed_at=None)
    example.print_discovery(snapshot)
    output = capsys.readouterr().out
    assert "readiness: unknown (observation_missing)" in output
    assert "Observation: none; age: unobserved" in output
    assert "Runtime: unobserved; admission: not_reserved" in output


@pytest.mark.asyncio
async def test_v2_json_preserves_the_returned_versioned_snapshot(monkeypatch, capsys):
    client = Client(measured_snapshot())
    install_client(monkeypatch, client)

    await example.main(['--json'])

    assert json.loads(capsys.readouterr().out) == client.snapshot
    assert ('discover', 2) in client.calls


@pytest.mark.parametrize("error, message", [
    (ControlsError("Cell broker rejected request (503: authorization_unavailable)"),
     "Cell broker rejected request (503: authorization_unavailable)"),
    (httpx.ConnectError("private network diagnostic"),
     "Could not reach World Compute; check the connection and broker URL."),
    (ValueError("broker_url must be an HTTPS origin"), "broker_url must be an HTTPS origin"),
])
def test_cli_errors_are_concise(monkeypatch, error, message):
    async def failed_main():
        raise error
    monkeypatch.setattr(example, "main", failed_main)

    with pytest.raises(SystemExit) as failure:
        example.run()

    assert str(failure.value) == message
    assert failure.value.__suppress_context__
