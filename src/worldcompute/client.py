"""Standalone HTTP admission and LiveKit transport; never direct motor access."""
import asyncio
import json
import math
import os
import sys
import time
from contextlib import asynccontextmanager
from urllib.parse import urlparse
from uuid import uuid4
import httpx
from ._token_cache import CachedGrant, KeyringTokenStore, TokenStoreUnavailable
from .session import RobotSession, ControlsError


_DEFAULT_BROKER_URL = 'https://world-compute-orchestrator.vercel.app'
_CLIENT_ID = 'world-compute-python'
_BASE_SCOPES = frozenset({'robot:read', 'simulator:control', 'offline_access'})


class _InvalidGrant(Exception):
    """A stored refresh token was rejected by the authorization server."""


class WorldCompute:
    def __init__(self, *, base_url='https://worldcompute.org', broker_url=None,
                 access_token=None, http=None, broker_http=None, room_factory=None,
                 token_store=None):
        broker_url = broker_url or os.environ.get('WC_BROKER_URL', _DEFAULT_BROKER_URL)
        url = urlparse(base_url)
        if url.scheme != 'https' or url.username or url.password or url.query or url.fragment or url.path not in ('', '/'):
            raise ValueError('base_url must be an HTTPS origin')
        broker = urlparse(broker_url)
        if (broker.scheme != 'https' or not broker.hostname or broker.username or broker.password
                or broker.query or broker.fragment or broker.path not in ('', '/')):
            raise ValueError('broker_url must be an HTTPS origin')
        self.base_url = base_url.rstrip('/')
        self.broker_url = broker_url.rstrip('/')
        self.access_token = access_token or os.environ.get('WC_ACCESS_TOKEN')
        self._refresh_token = None
        self._resource = self.base_url + "/mcp"
        self._scopes = frozenset()
        self._grant_id = ''
        self._expires = 0
        self._refresh_lock = asyncio.Lock()
        self._token_store = token_store if token_store is not None else KeyringTokenStore(self.base_url)
        self._cache_warning_shown = False
        self.http = http or httpx.AsyncClient(base_url=self.base_url, timeout=10, follow_redirects=False)
        self._owns_http = http is None
        self.broker_http = broker_http or httpx.AsyncClient(base_url=self.broker_url, timeout=10,
                                                            follow_redirects=False)
        self._owns_broker_http = broker_http is None
        self.room_factory = room_factory

    async def login(self, *, physical=False, open_browser=True, method='device', force=False):
        """Restore a saved sign-in, or authorize with a browser code.

        Args:
            physical: Request access to a physical robot when true.
            open_browser: Open the verification page on this computer.
            method: ``device`` by default, or ``loopback`` for desktop PKCE.
            force: Ignore a saved grant and authorize a different account.

        Returns:
            This client with an access token and, when available, a saved grant.
        """
        async with self._refresh_lock:
            if not force and self.access_token and (not physical or self._refresh_token is None
                                                     or 'robot:control' in self._scopes):
                return self
            if not force:
                cached = await self._load_grant()
                if cached and (not physical or 'robot:control' in cached.scopes):
                    if await self._refresh_grant(cached):
                        if not physical or 'robot:control' in self._scopes:
                            return self

            from .login import authorize
            tokens = await authorize(self.http, self.base_url, physical=physical,
                                     open_browser=open_browser, method=method)
            requested = _BASE_SCOPES | ({'robot:control'} if physical else set())
            await self._accept_tokens(tokens, requested, self._resource, str(uuid4()))
            if physical and 'robot:control' not in self._scopes:
                raise ControlsError('This account was not granted physical robot control')
            return self

    def _warn_cache_unavailable(self):
        if not self._cache_warning_shown:
            print('Secure credential store unavailable; sign-in will be needed next time.',
                  file=sys.stderr)
            self._cache_warning_shown = True

    async def _load_grant(self):
        try:
            return await asyncio.to_thread(self._token_store.load)
        except TokenStoreUnavailable:
            self._warn_cache_unavailable()
            return None

    async def _save_grant(self, grant):
        try:
            await asyncio.to_thread(self._token_store.save, grant)
        except TokenStoreUnavailable:
            self._warn_cache_unavailable()

    @staticmethod
    def _token_values(tokens, fallback_scopes):
        if not isinstance(tokens, dict):
            raise ControlsError('World Compute returned invalid sign-in tokens')
        access = tokens.get('access_token')
        refresh = tokens.get('refresh_token')
        scope = tokens.get('scope')
        try:
            expires = float(tokens.get('expires_in', 900))
        except (TypeError, ValueError) as error:
            raise ControlsError('World Compute returned invalid sign-in tokens') from error
        if (not isinstance(access, str) or not access or not math.isfinite(expires)
                or expires <= 0 or (refresh is not None and (not isinstance(refresh, str) or not refresh))
                or (scope is not None and not isinstance(scope, str))):
            raise ControlsError('World Compute returned invalid sign-in tokens')
        scopes = frozenset(scope.split()) if scope is not None else frozenset(fallback_scopes)
        return access, refresh, scopes, expires

    async def _accept_tokens(self, tokens, fallback_scopes, resource, grant_id, *, require_refresh=False):
        access, refresh, scopes, expires = self._token_values(tokens, fallback_scopes)
        resource = tokens.get('_resource', resource)
        if not isinstance(resource, str) or not resource.startswith('https://'):
            raise ControlsError('World Compute returned an invalid protected resource')
        if require_refresh and not refresh:
            raise ControlsError('World Compute did not rotate the login grant; authenticate again')
        if refresh:
            await self._save_grant(CachedGrant(refresh, resource, scopes, grant_id))
        elif not require_refresh:
            print('World Compute did not issue a reusable login grant; sign-in will be needed next time.',
                  file=sys.stderr)
        self.access_token = access
        self._refresh_token = refresh
        self._resource = resource
        self._scopes = scopes
        self._grant_id = grant_id
        self._expires = time.monotonic() + expires

    async def _request_refresh(self, grant):
        try:
            response = await self.http.post('/oauth/token', data={
                'grant_type': 'refresh_token', 'refresh_token': grant.refresh_token,
                'client_id': _CLIENT_ID, 'resource': grant.resource})
        except httpx.RequestError as error:
            raise ControlsError('Cannot reach World Compute to refresh sign-in') from error
        if response.status_code != 200:
            try:
                error_code = response.json().get('error')
            except (ValueError, AttributeError):
                error_code = None
            if error_code == 'invalid_grant' or response.status_code == 401:
                raise _InvalidGrant
            raise ControlsError(f'World Compute could not refresh sign-in (HTTP {response.status_code})')
        try:
            return response.json()
        except ValueError as error:
            raise ControlsError('World Compute returned invalid sign-in tokens') from error

    async def _refresh_grant(self, grant):
        for attempt in range(2):
            try:
                tokens = await self._request_refresh(grant)
            except _InvalidGrant:
                if attempt:
                    return False
                # Another process may have rotated this grant. Re-read secure
                # storage and retry once, without replaying any cell request.
                latest = await self._load_grant()
                if (latest is None or latest.grant_id != grant.grant_id
                        or latest.refresh_token == grant.refresh_token):
                    await asyncio.sleep(0.1)
                    latest = await self._load_grant()
                if (latest is None or latest.grant_id != grant.grant_id
                        or latest.refresh_token == grant.refresh_token):
                    return False
                grant = latest
                continue
            await self._accept_tokens(tokens, grant.scopes, grant.resource, grant.grant_id,
                                      require_refresh=True)
            return True
        return False

    async def logout(self):
        """Revoke the saved refresh grant and forget this website's login."""
        async with self._refresh_lock:
            cached = await self._load_grant()
            token = cached.refresh_token if cached else self._refresh_token
            revocation_error = None
            if token:
                try:
                    response = await self.http.post('/oauth/token/revocation', data={
                        'token': token, 'token_type_hint': 'refresh_token', 'client_id': _CLIENT_ID})
                    if response.status_code != 200:
                        revocation_error = ControlsError(
                            f'Login forgotten locally, but server revocation returned HTTP {response.status_code}')
                except httpx.RequestError:
                    revocation_error = ControlsError(
                        'Login forgotten locally, but server revocation could not be confirmed')
            try:
                await asyncio.to_thread(self._token_store.delete)
            except TokenStoreUnavailable as error:
                raise ControlsError('Could not remove the saved login from the credential store') from error
            self.access_token = None
            self._refresh_token = None
            self._scopes = frozenset()
            self._grant_id = ''
            self._expires = 0
            if revocation_error:
                raise revocation_error

    async def _credentials(self):
        async with self._refresh_lock:
            if self._refresh_token and time.monotonic() >= self._expires - 60:
                grant = CachedGrant(self._refresh_token, self._resource, self._scopes, self._grant_id)
                if not await self._refresh_grant(grant):
                    raise ControlsError('Login expired; call await wc.login() again')
        if not self.access_token:
            raise ControlsError('Call await wc.login() or provide WC_ACCESS_TOKEN')
        return {'Authorization':'Bearer '+self.access_token}

    async def _request(self, method, path, body=None):
        response = await self.http.request(method, path, headers=await self._credentials(), json=body)
        if not response.is_success:
            raise ControlsError(f'World Compute HTTP {response.status_code}: request rejected; do not replay motion automatically')
        return response.json()

    async def robots(self):
        return (await self._request('GET', '/api/sdk/v1/robots'))['robots']

    async def _broker_request(self, method, path, body=None):
        response = await self.broker_http.request(method, path, headers=await self._credentials(), json=body)
        if not response.is_success:
            code = response.json().get('error', 'request_rejected') if response.headers.get('content-type', '').startswith('application/json') else 'request_rejected'
            raise ControlsError(f'Cell broker rejected request ({response.status_code}: {code})')
        return response.json()

    async def cells(self):
        """List cells granted to the current World Compute account."""
        return (await self._broker_request('GET', '/v1/cells'))['cells']

    @asynccontextmanager
    async def cell(self, cell_id, *, access='observe'):
        """Join one broker cell room and expose its caller-bound control API.

        Args:
            cell_id: Enrolled cell identifier.
            access: ``observe`` or ``control``. Control requires login with
                ``physical=True`` and a control grant for this cell.
        """
        from urllib.parse import quote
        from .cell import CellSession

        if access not in ('observe', 'control'):
            raise ValueError('access must be observe or control')
        if not isinstance(cell_id, str) or not cell_id:
            raise ValueError('cell_id must be a nonempty string')
        if self.room_factory is None:
            from livekit import rtc
            room = rtc.Room()
        else:
            room = self.room_factory()
        session = None
        try:
            grant = await self._broker_request('POST', '/v1/cells/'+quote(cell_id,safe='')+'/access',
                                               {'access': access})
            if grant.get('cell_id') != cell_id or grant.get('access') != access:
                raise ControlsError('Cell broker returned an unexpected grant')
            credentials = grant['livekit']
            await room.connect(credentials['url'], credentials['token'])
            station = 'wc-cell-' + cell_id
            deadline = time.monotonic() + 10
            while station not in room.remote_participants:
                if time.monotonic() >= deadline:
                    raise ControlsError('Cell did not join the LiveKit room')
                await asyncio.sleep(.1)
            session = CellSession(room.local_participant, station, grant)
            if hasattr(room, 'on'):
                room.on('disconnected', lambda *args: setattr(session, 'failure',
                                                              ControlsError('LiveKit disconnected')))
            if access == 'control':
                await session.claim()
            try:
                yield session
            except BaseException:
                try:
                    await session.close()
                except Exception:
                    # Preserve the original failure. Disconnecting the room
                    # still triggers the gateway's owner cleanup.
                    pass
                raise
            else:
                await session.close()
        finally:
            await room.disconnect()

    @asynccontextmanager
    async def robot(self, robot_id, *, mode='simulation'):
        from uuid import uuid4
        from urllib.parse import quote
        if mode not in ('simulation', 'physical'):
            raise ValueError('mode must be simulation or physical')
        if self.room_factory is None:
            from livekit import rtc
            room = rtc.Room()
        else:
            room = self.room_factory()
        session = None
        try:
            live = await self._request('POST', '/api/sdk/v1/live-token', {})
            await room.connect(live['url'], live['token'])
            # The production station joins on demand. Wait before requesting its
            # ten-second admission ticket; never retry an uncertain command.
            station = live.get('station', 'canary:station')
            deadline = time.monotonic() + 30
            while station not in room.remote_participants:
                if time.monotonic() >= deadline:
                    raise ControlsError('Station did not join LiveKit within 30 seconds')
                await asyncio.sleep(.1)
            admission = await self._request('POST', '/api/sdk/v1/robots/'+quote(robot_id,safe='')+'/sessions', {
                'request_id':str(uuid4()), 'mode':mode, 'identity':live['identity'], 'binding':live['binding']})
            created = json.loads(await room.local_participant.perform_rpc(
                destination_identity=admission['station'], method='wc.controls.v1',
                payload=json.dumps({'ticket':admission['ticket']}), response_timeout=5))
            if created['status'] not in (200,201):
                raise ControlsError('Session creation rejected')
            body = created['body']
            if body['robot_id'] != robot_id or body['mode'] != mode:
                raise ControlsError('Session identity mismatch; command not sent')
            session = RobotSession(room.local_participant, admission['station'], body, created.get('server_time'))
            # Prevent continued input after disconnect; never reconnect/replay automatically.
            if hasattr(room, 'on'):
                room.on('disconnected', lambda *args: setattr(session, 'failure', ControlsError('LiveKit disconnected')))
            async with session:
                yield session
        finally:
            await room.disconnect()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        if self._owns_http:
            await self.http.aclose()
        if self._owns_broker_http:
            await self.broker_http.aclose()
