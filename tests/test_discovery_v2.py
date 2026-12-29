"""Measured discovery is versioned, conservative, read-only and non-reserving."""

import copy
import datetime
import math
import types

import httpx
import pytest

from worldcompute import ControlsError, WorldCompute
from worldcompute import _discovery
from worldcompute import client as sdk_client
from test_discovery import catalog, no_room


_NOW = datetime.datetime(2026, 12, 26, tzinfo=datetime.timezone.utc).timestamp()
_CHECKS = ('physics_running', 'controls_fresh', 'gateway_connected', 'control_available')
_RUNTIME_ID = '144f81c42c2744e1afab2c15606d7299'


def snapshot():
    value = catalog()
    value['schema_version'] = 2
    value['cells'][0]['id'] = 'yam-sim'
    config = value['cells'][0]['sources'][0]['configurations'][0]
    config['name'] = 'YAM simulation'
    config['description'] = 'Headless YAM simulation on the GPU host.'
    config['execution_targets'][0]['readiness'] = {
        'state': 'ready', 'reason': 'ready',
        'observed_at': '2026-12-26T00:00:00.000000+00:00',
        'age_s': 0.1, 'max_age_s': 10, 'fresh': True,
        'runtime_id': _RUNTIME_ID, 'configuration_revision': config['revision'],
        'checks': dict.fromkeys(_CHECKS, True), 'admission': 'not_reserved',
    }
    return value


def readiness(value):
    return value['cells'][0]['sources'][0]['configurations'][0]['execution_targets'][0]['readiness']


def validate(value, *, elapsed_s=0.2, now_s=_NOW):
    return _discovery.validate_discovery(value, version=2, elapsed_s=elapsed_s, now_s=now_s)


async def test_v2_uses_explicit_route_ages_evidence_and_preserves_v1_default(monkeypatch):
    expected = snapshot()
    paths = []
    clock = iter((10, 10.25, 20, 20.1))
    monkeypatch.setattr(sdk_client, 'time', types.SimpleNamespace(monotonic=lambda: next(clock)))
    monkeypatch.setattr(_discovery, 'time', types.SimpleNamespace(time=lambda: _NOW))

    def respond(request):
        paths.append(request.url.path)
        assert request.headers['Authorization'] == 'Bearer test-access-token'
        if request.url.path == '/v2/discovery':
            return httpx.Response(200, json=expected)
        assert request.url.path == '/v1/discovery'
        return httpx.Response(200, json=catalog())

    async with httpx.AsyncClient(base_url='https://broker.test', transport=httpx.MockTransport(respond)) as http:
        async with WorldCompute(access_token='test-access-token', http=http,
                                broker_http=http, room_factory=no_room) as wc:
            actual = await wc.discover(version=2)
            assert readiness(actual)['age_s'] == pytest.approx(0.35)
            assert readiness(actual)['runtime_id'] == _RUNTIME_ID
            assert readiness(actual)['admission'] == 'not_reserved'
            assert await wc.discover() == catalog()
    assert paths == ['/v2/discovery', '/v1/discovery']


def test_v2_preserves_additive_catalog_metadata_without_mutating_received_snapshot():
    value = snapshot()
    value['future_metadata'] = {'preserved': True}
    original = copy.deepcopy(value)
    result = validate(value)
    assert value == original
    assert result['future_metadata'] == {'preserved': True}
    assert readiness(result)['age_s'] == pytest.approx(0.3)
    assert readiness(result)['checks'] == dict.fromkeys(_CHECKS, True)


@pytest.mark.parametrize(('elapsed_s', 'now_s', 'expected_age'), [
    (9.9, _NOW, 10),
    (0.2, _NOW + 10, 10),
    (3, _NOW + 20, 20),
])
def test_ready_evidence_expires_in_transit_and_checks_become_unobserved(elapsed_s, now_s, expected_age):
    value = snapshot()
    result = validate(value, elapsed_s=elapsed_s, now_s=now_s)
    state = readiness(result)
    assert state['state'] == 'unavailable'
    assert state['reason'] == 'observation_stale'
    assert state['fresh'] is False
    assert state['age_s'] == pytest.approx(expected_age)
    assert state['checks'] == dict.fromkeys(_CHECKS)
    assert state['runtime_id'] == _RUNTIME_ID
    assert state['observed_at'] == readiness(value)['observed_at']
    assert state['configuration_revision'] == readiness(value)['configuration_revision']


def test_stale_evidence_never_becomes_ready_when_received_again():
    value = snapshot()
    readiness(value).update(state='unavailable', reason='observation_stale', fresh=False,
                            age_s=15, checks=dict.fromkeys(_CHECKS))
    result = validate(value, elapsed_s=0.5, now_s=_NOW + 1)
    assert readiness(result)['age_s'] == 15.5
    assert readiness(result)['reason'] == 'observation_stale'
    assert readiness(result)['fresh'] is False


def test_partial_host_failure_remains_distinct_from_runtime_readiness():
    value = snapshot()
    failed = {'host_id': 'other-host', 'status': 'unavailable',
              'checked_at': '2026-12-26T00:00:00Z', 'reason': 'auth_failed'}
    value['cells'][0]['sources'].append(failed)
    result = validate(value)
    assert readiness(result)['state'] == 'ready'
    assert result['cells'][0]['sources'][1] == failed
    assert 'configurations' not in result['cells'][0]['sources'][1]


@pytest.mark.parametrize('observed_at', ['2026-12-26T00:00:00Z', '2026-12-26T05:30:00+05:30'])
def test_explicit_timezone_offsets_represent_the_same_observation(observed_at):
    value = snapshot()
    readiness(value)['observed_at'] = observed_at
    assert readiness(validate(value))['age_s'] == pytest.approx(0.3)


def test_small_future_clock_skew_is_tolerated_without_reducing_age():
    value = snapshot()
    result = validate(value, elapsed_s=0, now_s=_NOW - 1)
    assert readiness(result)['age_s'] == 0.1
    assert readiness(result)['state'] == 'ready'
    with pytest.raises(ControlsError):
        validate(value, now_s=_NOW - 1.001)


@pytest.mark.parametrize(('reason', 'state'), [
    ('runtime_not_checked', 'unknown'), ('observation_missing', 'unknown'),
    ('observation_invalid', 'unavailable'), ('binding_mismatch', 'unavailable'),
])
def test_absent_evidence_stays_unknown_or_unavailable(reason, state):
    value = snapshot()
    readiness(value).update(state=state, reason=reason, observed_at=None, age_s=None,
                            runtime_id=None, fresh=False, checks=dict.fromkeys(_CHECKS))
    assert readiness(validate(value)) == readiness(value)


@pytest.mark.parametrize(('check', 'reason'), [
    ('physics_running', 'physics_not_advancing'),
    ('controls_fresh', 'feedback_stale'),
    ('gateway_connected', 'gateway_disconnected'),
    ('control_available', 'control_busy'),
])
def test_fresh_does_not_mean_healthy_and_later_checks_do_not_override_failure(check, reason):
    value = snapshot()
    readiness(value)['checks'][check] = False
    readiness(value).update(state='unavailable', reason=reason)
    result = validate(value)
    assert readiness(result)['fresh'] is True
    assert readiness(result)['state'] == 'unavailable'
    assert readiness(result)['reason'] == reason


def test_missing_runtime_is_unavailable_even_if_other_checks_are_true():
    value = snapshot()
    readiness(value).update(state='unavailable', reason='runtime_unavailable', runtime_id=None)
    assert readiness(validate(value))['reason'] == 'runtime_unavailable'


def test_restarted_runtime_is_reported_without_changing_catalog_revisions():
    before = snapshot()
    after = copy.deepcopy(before)
    readiness(after)['runtime_id'] = '59257806eb0c4a7c821afe22574c848a'
    old_result, new_result = validate(before), validate(after)
    assert readiness(old_result)['runtime_id'] != readiness(new_result)['runtime_id']
    assert old_result['cells'][0]['sources'][0]['catalog_revision'] == new_result['cells'][0]['sources'][0]['catalog_revision']
    assert readiness(old_result)['configuration_revision'] == readiness(new_result)['configuration_revision']


@pytest.mark.parametrize(('key', 'value'), [
    ('state', 'available'), ('state', 'unknown'), ('reason', 'test-private-marker'),
    ('fresh', 1), ('fresh', False), ('runtime_id', None), ('runtime_id', 'not-a-uuid'),
    ('runtime_id', _RUNTIME_ID.upper()), ('max_age_s', 11), ('max_age_s', True),
    ('age_s', True), ('age_s', -0.1), ('age_s', None), ('age_s', 10),
    ('age_s', math.inf), ('age_s', math.nan), ('age_s', 10 ** 400),
    ('observed_at', None), ('observed_at', '2026-12-26T00:00:00'),
    ('observed_at', '2026-12-26 00:00:00+00:00'),
    ('observed_at', '2026-02-30T00:00:00Z'),
    ('configuration_revision', 'sha256:' + 'c' * 64), ('admission', 'reserved'),
    ('checks', {}), ('checks', dict.fromkeys(_CHECKS, 1)),
])
def test_malformed_ready_evidence_is_rejected_without_reflecting_payload(key, value):
    invalid = snapshot()
    readiness(invalid)[key] = value
    with pytest.raises(ControlsError) as raised:
        validate(invalid)
    assert str(raised.value) == 'Cell broker returned an invalid or unsupported discovery catalog'
    assert 'test-private-marker' not in str(raised.value)


def test_unrecognized_or_incomplete_readiness_fields_are_rejected():
    value = snapshot()
    readiness(value)['private_detail'] = 'test-private-marker'
    with pytest.raises(ControlsError):
        validate(value)
    value = snapshot()
    del readiness(value)['observed_at']
    with pytest.raises(ControlsError):
        validate(value)


@pytest.mark.parametrize('failure', ['runtime_not_checked', 'observation_missing', 'observation_stale',
                                    'runtime_unavailable', 'physics_not_advancing', 'feedback_stale',
                                    'gateway_disconnected', 'control_busy'])
def test_reason_cannot_hide_ready_checks_or_observation_invariants(failure):
    value = snapshot()
    readiness(value).update(state='unavailable' if failure not in ('runtime_not_checked', 'observation_missing') else 'unknown',
                            reason=failure)
    with pytest.raises(ControlsError):
        validate(value)


async def test_v2_failure_does_not_silently_fall_back_to_v1():
    paths = []

    def respond(request):
        paths.append(request.url.path)
        return httpx.Response(404, json={'error': 'not_found'})

    async with httpx.AsyncClient(base_url='https://broker.test', transport=httpx.MockTransport(respond)) as http:
        async with WorldCompute(access_token='test-token', http=http, broker_http=http, room_factory=no_room) as wc:
            with pytest.raises(ControlsError, match='404'):
                await wc.discover(version=2)
    assert paths == ['/v2/discovery']


@pytest.mark.parametrize('version', [True, 0, 3, '2', None])
async def test_invalid_requested_version_fails_before_contacting_broker(version):
    def unexpected(request):
        raise AssertionError('An invalid version must not send a request')

    async with httpx.AsyncClient(transport=httpx.MockTransport(unexpected)) as http:
        async with WorldCompute(access_token='test-token', http=http, broker_http=http, room_factory=no_room) as wc:
            with pytest.raises(ValueError, match='version must be 1 or 2'):
                await wc.discover(version=version)


def test_v1_payload_cannot_be_mislabeled_as_measured_v2():
    with pytest.raises(ControlsError):
        _discovery.validate_discovery(catalog(), version=2)
    with pytest.raises(ControlsError):
        _discovery.validate_discovery(snapshot(), version=1)
