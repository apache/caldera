# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

import json

import pytest

from http import HTTPStatus
from unittest import mock

from app.objects.c_plugin import Plugin
from app.service.auth_svc import HEADER_API_KEY
from app.service.plugin_svc import PluginChangeFailed, PluginChangeRefused, PluginService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

RED_KEY, BLUE_KEY = 'ADMIN123', 'BLUEADMIN123'  # of conf/default.yml


@pytest.fixture
def test_plugin(event_loop, api_v2_client):
    plugin = Plugin(name="test_plugin", enabled=True, description="a test plugin", address="test_address")
    event_loop.run_until_complete(BaseService.get_service('data_svc').store(plugin))
    return plugin


@pytest.fixture
def expected_test_plugin_dump(test_plugin):
    return test_plugin.display_schema.dump(test_plugin)


class StubPluginService:
    """Writes down what it is asked to do, and answers as the test wants."""

    def __init__(self):
        self.asked, self.error = [], None

    async def switch(self, plugin, enabled):
        self.asked.append((plugin.name, enabled))
        if self.error:
            raise self.error
        return dict(saved=True, reasons=[])

    async def reload(self, plugin):
        return await self.switch(plugin, 'reload')


@pytest.fixture
def plugin_svc(test_plugin):
    services = BaseService.get_services()
    before = services.pop('plugin_svc', None)
    services['plugin_svc'] = StubPluginService()
    yield services['plugin_svc']
    del services['plugin_svc']
    if before:
        services['plugin_svc'] = before


@pytest.fixture
def send(api_v2_client):
    """Send a request as somebody. The headers are those of the web interface when nothing else is said."""
    async def _send(method, path, body='{}', user=None, key=None, **headers):
        origin = str(api_v2_client.make_url('')).rstrip('/')
        sent = {'Content-Type': 'application/json', 'Origin': origin, **{name.replace('_', '-'): value for name, value in headers.items()}}
        api_v2_client.session.cookie_jar.clear()
        if user:
            async with api_v2_client.post('/enter', data=dict(username=user, password='admin'), allow_redirects=False) as resp:
                assert (resp.status, resp.headers['Location']) == (HTTPStatus.FOUND, '/')
        if key:
            sent[HEADER_API_KEY] = key
        sent = {name: value for name, value in sent.items() if value is not None}
        skip = () if 'Content-Type' in sent else ('Content-Type',)
        async with api_v2_client.request(method, path, data=body, headers=sent, skip_auto_headers=skip) as resp:
            text = await resp.text()
            return resp.status, json.loads(text) if text.startswith('{') else text
    return _send


def change_routes():
    """Every address that changes a plugin, as the server has it, with a body that it accepts."""
    routes = [(route.method, route.resource.canonical) for route in BaseService.get_service('app_svc').application.router.routes()
              if '/plugins' in route.resource.canonical and route.method not in ('GET', 'HEAD', 'OPTIONS')]
    assert len(routes) >= 2
    return [(method, path.replace('{name}', 'test_plugin'), '{}' if path.endswith('/reload') else '{"enabled": false}') for method, path in routes]


SWITCH = ('PATCH', '/api/v2/plugins/test_plugin')
RELOAD = ('POST', '/api/v2/plugins/test_plugin/reload')


class TestWhoMayChangePlugins:
    async def test_every_change_is_for_red_and_from_this_server(self, api_v2_client, plugin_svc, send):
        auth_svc = BaseService.get_service('auth_svc')
        await auth_svc.create_user('odd', auth_svc.user_map['red'].password, 'a group that core does not know')
        good = str(api_v2_client.make_url('')).rstrip('/')
        refused = {
            401: [dict(), dict(key='wrong')],
            403: [dict(user='blue'), dict(user='odd'), dict(key=BLUE_KEY), dict(user='blue', body='no json'), dict(key=BLUE_KEY, body='{"x": 1}'),
                  dict(user='red', Origin=None), dict(user='red', Origin='null'), dict(user='red', Origin=''),
                  dict(user='red', Origin='http://other.example'), dict(user='red', Origin=good + '1'), dict(user='red', Origin=good + '.other.example'),
                  dict(user='red', Origin=None, Referer=good), dict(user='red', Origin='http://other.example', Host='caldera.example'),
                  dict(user='red', Content_Type='text/plain'), dict(user='red', Content_Type=None),
                  dict(user='red', Content_Type='application/x-www-form-urlencoded'), dict(key=RED_KEY, Origin='http://other.example'),
                  dict(user='red', Origin='http://other.example', X_Forwarded_Host='other.example', Forwarded='host=other.example'),
                  dict(user='red', Origin='http://other.example', X_Original_Host='other.example', X_Host='other.example'),
                  dict(key=RED_KEY, Origin='null'), dict(key=RED_KEY, Content_Type='text/plain')],
        }
        for method, path, body in change_routes():
            for status, callers in refused.items():
                for caller in callers:
                    answer, _ = await send(method, path, **{'body': body, **caller})
                    assert (answer, plugin_svc.asked) == (status, []), (method, path, caller)
            for caller in (dict(user='red'), dict(key=RED_KEY), dict(key=RED_KEY, Origin=None), dict(user='red', Content_Type='application/json; charset=utf-8')):
                answer, _ = await send(method, path, body, **caller)
                assert (answer, len(plugin_svc.asked)) == (200, 1), (method, path, caller)
                plugin_svc.asked.clear()

    async def test_behind_a_proxy(self, plugin_svc, send):
        """A proxy that passes the Host header on needs nothing else. The answer to all others says what to set."""
        for host in ('caldera.example', 'caldera.example:8443'):
            assert (await send(*SWITCH, '{"enabled": false}', user='red', Origin='https://' + host, Host=host))[0] == 200
        status, answer = await send(*SWITCH, '{"enabled": false}', user='red', Origin='https://caldera.example', Host='127.0.0.1:8888')
        assert status == 403 and 'proxy' in answer['details']['reasons'][0] and '`Host`' in answer['details']['reasons'][0]

    async def test_no_header_ends_in_a_server_error(self, api_v2_client, api_cookies, plugin_svc):
        """Whatever a header holds, the answer is a yes or a refusal, and a refused request asks for nothing."""
        good = {'Content-Type': 'application/json', 'Origin': str(api_v2_client.make_url('')).rstrip('/')}
        # Python cannot read the first ones as an address, and the others neither as a number, a date nor a list
        texts = ('http://[::1', 'http://caldera]:x', '\u2100', '', ' ', ';', '=', '%', '"', '[/red]', '-1', 'a' * 5000)
        headers = (*good, HEADER_API_KEY, 'Referer', 'Cookie', 'User-Agent', 'Accept', 'Accept-Language', 'Accept-Encoding',
                   'Authorization', 'X-Forwarded-For', 'X-Forwarded-Host', 'X-Requested-With', 'If-Modified-Since', 'Range')
        answers = set()
        for method, path, body in change_routes():
            for header in headers:
                for text in texts:
                    async with api_v2_client.request(method, path, data=body, headers={**good, header: text}, cookies=api_cookies) as resp:
                        assert resp.status in (200, 401, 403), (method, path, header, text)
                    assert len(plugin_svc.asked) == (resp.status == 200), (method, path, header, text)
                    plugin_svc.asked.clear()
                    answers.add(resp.status)
        assert answers >= {200, 403}

    async def test_plugin_of_the_other_team(self, plugin_svc, send, test_plugin):
        test_plugin.access = BaseWorld.Access.BLUE
        assert (await send(*SWITCH, '{"enabled": false}', user='red'))[0] == 200
        assert (await send(*SWITCH, '{"enabled": false}', user='blue'))[0] == 403

    async def test_every_attempt_is_logged_in_one_clean_line(self, plugin_svc, send, caplog):
        caplog.set_level('INFO')
        name = '%5B%2Fred%5D%0Aroot%20' + 'x' * 100
        attempts = [
            (dict(user='red'), SWITCH[1], 'who=user:red', 'plugin=test_plugin action=off result=done'),
            (dict(user='blue'), SWITCH[1], 'who=user:blue', 'action=change result=refused reason=Only a red user may change plugins'),
            (dict(key=RED_KEY), SWITCH[1], 'who=key:red', 'result=done'),
            (dict(user='red', body='{}'), SWITCH[1], 'who=user:red', 'result=refused reason=ValidationError'),
            (dict(user='red'), '/api/v2/plugins/' + name, 'who=user:red', 'plugin=??red??root?xxx'),
        ]
        for caller, path, who, text in attempts:
            caplog.clear()
            await send('PATCH', path, **{'body': '{"enabled": false}', **caller})
            lines = [record.getMessage() for record in caplog.records if 'Plugin change' in record.getMessage()]
            assert len(lines) == 1 and who in lines[0] and text in lines[0]
            assert not set('[]\n') & set(lines[0]) and len(lines[0]) < 350


class TestChangePlugins:
    async def test_answer(self, plugin_svc, send, test_plugin):
        for route, body, asked in ((SWITCH, '{"enabled": true}', True), (SWITCH, '{"enabled": false}', False), (RELOAD, '{}', 'reload')):
            assert await send(*route, body, user='red') == (200, dict(test_plugin.display, saved=True, reasons=[]))
            assert plugin_svc.asked.pop() == ('test_plugin', asked)

    @pytest.mark.parametrize('route, body, status', [
        (SWITCH, '{}', 422), (SWITCH, '{"enabled": "true"}', 422), (SWITCH, '{"enabled": 1}', 422), (SWITCH, '{"enabled": null}', 422),
        (SWITCH, '{"enabled": true, "force": true}', 422), (SWITCH, '[]', 422), (SWITCH, 'true', 422), (RELOAD, '{"force": true}', 422),
        (RELOAD, '[]', 422), (SWITCH, '{"enabled": tru', 400), (SWITCH, '', 400), (SWITCH, b'\xff\xfe', 400), (RELOAD, '', 400), (RELOAD, '[' * 100000, 400),
    ])
    async def test_bad_body(self, plugin_svc, send, route, body, status):
        answer, _ = await send(*route, body, user='red')
        assert (answer, plugin_svc.asked) == (status, [])

    async def test_unknown_charset(self, plugin_svc, send):
        assert (await send(*SWITCH, '{"enabled": true}', user='red', Content_Type='application/json; charset=nope'))[0] == 415
        assert plugin_svc.asked == []

    @pytest.mark.parametrize('name', ['999', '..%2Ftest_plugin', 'Test_Plugin'])
    async def test_unknown_plugin(self, plugin_svc, send, name):
        assert (await send('PATCH', f'/api/v2/plugins/{name}', '{"enabled": true}', user='red'))[0] == 404
        assert plugin_svc.asked == []

    async def test_refused(self, plugin_svc, send):
        plugin_svc.error = PluginChangeRefused('The plugin is in use', reasons=['reason %d' % n for n in range(27)])
        status, answer = await send(*SWITCH, '{"enabled": false}', user='red')
        assert (status, answer['error'], len(answer['details']['reasons'])) == (409, 'The plugin is in use', 21)
        assert answer['details']['reasons'][-1] == 'and 7 more'
        plugin_svc.error = PluginChangeRefused('Another plugin change is running', plugin='other')
        assert await send(*RELOAD, user='red') == (409, dict(error='Another plugin change is running', details=dict(plugin='other')))

    async def test_failed(self, plugin_svc, send, test_plugin):
        plugin_svc.error = PluginChangeFailed('The plugin could not be started', reasons=['ValueError: no'])
        test_plugin.leftovers = ['a task']
        assert await send(*RELOAD, user='red') == (500, dict(error='The plugin could not be started',
                                                             details=dict(state='needs_restart', reasons=['ValueError: no'])))

    async def test_documentation_names_the_body(self, api_v2_client, api_cookies):
        async with api_v2_client.get('/api/docs/swagger.json', cookies=api_cookies) as resp:
            docs = await resp.json()
        for method, path, _ in change_routes():
            parameters = docs['paths'][path.replace('test_plugin', '{name}')][method.lower()]['parameters']
            assert [p['in'] for p in parameters] == ['path', 'body']
            schema = parameters[1]['schema']['$ref'].rsplit('/', 1)[1]
            assert schema in docs['definitions']

    async def test_documentation_names_every_field_of_an_answer(self, api_v2_client, api_cookies, send):
        """Each address for plugins, as the server has it, answers with the fields that its documentation names, each of the type
        that it says, and with no other.
        The service for plugins is the real one: a field that only it adds counts too."""
        services = BaseService.get_services()
        services['plugin_svc'] = PluginService()
        async with api_v2_client.get('/api/docs/swagger.json', cookies=api_cookies) as resp:
            docs = await resp.json()
        pages = [(method.upper(), path) for path, methods in docs['paths'].items() if '/plugins' in path for method in methods if method != 'head']
        assert len(pages) >= 4
        different, types = {}, dict(string=str, boolean=bool, integer=int, number=(int, float), array=list, object=dict)
        try:
            for method, path in pages:
                data_svc = services['data_svc']
                data_svc.ram['plugins'].clear()
                plugin = await data_svc.store(Plugin(name='test_plugin', enabled=True, description='x', address='x'))
                plugin.supports = Plugin.LIVE_ACTIONS
                not_loaded = {name: mock.AsyncMock(return_value=['ability "one"']) for name in ('_reload', '_switch')}
                with mock.patch.multiple(PluginService, **not_loaded):
                    status, answer = await send(method, path.replace('{name}', plugin.name), '{}' if method != 'PATCH' else '{"enabled": true}', user='red')
                assert status == 200, (method, path, answer)
                answer = json.loads(answer)[0] if isinstance(answer, str) else answer
                schema = docs['paths'][path][method.lower()]['responses']['200']['schema']
                named = docs['definitions'][schema.get('items', schema)['$ref'].rsplit('/', 1)[1]]['properties']
                if set(named) != set(answer):
                    different[method, path] = dict(only_in_the_answer=set(answer) - set(named), only_in_the_documentation=set(named) - set(answer))
                for name in set(named) & set(answer):
                    entries = answer[name] if named[name]['type'] == 'array' and isinstance(answer[name], list) else []
                    if type(answer[name]) is not types[named[name]['type']] or any(type(e) is not types[named[name]['items']['type']] for e in entries):
                        different[method, path, name] = named[name], answer[name]
        finally:
            del services['plugin_svc']
            services['data_svc'].ram['plugins'].clear()
        assert different == {}


class TestPluginsApi:
    async def test_get_plugins(self, api_v2_client, api_cookies, test_plugin, expected_test_plugin_dump):
        resp = await api_v2_client.get('/api/v2/plugins', cookies=api_cookies)
        plugins_list = await resp.json()
        assert len(plugins_list) == 1
        plugin_dict = plugins_list[0]
        assert plugin_dict == expected_test_plugin_dump

    async def test_unauthorized_get_plugins(self, api_v2_client, test_plugin):
        resp = await api_v2_client.get('/api/v2/plugins')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_plugin_by_id(self, api_v2_client, api_cookies, test_plugin, expected_test_plugin_dump):
        resp = await api_v2_client.get(f'/api/v2/plugins/{test_plugin.name}', cookies=api_cookies)
        plugin_dict = await resp.json()
        assert plugin_dict == expected_test_plugin_dump

    async def test_unauthorized_get_plugin_by_id(self, api_v2_client, test_plugin):
        resp = await api_v2_client.get(f'/api/v2/plugins/{test_plugin.name}')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_nonexistent_plugin_by_id(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/plugins/999', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND
