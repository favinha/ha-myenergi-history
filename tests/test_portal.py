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


if __name__ == '__main__':
    unittest.main()
