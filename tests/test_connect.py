"""Exact simulation admission without network, hardware, or a LiveKit server."""

from __future__ import annotations

import copy
import dataclasses
import json
import types
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from worldcompute import ControlsError, OutcomeUnknown, RuntimeSelection, WorldCompute
from worldcompute import client as sdk_client
from test_discovery_v2 import snapshot


SELECTION = RuntimeSelection(
    host_id="gpu-pc", cell_id="yam-sim", configuration_id="yam-simulation",
    configuration_revision="sha256:" + "b" * 64, target_id="simulation",
    runtime_id="144f81c42c2744e1afab2c15606d7299")
STATION = f"wc-cell-{SELECTION.cell_id}-{SELECTION.runtime_id}"


def discovery():
    value = snapshot()
    value["cells"][0]["access"] = "control"
    evidence = value["cells"][0]["sources"][0]["configurations"][0]["execution_targets"][0]["readiness"]
    evidence["observed_at"] = datetime.now(timezone.utc).isoformat()
    return value


def select(value):
    return RuntimeSelection.from_discovery(value, cell_id="yam-sim", host_id="gpu-pc",
                                           configuration_id="yam-simulation", target_id="simulation")


def grant(access="observe"):
    return {"schema_version": 2, "cell_id": "yam-sim", "backend": "simulation",
            "selection": SELECTION.to_dict(), "access": access, "permission": "test-permission",
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
            "station": STATION, "livekit": {"url": "wss://live.test", "room": STATION,
            "identity": "test-operator", "token": "test-room-token"}}


class Room:
    def __init__(self):
        self.remote_participants = {STATION: object()}
        self.local_participant = self
        self.calls = []
        self.connected = False
        self.disconnected = False
        self.handlers = {}
        self.handshake = {"backend": "simulation", "selection": SELECTION.to_dict()}
        self.errors = {}
        self.fail_start = False
        self.fail_connect = False
        self.on_connect = None

    async def connect(self, url, token, *, options):
        assert (url, token) == ("wss://live.test", "test-room-token")
        assert options.auto_subscribe is False
        self.connected = True
        if self.fail_connect:
            raise ConnectionError("test connection failure")
        if self.on_connect:
            self.on_connect()

    async def disconnect(self):
        self.disconnected = True

    def on(self, event, handler):
        self.handlers[event] = handler

    async def perform_rpc(self, **kwargs):
        assert kwargs["destination_identity"] == STATION
        assert kwargs["method"] == "wc.cell.v2"
        payload = json.loads(kwargs["payload"])
        assert payload["version"] == 2
        assert payload["permission"] == "test-permission"
        self.calls.append(payload)
        operation = payload["operation"]
        if operation in self.errors:
            return json.dumps({"ok": False, "error": self.errors[operation]})
        if operation == "session.open":
            result = self.handshake
        elif operation == "move.start":
            if self.fail_start:
                raise TimeoutError("test uncertain move")
            result = {"ok": True, "state": "queued"}
        elif operation == "move.cancel":
            result = {"ok": True, "state": "canceled"}
        elif operation == "status.get":
            result = {"fresh": True, "joints": {"position_rad": [0] * 6}}
        elif operation == "poses.list":
            result = {"success": True, "names": ["home"]}
        else:
            result = {"success": True}
        return json.dumps({"ok": True, "result": result})


class Harness:
    def __init__(self, *, access="observe"):
        self.room = Room()
        self.grant = grant(access)
        self.access = access
        self.requests = []
        self.created = 0
        self.status_code = 200
        self.error = None

    def respond(self, request):
        self.requests.append(request)
        assert request.method == "POST"
        assert request.url.path == "/v2/cells/yam-sim/access"
        assert request.headers["authorization"] == "Bearer test-oauth-token"
        assert json.loads(request.content) == {"access": self.access,
                                                "selection": SELECTION.to_dict()}
        return httpx.Response(self.status_code, json={"error": self.error} if self.error else self.grant)

    def room_factory(self):
        self.created += 1
        return self.room

    @asynccontextmanager
    async def client(self):
        async with httpx.AsyncClient(base_url="https://broker.test",
                                     transport=httpx.MockTransport(self.respond)) as http:
            async with WorldCompute(access_token="test-oauth-token", broker_http=http,
                                    http=http, room_factory=self.room_factory) as wc:
                yield wc


def operations(harness):
    return [call["operation"] for call in harness.room.calls]


def test_selection_is_frozen_explicit_and_returns_independent_fields():
    selected = select(discovery())
    assert selected == SELECTION
    with pytest.raises(dataclasses.FrozenInstanceError):
        selected.runtime_id = "a" * 32
    public = selected.to_dict()
    public["runtime_id"] = "a" * 32
    assert selected.runtime_id == SELECTION.runtime_id


@pytest.mark.parametrize("field,value", [
    ("host_id", "GPU-PC"), ("cell_id", "../physical"), ("cell_id", "1lab"),
    ("cell_id", "a" * 64), ("configuration_id", "a.b"),
    ("target_id", ""), ("configuration_revision", "sha256:" + "G" * 64),
    ("runtime_id", "144f81c4-2c27-44e1-afab-2c15606d7299"), ("runtime_id", None),
])
def test_selection_rejects_invalid_identifiers(field, value):
    with pytest.raises(ValueError, match="runtime selection"):
        RuntimeSelection(**{**SELECTION.to_dict(), field: value})


@pytest.mark.parametrize("level", ["cell", "host", "configuration", "target"])
def test_selection_never_picks_first_of_duplicate_or_missing_matches(level):
    value = discovery()
    lists = {"cell": value["cells"], "host": value["cells"][0]["sources"],
             "configuration": value["cells"][0]["sources"][0]["configurations"],
             "target": value["cells"][0]["sources"][0]["configurations"][0]["execution_targets"]}
    lists[level].append(copy.deepcopy(lists[level][0]))
    with pytest.raises(ControlsError, match="exactly one"):
        select(value)
    lists[level].clear()
    with pytest.raises(ControlsError):
        select(value)


@pytest.mark.parametrize("condition", ["physical", "mixed", "stale", "missing", "v1", "gateway"])
def test_selection_requires_fresh_entirely_simulated_target(condition):
    value = discovery()
    config = value["cells"][0]["sources"][0]["configurations"][0]
    target = config["execution_targets"][0]
    state = target["readiness"]
    if condition == "physical":
        config["components"][0]["kind"] = "physical"
    elif condition == "mixed":
        config["components"].append({"id": "real", "kind": "physical"})
        target["component_ids"].append("real")
    elif condition == "stale":
        state["observed_at"] = (datetime.now(timezone.utc) - timedelta(seconds=11)).isoformat()
    elif condition == "missing":
        state.update(state="unknown", reason="observation_missing", observed_at=None, age_s=None,
                     runtime_id=None, fresh=False, checks=dict.fromkeys(state["checks"]))
    elif condition == "gateway":
        state.update(state="unavailable", reason="gateway_disconnected")
        state["checks"]["gateway_connected"] = False
    else:
        value["schema_version"] = 1
    with pytest.raises(ControlsError):
        select(value)


def test_selection_allows_observation_of_busy_runtime():
    value = discovery()
    state = value["cells"][0]["sources"][0]["configurations"][0]["execution_targets"][0]["readiness"]
    state.update(state="unavailable", reason="control_busy")
    state["checks"]["control_available"] = False
    assert select(value) == SELECTION


async def test_exact_observer_connects_v2_handshake_before_reading_and_never_claims():
    h = Harness()
    async with h.client() as wc:
        async with wc.connect(SELECTION) as cell:
            assert cell.selection == SELECTION and cell.backend == "simulation"
            assert await cell.poses() == ["home"]
            assert (await cell.status())["fresh"]
            with pytest.raises(ControlsError, match="claim"):
                await cell.joints([0] * 6)
    assert operations(h) == ["session.open", "poses.list", "status.get"]
    assert h.room.disconnected and len(h.requests) == 1


async def test_control_claims_after_handshake_and_cancels_before_release():
    h = Harness(access="control")
    async with h.client() as wc:
        async with wc.connect(SELECTION, access="control") as cell:
            await cell.joints([0] * 6)
    assert operations(h) == ["session.open", "control.claim", "move.start", "move.cancel", "control.release"]
    assert h.room.disconnected


@pytest.mark.parametrize("field", tuple(SELECTION.to_dict()))
async def test_each_substituted_selection_field_rejected_before_room_creation(field):
    h = Harness()
    h.grant["selection"][field] = "substituted"
    async with h.client() as wc:
        with pytest.raises(ControlsError, match="mismatched runtime grant"):
            async with wc.connect(SELECTION):
                pytest.fail("A mismatched grant must not yield")
    assert h.created == 0 and not h.room.calls and len(h.requests) == 1


@pytest.mark.parametrize("field,value", [
    ("schema_version", True), ("cell_id", "yam-lab"), ("backend", "physical"),
    ("access", "control"),
    ("station", "wc-cell-yam-sim"), ("permission", ""), ("expires_at", "not-a-time"),
    ("expires_at", "2026-01-01T00:00:00"),
])
async def test_invalid_grant_rejected_before_join(field, value):
    h = Harness()
    h.grant[field] = value
    async with h.client() as wc:
        with pytest.raises(ControlsError, match="runtime grant"):
            async with wc.connect(SELECTION):
                pytest.fail("An invalid grant must not yield")
    assert h.created == 0


@pytest.mark.parametrize("field,value", [
    ("room", "legacy-room"), ("url", "ws://live.test"), ("url", "wss://secret@live.test"),
    ("url", "wss://[invalid"), ("identity", ""), ("token", None),
])
async def test_invalid_livekit_assignment_never_connects(field, value):
    h = Harness()
    h.grant["livekit"][field] = value
    async with h.client() as wc:
        with pytest.raises(ControlsError):
            async with wc.connect(SELECTION):
                pytest.fail("An invalid assignment must not yield")
    assert h.created == 0


async def test_expired_grant_rejected_before_connection():
    h = Harness()
    h.grant["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    async with h.client() as wc:
        with pytest.raises(ControlsError, match="expired runtime grant"):
            async with wc.connect(SELECTION):
                pass
    assert h.created == 0


@pytest.mark.parametrize("change", ["missing", "extra", "selection_extra", "livekit_extra"])
async def test_grant_requires_exact_versioned_shape(change):
    h = Harness()
    if change == "missing":
        del h.grant["station"]
    elif change == "extra":
        h.grant["legacy_fallback"] = True
    elif change == "selection_extra":
        h.grant["selection"]["fallback"] = True
    else:
        h.grant["livekit"]["fallback"] = True
    async with h.client() as wc:
        with pytest.raises(ControlsError, match="runtime grant"):
            async with wc.connect(SELECTION):
                pass
    assert h.created == 0


@pytest.mark.parametrize("field", [*SELECTION.to_dict(), "backend"])
async def test_wrong_handshake_never_claims_control_or_yields(field):
    h = Harness(access="control")
    if field == "backend":
        h.room.handshake[field] = "physical"
    else:
        h.room.handshake["selection"][field] = "substituted"
    async with h.client() as wc:
        with pytest.raises(ControlsError, match="mismatched runtime"):
            async with wc.connect(SELECTION, access="control"):
                pytest.fail("A mismatched handshake must not yield")
    assert operations(h) == ["session.open"] and h.room.disconnected


@pytest.mark.parametrize("code", ["configuration_changed", "runtime_changed", "runtime_unavailable",
                                  "control_busy", "unsupported_target", "host_unavailable",
                                  "cell_offline", "livekit_unavailable"])
async def test_broker_rejection_never_retries_rediscovery_joins_or_falls_back(code):
    h = Harness()
    h.status_code, h.error = 409, code
    async with h.client() as wc:
        with pytest.raises(ControlsError, match=code):
            async with wc.connect(SELECTION):
                pass
    assert h.created == 0 and len(h.requests) == 1


async def test_gateway_runtime_replacement_before_open_never_claims():
    h = Harness(access="control")
    h.room.errors["session.open"] = "runtime_changed"
    async with h.client() as wc:
        with pytest.raises(ControlsError, match="runtime_changed"):
            async with wc.connect(SELECTION, access="control"):
                pass
    assert operations(h) == ["session.open"] and h.room.disconnected


async def test_uncertain_move_is_not_replayed_and_cleanup_uses_same_runtime():
    h = Harness(access="control")
    h.room.fail_start = True
    async with h.client() as wc:
        with pytest.raises(OutcomeUnknown) as failed:
            async with wc.connect(SELECTION, access="control") as cell:
                await cell.joints([0] * 6)
    assert operations(h) == ["session.open", "control.claim", "move.start", "move.cancel", "control.release"]
    assert h.room.calls[-2]["args"]["request_id"] == failed.value.request_id
    assert h.room.disconnected and len(h.requests) == 1


async def test_context_preserves_original_failure_if_cleanup_rejected_after_restart():
    h = Harness(access="control")
    async with h.client() as wc:
        with pytest.raises(ValueError, match="original"):
            async with wc.connect(SELECTION, access="control") as cell:
                await cell.joints([0] * 6)
                h.room.errors["move.cancel"] = "runtime_changed"
                raise ValueError("original")
    assert operations(h)[-1] == "move.cancel"
    assert h.room.disconnected and len(h.requests) == 1


async def test_disconnect_prevents_more_rpc_and_no_reconnect():
    h = Harness()
    async with h.client() as wc:
        async with wc.connect(SELECTION) as cell:
            h.room.handlers["disconnected"]()
            with pytest.raises(ControlsError, match="disconnected"):
                await cell.status()
    assert operations(h) == ["session.open"] and len(h.requests) == 1


async def test_permission_expiry_after_open_blocks_more_rpc():
    h = Harness()
    async with h.client() as wc:
        async with wc.connect(SELECTION) as cell:
            cell._expires = datetime.now(timezone.utc) - timedelta(seconds=1)
            with pytest.raises(ControlsError, match="permission expired"):
                await cell.status()
    assert operations(h) == ["session.open"] and h.room.disconnected


async def test_station_timeout_disconnects_without_legacy_station_fallback(monkeypatch):
    h = Harness()
    h.room.remote_participants = {"wc-cell-yam-sim": object()}
    clock = iter((1, 12))
    monkeypatch.setattr(sdk_client, "time", types.SimpleNamespace(monotonic=lambda: next(clock)))
    async with h.client() as wc:
        with pytest.raises(ControlsError, match="Selected runtime did not join"):
            async with wc.connect(SELECTION):
                pass
    assert not h.room.calls and h.room.disconnected


async def test_connect_transport_failure_still_disconnects():
    h = Harness()
    h.room.fail_connect = True
    async with h.client() as wc:
        with pytest.raises(ConnectionError):
            async with wc.connect(SELECTION):
                pass
    assert h.room.disconnected and not h.room.calls


async def test_expiry_after_join_rejects_handshake_before_rpc():
    h = Harness()
    h.room.on_connect = lambda: h.grant.update(
        expires_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    # MockTransport serializes the response, so update a shared returned grant
    # directly to isolate passage of time between validation and room connection.
    async with h.client() as wc:
        async def request(*_args):
            return h.grant
        wc._broker_request = request
        with pytest.raises(ControlsError, match="permission expired"):
            async with wc.connect(SELECTION):
                pass
    assert h.room.disconnected and not h.room.calls


@pytest.mark.parametrize("selection,access", [(None, "observe"), (SELECTION.to_dict(), "observe"),
                                               (SELECTION, "admin")])
async def test_bad_connection_inputs_do_not_make_http_request(selection, access):
    h = Harness()
    async with h.client() as wc:
        with pytest.raises(ValueError):
            async with wc.connect(selection, access=access):
                pass
    assert not h.requests and h.created == 0
