"""OAuth credential reuse without a browser or a live World Compute service."""

from urllib.parse import parse_qs

import httpx
import pytest

from worldcompute import ControlsError, WorldCompute
from worldcompute._token_cache import CachedGrant, KeyringTokenStore, TokenStoreUnavailable
from worldcompute import login as oauth_login


RESOURCE = "https://issuer.test/mcp"
READ_SCOPES = frozenset({"robot:read", "simulator:control", "offline_access"})
CONTROL_SCOPES = READ_SCOPES | {"robot:control"}


@pytest.fixture(autouse=True)
def clear_environment_token(monkeypatch):
    monkeypatch.delenv("WC_ACCESS_TOKEN", raising=False)


class MemoryStore:
    def __init__(self, grant=None):
        self.grant = grant
        self.saved = []
        self.deleted = 0
        self.loaded = 0

    def load(self):
        self.loaded += 1
        return self.grant

    def save(self, grant):
        self.grant = grant
        self.saved.append(grant)

    def delete(self):
        self.grant = None
        self.deleted += 1


def grant(token="saved-refresh", scopes=READ_SCOPES):
    return CachedGrant(refresh_token=token, resource=RESOURCE, scopes=frozenset(scopes))


def assert_saved_grant(store, token, scopes=READ_SCOPES):
    assert store.grant.refresh_token == token
    assert store.grant.resource == RESOURCE
    assert store.grant.scopes == frozenset(scopes)
    assert store.grant.grant_id


def tokens(access="new-access", refresh="new-refresh", scopes=READ_SCOPES, *, expires_in=900):
    return {"access_token": access, "refresh_token": refresh,
            "scope": " ".join(sorted(scopes)), "_resource": RESOURCE,
            "expires_in": expires_in}


@pytest.mark.asyncio
async def test_first_login_saves_refresh_grant(monkeypatch):
    store = MemoryStore()
    calls = []

    async def authorize(_http, _origin, **options):
        calls.append(options)
        return tokens()

    monkeypatch.setattr(oauth_login, "authorize", authorize)
    async with httpx.AsyncClient(base_url="https://wc.test") as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=store) as wc:
            await wc.login(open_browser=False)
            assert wc.access_token == "new-access"

    assert len(calls) == 1
    assert_saved_grant(store, "new-refresh")


@pytest.mark.asyncio
async def test_next_process_refreshes_cached_grant_without_browser(monkeypatch):
    store = MemoryStore(grant())
    requests = []

    async def no_browser(*_args, **_kwargs):
        raise AssertionError("Cached login must not open authorization")

    def respond(request):
        requests.append(request)
        refreshed = tokens("rotated-access", "rotated-refresh")
        refreshed.pop("_resource")  # Refresh responses need not repeat discovery metadata.
        return httpx.Response(200, json=refreshed)

    monkeypatch.setattr(oauth_login, "authorize", no_browser)
    async with httpx.AsyncClient(base_url="https://wc.test",
                                 transport=httpx.MockTransport(respond)) as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=store) as wc:
            await wc.login()
            assert wc.access_token == "rotated-access"

    assert len(requests) == 1
    assert requests[0].url.path == "/oauth/token"
    assert parse_qs(requests[0].content.decode()) == {
        "grant_type": ["refresh_token"], "refresh_token": ["saved-refresh"],
        "client_id": ["world-compute-python"], "resource": [RESOURCE]}
    assert store.grant == grant("rotated-refresh")


@pytest.mark.asyncio
async def test_refresh_during_use_persists_rotated_token(monkeypatch):
    store = MemoryStore()
    seen_authorization = []

    async def authorize(*_args, **_kwargs):
        return tokens("first-access", "first-refresh", expires_in=1)

    def respond(request):
        if request.url.path == "/oauth/token":
            assert parse_qs(request.content.decode())["refresh_token"] == ["first-refresh"]
            refreshed = tokens("second-access", "second-refresh")
            refreshed.pop("_resource")
            return httpx.Response(200, json=refreshed)
        assert request.url.path == "/api/sdk/v1/robots"
        seen_authorization.append(request.headers["authorization"])
        return httpx.Response(200, json={"robots": []})

    monkeypatch.setattr(oauth_login, "authorize", authorize)
    async with httpx.AsyncClient(base_url="https://wc.test",
                                 transport=httpx.MockTransport(respond)) as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=store) as wc:
            await wc.login()
            assert await wc.robots() == []

    assert seen_authorization == ["Bearer second-access"]
    assert_saved_grant(store, "second-refresh")
    assert [item.refresh_token for item in store.saved] == ["first-refresh", "second-refresh"]


@pytest.mark.asyncio
async def test_read_only_grant_reauthorizes_for_physical_control(monkeypatch):
    store = MemoryStore(grant())
    calls = []

    async def authorize(_http, _origin, **options):
        calls.append(options)
        return tokens("physical-access", "physical-refresh", CONTROL_SCOPES)

    def no_refresh(request):
        if request.url.path == "/oauth/token":
            raise AssertionError("Read-only grant must not be reused for physical control")
        return httpx.Response(200)

    monkeypatch.setattr(oauth_login, "authorize", authorize)
    async with httpx.AsyncClient(base_url="https://wc.test",
                                 transport=httpx.MockTransport(no_refresh)) as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=store) as wc:
            await wc.login(physical=True)

    assert len(calls) == 1 and calls[0]["physical"] is True
    assert_saved_grant(store, "physical-refresh", CONTROL_SCOPES)


@pytest.mark.asyncio
async def test_physical_login_reports_scope_denial(monkeypatch):
    store = MemoryStore()

    async def authorize(*_args, **_kwargs):
        return tokens("read-access", "read-refresh", READ_SCOPES)

    monkeypatch.setattr(oauth_login, "authorize", authorize)
    async with httpx.AsyncClient(base_url="https://wc.test") as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=store) as wc:
            with pytest.raises(ControlsError, match="not granted physical robot control"):
                await wc.login(physical=True)

    assert_saved_grant(store, "read-refresh")


@pytest.mark.asyncio
async def test_force_login_replaces_cached_account_grant(monkeypatch):
    store = MemoryStore(grant())
    calls = []

    async def authorize(*_args, **_kwargs):
        calls.append(True)
        return tokens("other-access", "other-refresh")

    def no_refresh(request):
        if request.url.path == "/oauth/token":
            raise AssertionError("Forced login must not reuse the saved grant")
        return httpx.Response(200)

    monkeypatch.setattr(oauth_login, "authorize", authorize)
    async with httpx.AsyncClient(base_url="https://wc.test",
                                 transport=httpx.MockTransport(no_refresh)) as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=store) as wc:
            await wc.login(force=True)
            assert wc.access_token == "other-access"

    assert calls == [True]
    assert_saved_grant(store, "other-refresh")


@pytest.mark.asyncio
async def test_invalid_cached_grant_falls_back_to_browser(monkeypatch):
    store = MemoryStore(grant())
    calls = []

    async def authorize(*_args, **_kwargs):
        calls.append(True)
        return tokens("replacement-access", "replacement-refresh")

    def respond(request):
        assert request.url.path == "/oauth/token"
        return httpx.Response(400, json={"error": "invalid_grant"})

    monkeypatch.setattr(oauth_login, "authorize", authorize)
    async with httpx.AsyncClient(base_url="https://wc.test",
                                 transport=httpx.MockTransport(respond)) as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=store) as wc:
            await wc.login()
            assert wc.access_token == "replacement-access"

    assert calls == [True]
    assert_saved_grant(store, "replacement-refresh")


@pytest.mark.asyncio
async def test_parallel_refresh_uses_newly_saved_rotation(monkeypatch):
    store = MemoryStore(grant("original-refresh"))
    seen = []

    async def no_browser(*_args, **_kwargs):
        raise AssertionError("A parallel rotation should not require sign-in")

    def respond(request):
        refresh = parse_qs(request.content.decode())["refresh_token"][0]
        seen.append(refresh)
        if refresh == "original-refresh":
            store.grant = grant("parallel-refresh")
            return httpx.Response(400, json={"error": "invalid_grant"})
        assert refresh == "parallel-refresh"
        return httpx.Response(200, json=tokens("current-access", "current-refresh"))

    monkeypatch.setattr(oauth_login, "authorize", no_browser)
    async with httpx.AsyncClient(base_url="https://wc.test",
                                 transport=httpx.MockTransport(respond)) as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=store) as wc:
            await wc.login()
            assert wc.access_token == "current-access"

    assert seen == ["original-refresh", "parallel-refresh"]
    assert store.grant == grant("current-refresh")


@pytest.mark.asyncio
async def test_transient_refresh_failure_keeps_grant_and_does_not_prompt(monkeypatch):
    store = MemoryStore(grant())

    async def no_browser(*_args, **_kwargs):
        raise AssertionError("Transient failures must not trigger authorization")

    monkeypatch.setattr(oauth_login, "authorize", no_browser)
    async with httpx.AsyncClient(base_url="https://wc.test",
                                 transport=httpx.MockTransport(
                                     lambda _request: httpx.Response(503, json={"error": "server_error"}))) as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=store) as wc:
            with pytest.raises(ControlsError):
                await wc.login()

    assert store.grant == grant()
    assert store.deleted == 0


@pytest.mark.asyncio
async def test_logout_revokes_cached_refresh_token_and_deletes_it():
    store = MemoryStore(grant())
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200)

    async with httpx.AsyncClient(base_url="https://wc.test",
                                 transport=httpx.MockTransport(respond)) as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=store) as wc:
            await wc.logout()
            assert wc.access_token is None

    assert len(requests) == 1
    assert requests[0].url.path == "/oauth/token/revocation"
    assert parse_qs(requests[0].content.decode()) == {
        "token": ["saved-refresh"], "token_type_hint": ["refresh_token"],
        "client_id": ["world-compute-python"]}
    assert store.grant is None
    assert store.deleted == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["argument", "environment"])
async def test_explicit_access_token_takes_precedence(monkeypatch, source):
    store = MemoryStore(grant())

    async def no_browser(*_args, **_kwargs):
        raise AssertionError("Explicit token must not trigger authorization")

    def no_refresh(_request):
        raise AssertionError("Explicit token must not refresh saved credentials")

    monkeypatch.setattr(oauth_login, "authorize", no_browser)
    options = {"access_token": "explicit-access"} if source == "argument" else {}
    if source == "environment":
        monkeypatch.setenv("WC_ACCESS_TOKEN", "explicit-access")
    async with httpx.AsyncClient(base_url="https://wc.test",
                                 transport=httpx.MockTransport(no_refresh)) as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=store, **options) as wc:
            await wc.login()
            assert await wc._credentials() == {"Authorization": "Bearer explicit-access"}

    assert store.loaded == 0
    assert store.saved == []
    assert store.deleted == 0


def test_keyring_store_round_trip_without_real_keychain(monkeypatch):
    import keyring

    class Backend:
        pass

    Backend.__module__ = "keyring.backends.macOS"
    values = {}
    monkeypatch.setattr(keyring, "get_keyring", lambda: Backend())
    monkeypatch.setattr(keyring, "get_password", lambda service, account: values.get((service, account)))
    monkeypatch.setattr(keyring, "set_password",
                        lambda service, account, value: values.__setitem__((service, account), value))
    monkeypatch.setattr(keyring, "delete_password",
                        lambda service, account: values.pop((service, account)))

    first = KeyringTokenStore("https://wc.test")
    second = KeyringTokenStore("https://other.test")
    first.save(grant())
    assert first.load() == grant()
    assert second.load() is None
    first.delete()
    assert first.load() is None


def test_plaintext_keyring_backend_is_rejected(monkeypatch):
    import keyring

    class Backend:
        pass

    Backend.__module__ = "keyrings.alt.file"
    monkeypatch.setattr(keyring, "get_keyring", lambda: Backend())
    with pytest.raises(TokenStoreUnavailable):
        KeyringTokenStore("https://wc.test").load()


@pytest.mark.asyncio
async def test_unavailable_credential_store_keeps_interactive_login_usable(monkeypatch, capsys):
    class UnavailableStore:
        def load(self):
            raise TokenStoreUnavailable

        def save(self, _grant):
            raise TokenStoreUnavailable

    async def authorize(*_args, **_kwargs):
        return tokens()

    monkeypatch.setattr(oauth_login, "authorize", authorize)
    async with httpx.AsyncClient(base_url="https://wc.test") as http:
        async with WorldCompute(base_url="https://wc.test", http=http,
                                broker_http=http, token_store=UnavailableStore()) as wc:
            await wc.login()
            assert wc.access_token == "new-access"

    assert capsys.readouterr().err.count("Secure credential store unavailable") == 1
