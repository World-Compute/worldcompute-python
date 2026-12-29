"""HTTP discovery preserves catalog meaning without opening a cell session."""

import time

import httpx
import pytest

from worldcompute import ControlsError, WorldCompute


def catalog():
    return {
        'schema_version': 1,
        'cells': [{
            'id': 'yam-lab', 'name': 'YAM lab', 'access': 'observe',
            'sources': [{
                'host_id': 'gpu-pc', 'status': 'ok',
                'checked_at': '2026-12-25T22:00:00Z',
                'loaded_at': '2026-12-25T21:00:00.123456+00:00',
                'catalog_revision': 'sha256:' + 'a' * 64,
                'configurations': [{
                    'id': 'yam-simulation', 'name': 'YAM simulation (planned)',
                    'description': 'A declared configuration; runtime not implemented.',
                    'revision': 'sha256:' + 'b' * 64,
                    'components': [{'id': 'simulated-arm', 'kind': 'simulated'}],
                    'execution_targets': [{
                        'id': 'simulation', 'component_ids': ['simulated-arm'],
                        'readiness': {'state': 'unknown', 'reason': 'runtime_not_checked'},
                    }],
                }],
            }],
        }],
    }


def no_room():
    raise AssertionError('Discovery must not create a LiveKit room')


async def discover_response(response):
    def respond(request):
        assert request.method == 'GET'
        assert request.url == 'https://broker.test/v1/discovery'
        assert request.headers['Authorization'] == 'Bearer test-access-token'
        return response

    async with httpx.AsyncClient(base_url='https://broker.test',
                                transport=httpx.MockTransport(respond)) as http:
        async with WorldCompute(access_token='test-access-token', http=http,
                                broker_http=http, room_factory=no_room) as wc:
            return await wc.discover()


async def test_discovery_preserves_partial_results_and_unknown_readiness():
    expected = catalog()
    expected['future_metadata'] = {'retained': True}
    expected['cells'][0]['sources'].append({
        'host_id': 'second-host', 'status': 'unavailable',
        'checked_at': '2026-12-25T22:00:00Z', 'reason': 'auth_failed',
    })
    result = await discover_response(httpx.Response(200, json=expected))
    assert result == expected
    healthy, failed = result['cells'][0]['sources']
    assert healthy['configurations'][0]['execution_targets'][0]['readiness'] == {
        'state': 'unknown', 'reason': 'runtime_not_checked',
    }
    assert 'configurations' not in failed
    assert 'available' not in healthy


@pytest.mark.parametrize('empty_kind', ['no_grants', 'no_hosts', 'no_configurations'])
async def test_distinct_empty_success_results(empty_kind):
    expected = catalog()
    if empty_kind == 'no_grants':
        expected['cells'] = []
    elif empty_kind == 'no_hosts':
        expected['cells'][0]['sources'] = []
    else:
        expected['cells'][0]['sources'][0]['configurations'] = []
    assert await discover_response(httpx.Response(200, json=expected)) == expected


async def test_discovery_and_existing_presence_list_use_separate_routes():
    paths = []
    expected = catalog()
    presence = [{'id': 'yam-lab', 'name': 'YAM lab', 'access': 'observe', 'online': False}]

    def respond(request):
        paths.append(request.url.path)
        assert request.method == 'GET'
        if request.url.path == '/v1/discovery':
            return httpx.Response(200, json=expected)
        assert request.url.path == '/v1/cells'
        return httpx.Response(200, json={'cells': presence})

    async with httpx.AsyncClient(base_url='https://broker.test',
                                transport=httpx.MockTransport(respond)) as http:
        async with WorldCompute(access_token='test-token', http=http,
                                broker_http=http, room_factory=no_room) as wc:
            assert await wc.discover() == expected
            assert await wc.cells() == presence
    assert paths == ['/v1/discovery', '/v1/cells']


async def test_discovery_refreshes_an_expired_access_token_without_device_login():
    calls = []
    saved = []

    class Store:
        def save(self, grant):
            saved.append(grant)

    def respond(request):
        calls.append((request.method, request.url.path))
        if request.url.path == '/oauth/token':
            assert request.method == 'POST'
            assert b'grant_type=refresh_token' in request.content
            return httpx.Response(200, json={
                'access_token': 'test-refreshed-access',
                'refresh_token': 'test-rotated-refresh',
                'expires_in': 900, 'scope': 'robot:read offline_access',
            })
        assert request.url.path == '/v1/discovery'
        assert request.headers['Authorization'] == 'Bearer test-refreshed-access'
        return httpx.Response(200, json=catalog())

    async with httpx.AsyncClient(base_url='https://broker.test',
                                transport=httpx.MockTransport(respond)) as http:
        async with WorldCompute(access_token='test-expired-access', http=http,
                                broker_http=http, room_factory=no_room,
                                token_store=Store()) as wc:
            wc._refresh_token = 'test-old-refresh'
            wc._scopes = frozenset({'robot:read', 'offline_access'})
            wc._grant_id = 'test-grant'
            wc._expires = time.monotonic() - 1
            assert await wc.discover() == catalog()
    assert calls == [('POST', '/oauth/token'), ('GET', '/v1/discovery')]
    assert len(saved) == 1 and saved[0].refresh_token == 'test-rotated-refresh'


async def test_missing_login_fails_before_contacting_broker(monkeypatch):
    monkeypatch.delenv('WC_ACCESS_TOKEN', raising=False)

    def unexpected_request(request):
        raise AssertionError('Unauthenticated discovery must not send a request')

    async with httpx.AsyncClient(transport=httpx.MockTransport(unexpected_request)) as http:
        async with WorldCompute(http=http, broker_http=http, room_factory=no_room) as wc:
            with pytest.raises(ControlsError, match='Call await wc.login'):
                await wc.discover()


@pytest.mark.parametrize(('path', 'value'), [
    (('schema_version',), 2),
    (('schema_version',), True),
    (('schema_version',), None),
    (('cells',), {}),
    (('cells', 0), 'malformed-cell'),
    (('cells', 0, 'sources', 0, 'status'), 'unexpected-status'),
    (('cells', 0, 'sources', 0, 'configurations'), None),
    (('cells', 0, 'sources', 0, 'configurations', 0, 'components'), []),
    (('cells', 0, 'sources', 0, 'configurations', 0, 'execution_targets', 0, 'readiness'), None),
    (('cells', 0, 'sources', 0, 'configurations', 0, 'execution_targets', 0, 'readiness'),
     {'state': 'unknown'}),
])
async def test_invalid_catalog_has_a_stable_error(path, value):
    invalid = catalog()
    parent = invalid
    for field in path[:-1]:
        parent = parent[field]
    parent[path[-1]] = value
    with pytest.raises(ControlsError, match='invalid or unsupported discovery catalog'):
        await discover_response(httpx.Response(200, json=invalid))


async def test_failed_source_cannot_masquerade_as_an_empty_success():
    invalid = catalog()
    source = invalid['cells'][0]['sources'][0]
    source.update(status='unavailable', reason='timeout', configurations=[])
    with pytest.raises(ControlsError, match='invalid or unsupported discovery catalog'):
        await discover_response(httpx.Response(200, json=invalid))


@pytest.mark.parametrize('body', ['not JSON', 'null', '[]'])
async def test_malformed_success_is_a_controls_error(body):
    with pytest.raises(ControlsError, match='invalid JSON response'):
        await discover_response(httpx.Response(200, text=body))


@pytest.mark.parametrize('body', [
    'not JSON', '[]', 'null', '{"error": {"private": "test-response-marker"}}',
    '{"error": "test-response-marker"}',
])
async def test_rejected_response_never_reflects_arbitrary_error_bodies(body):
    with pytest.raises(ControlsError) as raised:
        await discover_response(httpx.Response(503, text=body,
                                               headers={'content-type': 'application/json'}))
    assert str(raised.value) == 'Cell broker rejected request (503: request_rejected)'
    assert 'test-response-marker' not in str(raised.value)


@pytest.mark.parametrize(('status', 'code'), [(401, 'auth_required'), (403, 'access_denied'),
                                            (503, 'authorization_unavailable')])
async def test_broker_denials_keep_known_error_codes(status, code):
    with pytest.raises(ControlsError, match=f'{status}: {code}'):
        await discover_response(httpx.Response(status, json={'error': code}))


async def test_transport_failure_is_bounded_and_does_not_retry():
    calls = []

    def timeout(request):
        calls.append(request)
        raise httpx.ReadTimeout('test-private-transport-message', request=request)

    async with httpx.AsyncClient(base_url='https://broker.test',
                                transport=httpx.MockTransport(timeout)) as http:
        async with WorldCompute(access_token='test-token', http=http,
                                broker_http=http, room_factory=no_room) as wc:
            with pytest.raises(ControlsError) as raised:
                await wc.discover()
    assert str(raised.value) == 'Cannot reach the cell broker'
    assert len(calls) == 1
