"""Local HTTP contract tests. All identities and tokens are synthetic."""
import asyncio
import importlib.util
import json
import pathlib
import unittest
from datetime import datetime, timezone

from aiohttp import ClientSession, DummyCookieJar, web
from aiohttp.test_utils import TestServer


def load(name):
    path = pathlib.Path(__file__).parents[1] / 'custom_components/myenergi_history' / (name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


portal = load('portal')
core = load('core')
UTC = timezone.utc
START = datetime(2026, 12, 7, tzinfo=UTC)
END = datetime(2026, 12, 8, tzinfo=UTC)
HEADER = 'Zappi Serial,Plugged Date,Plugged Time,Unplugged Date,Unplugged Time,Charge Start Date,Charge Start Time,Charge Stop Date,Charge Stop Time,Charge Delivered (kWh),Green Energy Delivered (kWh)\n'
CSV = HEADER + '123,12/7/2026,21:00,12/7/2026,23:59,12/7/2026,22:30,12/7/2026,23:30,4,1\n'


class Tokens:
    def __init__(self):
        self.calls = []

    async def async_get_id_token(self, *, force_refresh=False):
        self.calls.append(force_refresh)
        return 'synthetic-renewed-id' if force_refresh else 'synthetic-id'


class TestPortal(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.responses = [web.json_response(CSV)]
        self.server_error = None

        async def handle(request):
            self.requests.append({
                'method': request.method, 'path': request.path,
                'query': dict(request.query), 'auth': request.headers.get('Authorization'),
                'body': await request.json() if request.can_read_body else None,
            })
            if self.server_error:
                raise self.server_error
            return self.responses.pop(0)

        app = web.Application()
        app.router.add_route('*', '/{path:.*}', handle)
        self.server = TestServer(app)
        await self.server.start_server()
        self.origin = portal.ORIGIN
        portal.ORIGIN = str(self.server.make_url('')).rstrip('/')
        self.session = ClientSession(cookie_jar=DummyCookieJar())
        self.tokens = Tokens()
        self.client = portal.PortalClient(self.session, self.tokens)

    async def asyncTearDown(self):
        portal.ORIGIN = self.origin
        await self.session.close()
        await self.server.close()

    async def logs(self):
        return await self.client.async_download_charge_logs('123', START, END)

    async def test_charge_logs_wire_contract_and_existing_parser(self):
        text = await self.logs()
        request = self.requests[0]
        self.assertEqual(request['method'], 'GET')
        self.assertEqual(request['path'], '/api/ChargeLogs/DownloadData')
        self.assertEqual(request['query'], {
            'zappiSerials': '123', 'dateFormat': 'M/d/yyyy',
            'fromDate': '2026-12-07T00:00:00Z', 'toDate': '2026-12-08T00:00:00Z',
            'timezone': 'Europe/London',
        })
        self.assertEqual(request['auth'], 'Bearer synthetic-id')
        self.assertEqual(request['body'], None)
        parsed = core.parse_sessions_csv(text, END)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(next(iter(parsed.values()))['delivered_kwh'], 4)
        # Repeated exports replace the same ledger entry, never add energy.
        parsed.update(core.parse_sessions_csv(text, END))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(core.parse_sessions_csv('\ufeff' + text, END), parsed)

    async def test_hourly_wire_contract(self):
        groups = {'synthetic-device': [{'yr': 2026, 'mon': 12, 'dom': 7, 'h1b': 3600000}]}
        self.responses = [web.json_response({'status': True, 'content': groups})]
        self.assertEqual(await self.client.async_hourly_raw('synthetic-hub', START), groups)
        request = self.requests[0]
        self.assertEqual((request['method'], request['path']),
                         ('POST', '/api/Graphs/DevicesOfHubDataHourly'))
        self.assertEqual(request['body'], {
            'hubId': 'synthetic-hub', 'dayTimestampsUtc': [1796601600000], 'duration': 24,
        })
        self.assertEqual(request['query'], {})

    async def test_401_renews_once_and_replays_read_only_request(self):
        self.responses = [web.Response(status=401), web.json_response(CSV)]
        self.assertEqual(await self.logs(), CSV)
        self.assertEqual(self.tokens.calls, [False, True])
        self.assertEqual([r['auth'] for r in self.requests],
                         ['Bearer synthetic-id', 'Bearer synthetic-renewed-id'])
        self.assertEqual(self.requests[0]['query'], self.requests[1]['query'])

    async def test_repeated_401_stops(self):
        self.responses = [web.Response(status=401), web.Response(status=401)]
        with self.assertRaises(portal.PortalAuthError):
            await self.logs()
        self.assertEqual(len(self.requests), 2)

    async def test_errors_do_not_retry_or_disclose_bodies(self):
        for status, error in [(403, portal.PortalAuthError), (429, portal.PortalRateLimitError),
                              (500, portal.PortalError), (302, portal.PortalError)]:
            with self.subTest(status=status):
                self.requests.clear()
                self.responses = [web.Response(status=status, text='private body',
                                               headers={'Location': '/must-not-follow'})]
                with self.assertRaises(error) as raised:
                    await self.logs()
                self.assertNotIn('private body', str(raised.exception))
                self.assertNotIn('123', str(raised.exception))
                self.assertEqual(len(self.requests), 1)

    async def test_invalid_content_and_json_string_contract(self):
        for response in [web.Response(text='<html>sign in</html>'),
                         web.Response(text='invalid', content_type='application/json'),
                         web.json_response({'status': False, 'message': 'private body'}),
                         web.json_response(None), web.json_response([CSV])]:
            self.responses = [response]
            with self.assertRaises(portal.PortalError):
                await self.logs()

    async def test_size_limit(self):
        old_limit = portal.MAX_RESPONSE_BYTES
        portal.MAX_RESPONSE_BYTES = 10
        try:
            with self.assertRaises(portal.PortalError):
                await self.logs()
        finally:
            portal.MAX_RESPONSE_BYTES = old_limit

    async def test_invalid_hourly_envelopes(self):
        for payload in [[], {'status': False, 'message': 'private body'},
                        {'status': True, 'content': []},
                        {'status': True, 'content': {'device': {}}},
                        {'status': True, 'content': {'device': [None]}}]:
            self.responses = [web.json_response(payload)]
            with self.assertRaises(portal.PortalError):
                await self.client.async_hourly_raw('synthetic-hub', START)

    async def test_empty_groups_are_not_filled_with_zero(self):
        self.responses = [web.json_response({'status': True, 'content': {}})]
        self.assertEqual(await self.client.async_hourly_raw('synthetic-hub', START), {})

    async def test_provider_failure_is_redacted_before_network(self):
        async def fail(**kwargs):
            raise ValueError('private-token-value')
        self.tokens.async_get_id_token = fail
        with self.assertRaises(portal.PortalAuthError) as raised:
            await self.logs()
        self.assertNotIn('private-token-value', str(raised.exception))
        self.assertEqual(self.requests, [])

    async def test_invalid_provider_token_never_reaches_headers(self):
        for value in ('', 'synthetic\nprivate', 'synthetic\x00private', '\u2603'):
            async def invalid(**kwargs):
                return value
            self.tokens.async_get_id_token = invalid
            with self.assertRaises(portal.PortalAuthError):
                await self.logs()
        self.assertEqual(self.requests, [])

    async def test_cancellation_propagates(self):
        async def cancelled(**kwargs):
            raise asyncio.CancelledError
        self.tokens.async_get_id_token = cancelled
        with self.assertRaises(asyncio.CancelledError):
            await self.logs()

    async def test_connection_failure_redacted(self):
        await self.server.close()
        with self.assertRaises(portal.PortalError) as raised:
            await self.logs()
        self.assertEqual(str(raised.exception), 'Portal history connection failed')

    async def test_invalid_inputs_never_reach_network(self):
        for serial, start, end in [('123&other=1', START, END), ('123', END, START),
                                   ('123', START.replace(tzinfo=None), END)]:
            with self.assertRaises(ValueError):
                await self.client.async_download_charge_logs(serial, start, end)
        for hub, day in [('', START), ('hub', START.replace(hour=1)),
                         ('hub', START.replace(tzinfo=None))]:
            with self.assertRaises(ValueError):
                await self.client.async_hourly_raw(hub, day)
        self.assertEqual(self.requests, [])


class TestCsvBoundaries(unittest.TestCase):
    def test_ambiguous_dst_export_rejected(self):
        text = CSV.replace('12/7/2026', '10/25/2026').replace('21:00', '01:00')
        with self.assertRaises(ValueError):
            core.parse_sessions_csv(text, END)

    def test_wrong_csv_or_unfinished_session_rejected_or_skipped(self):
        with self.assertRaises(ValueError):
            core.parse_sessions_csv('error\nprivate message', END)
        text = CSV.replace('12/7/2026,23:59', '12/8/2026,01:00')
        self.assertEqual(core.parse_sessions_csv(text, END), {})


def auth_response(**changes):
    auth = {'IdToken': 'renewed-synthetic-id', 'RefreshToken': 'rotated-synthetic-refresh',
            'ExpiresIn': 3600, 'TokenType': 'Bearer'}
    auth.update(changes)
    return web.json_response({'AuthenticationResult': auth}, content_type='application/x-amz-json-1.1')


class TestCognitoRenewal(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests, self.saved = [], []
        self.responses = [auth_response()]
        self.now = 1000
        self.store_error = None
        self.gate = None

        async def handle(request):
            self.requests.append({'method': request.method, 'path': request.path,
                                  'headers': dict(request.headers),
                                  'body': await request.json() if request.can_read_body else None})
            if self.gate:
                await self.gate.wait()
            return self.responses.pop(0)

        app = web.Application()
        app.router.add_route('*', '/{path:.*}', handle)
        self.server = TestServer(app)
        await self.server.start_server()
        self.origin = portal.COGNITO_ORIGIN
        portal.COGNITO_ORIGIN = str(self.server.make_url('/'))
        self.session = ClientSession(cookie_jar=DummyCookieJar())
        self.tokens = portal.CognitoTokens('old-synthetic-id', 'old-synthetic-refresh', 2000,
                                          'synthetic-device-key')
        self.provider = self.make_provider()

    def make_provider(self):
        return portal.CognitoTokenProvider(self.session, 'syntheticPublicClient', self.tokens,
                                           async_store=self.store, clock=lambda: self.now)

    async def store(self, value):
        if self.store_error:
            raise self.store_error
        self.saved.append(value)

    async def asyncTearDown(self):
        portal.COGNITO_ORIGIN = self.origin
        await self.session.close()
        await self.server.close()

    async def test_cached_token_then_expiry_margin(self):
        self.assertEqual(await self.provider.async_get_id_token(), 'old-synthetic-id')
        self.assertEqual(self.requests, [])
        self.now = 1970
        self.assertEqual(await self.provider.async_get_id_token(), 'renewed-synthetic-id')
        self.assertEqual(self.saved[0].expires_at, 5570)
        self.assertEqual(await self.provider.async_get_id_token(), 'renewed-synthetic-id')
        self.assertEqual(len(self.requests), 1)

    async def test_force_refresh_wire_contract(self):
        self.assertEqual(await self.provider.async_get_id_token(force_refresh=True), 'renewed-synthetic-id')
        request = self.requests[0]
        self.assertEqual((request['method'], request['path']), ('POST', '/'))
        self.assertEqual(request['headers']['X-Amz-Target'],
                         'AWSCognitoIdentityProviderService.GetTokensFromRefreshToken')
        self.assertEqual(request['headers']['Content-Type'], 'application/x-amz-json-1.1')
        self.assertNotIn('Authorization', request['headers'])
        self.assertNotIn('Cookie', request['headers'])
        self.assertEqual(request['body'], {'ClientId': 'syntheticPublicClient',
                                          'RefreshToken': 'old-synthetic-refresh',
                                          'DeviceKey': 'synthetic-device-key'})

    async def test_rotation_is_saved_and_used_for_next_renewal(self):
        self.responses.append(auth_response(IdToken='second-synthetic-id'))
        await self.provider.async_get_id_token(force_refresh=True)
        self.assertEqual(self.saved[0].refresh_token, 'rotated-synthetic-refresh')
        self.assertEqual(await self.provider.async_get_id_token(force_refresh=True), 'second-synthetic-id')
        self.assertEqual(self.requests[1]['body']['RefreshToken'], 'rotated-synthetic-refresh')

    async def test_non_rotating_refresh_and_optional_device_key(self):
        self.tokens = portal.CognitoTokens('old-synthetic-id', 'old-synthetic-refresh', 2000)
        self.provider = self.make_provider()
        self.responses = [web.json_response({'AuthenticationResult': {
            'IdToken': 'renewed-synthetic-id', 'TokenType': 'Bearer', 'ExpiresIn': 3600}})]
        await self.provider.async_get_id_token(force_refresh=True)
        self.assertEqual(self.saved[0].refresh_token, 'old-synthetic-refresh')
        self.assertNotIn('DeviceKey', self.requests[0]['body'])

    async def test_concurrent_forced_refresh_is_coalesced(self):
        self.gate = asyncio.Event()
        tasks = [asyncio.create_task(self.provider.async_get_id_token(force_refresh=True))
                 for _ in range(4)]
        # Yield to all callers before allowing the HTTP response to complete.
        await asyncio.sleep(0)
        self.gate.set()
        self.assertEqual(await asyncio.gather(*tasks), ['renewed-synthetic-id'] * 4)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(self.saved), 1)

    async def test_failed_save_retries_storage_without_reusing_rotated_token(self):
        self.store_error = ValueError('synthetic-private-diagnostic')
        with self.assertRaises(portal.PortalError) as raised:
            await self.provider.async_get_id_token(force_refresh=True)
        self.assertNotIn('synthetic-private-diagnostic', str(raised.exception))
        self.assertEqual(len(self.requests), 1)
        self.store_error = None
        self.assertEqual(await self.provider.async_get_id_token(force_refresh=True), 'renewed-synthetic-id')
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.saved[0].refresh_token, 'rotated-synthetic-refresh')

    async def test_cancelled_save_keeps_rotation_pending(self):
        self.store_error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.provider.async_get_id_token(force_refresh=True)
        self.store_error = None
        self.assertEqual(await self.provider.async_get_id_token(), 'renewed-synthetic-id')
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(self.saved), 1)

    async def test_revoked_or_reused_credentials_are_cleared(self):
        errors = ['NotAuthorizedException', 'UserNotFoundException',
                  'TokenRevokedException', 'RefreshTokenReuseException']
        responses = [web.json_response({'__type': 'namespace#' + name, 'message': 'synthetic-private'},
                                       status=400) for name in errors]
        responses += [web.Response(status=status) for status in (401, 403)]
        for response in responses:
            with self.subTest(status=response.status):
                self.requests.clear()
                self.saved.clear()
                self.provider = self.make_provider()
                self.responses = [response]
                with self.assertRaises(portal.PortalAuthError):
                    await self.provider.async_get_id_token(force_refresh=True)
                self.assertEqual(self.saved, [None])
                with self.assertRaises(portal.PortalAuthError):
                    await self.provider.async_get_id_token()
                self.assertEqual(len(self.requests), 1)

    async def test_failed_clear_is_retried_without_network(self):
        self.responses = [web.Response(status=401)]
        self.store_error = ValueError('synthetic-private')
        with self.assertRaises(portal.PortalError):
            await self.provider.async_get_id_token(force_refresh=True)
        self.store_error = None
        with self.assertRaises(portal.PortalAuthError):
            await self.provider.async_get_id_token()
        self.assertEqual(self.saved, [None])
        self.assertEqual(len(self.requests), 1)

    async def test_rate_limits_transient_errors_and_redirects_do_not_retry(self):
        responses = [web.Response(status=429), web.Response(status=500),
                     web.Response(status=302, headers={'Location': '/must-not-follow'}),
                     web.json_response({'__type': 'TooManyRequestsException'}, status=400),
                     web.json_response({'__type': 'InvalidParameterException',
                                        'message': 'synthetic-private'}, status=400)]
        for response in responses:
            self.provider = self.make_provider()
            self.requests.clear()
            self.responses = [response]
            with self.assertRaises(portal.PortalError) as raised:
                await self.provider.async_get_id_token(force_refresh=True)
            self.assertNotIn('synthetic-private', str(raised.exception))
            self.assertEqual(len(self.requests), 1)
            self.assertEqual(await self.provider.async_get_id_token(), 'old-synthetic-id')
            self.assertEqual(self.saved, [])

    async def test_invalid_success_results_are_rejected(self):
        responses = [web.json_response([]), web.json_response({'AuthenticationResult': []}),
                     auth_response(IdToken=''), auth_response(RefreshToken=None),
                     auth_response(ExpiresIn=0), auth_response(ExpiresIn=True),
                     auth_response(ExpiresIn=float('nan')), auth_response(ExpiresIn='3600'),
                     auth_response(TokenType='Basic'), web.Response(text='not JSON'),
                     web.Response(text='invalid', content_type='application/x-amz-json-1.1')]
        for response in responses:
            self.responses = [response]
            with self.assertRaises(portal.PortalError):
                await self.provider.async_get_id_token(force_refresh=True)
        self.assertEqual(self.saved, [])

    async def test_auth_response_size_limit(self):
        old_limit = portal.MAX_AUTH_RESPONSE_BYTES
        portal.MAX_AUTH_RESPONSE_BYTES = 10
        try:
            with self.assertRaises(portal.PortalError):
                await self.provider.async_get_id_token(force_refresh=True)
        finally:
            portal.MAX_AUTH_RESPONSE_BYTES = old_limit

    async def test_memory_only_provider(self):
        provider = portal.CognitoTokenProvider(self.session, 'syntheticPublicClient', self.tokens,
                                               clock=lambda: self.now)
        self.assertEqual(await provider.async_get_id_token(force_refresh=True), 'renewed-synthetic-id')
        self.assertEqual(self.saved, [])

    async def test_provider_connection_error_is_redacted(self):
        await self.server.close()
        with self.assertRaises(portal.PortalError) as raised:
            await self.provider.async_get_id_token(force_refresh=True)
        self.assertEqual(str(raised.exception), 'Portal renewal connection failed')

    async def test_history_401_uses_real_provider_and_preserves_rate_limit_error(self):
        old_origin = portal.ORIGIN
        portal.ORIGIN = str(self.server.make_url('')).rstrip('/')
        try:
            client = portal.PortalClient(self.session, self.provider)
            self.responses = [web.Response(status=401), auth_response(), web.json_response(CSV)]
            self.assertEqual(await client.async_download_charge_logs('123', START, END), CSV)
            self.assertEqual([r['method'] for r in self.requests], ['GET', 'POST', 'GET'])
            self.assertEqual(self.requests[0]['headers']['Authorization'], 'Bearer old-synthetic-id')
            self.assertEqual(self.requests[2]['headers']['Authorization'], 'Bearer renewed-synthetic-id')
            self.responses = [web.Response(status=401), web.Response(status=429)]
            with self.assertRaises(portal.PortalRateLimitError):
                await client.async_download_charge_logs('123', START, END)
        finally:
            portal.ORIGIN = old_origin


class TestPrivateTokens(unittest.TestCase):
    def test_repr_hides_credentials_and_expiry(self):
        tokens = portal.CognitoTokens('synthetic-id', 'synthetic-refresh', 1234, 'synthetic-device')
        self.assertEqual(repr(tokens), 'CognitoTokens()')

    def test_invalid_credentials_and_expiry_are_rejected(self):
        for id_token, refresh, expiry in [('', 'synthetic-refresh', 2000),
                                           ('synthetic-id', '', 2000),
                                           ('synthetic-id', 'synthetic-refresh', True),
                                           ('synthetic-id', 'synthetic-refresh', float('inf')),
                                           ('synthetic-id\nsecret', 'synthetic-refresh', 2000),
                                           ('\u2603', 'synthetic-refresh', 2000),
                                           ('synthetic-id\x00secret', 'synthetic-refresh', 2000)]:
            with self.assertRaises(ValueError):
                portal.CognitoTokens(id_token, refresh, expiry)


if __name__ == '__main__':
    unittest.main()
