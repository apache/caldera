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

"""Tests for the config handler (ConfigApi in app/api/v2/handlers/config_api.py) through its routes: PATCH
/api/v2/config/main answers 403 for exfil_dir and leaves it as it was, GET /api/v2/config/main still shows it, and
PATCH still updates a property that may be changed. No answer of the server holds a password, key or token of the
configuration."""
import copy

from http import HTTPStatus

import pytest
from aiohttp import web

from app.api.v2.handlers.config_api import ConfigApi
from app.api.v2.responses import json_request_validation_middleware
from app.api.v2.security import authentication_required_middleware_factory
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

KEYS = dict(red={'KEY': 'ADMIN123'}, blue={'KEY': 'BLUEADMIN123'})


@pytest.fixture
async def config_client(aiohttp_client, api_v2_client):
    """Takes the services api_v2_client sets up -> a client for an app that serves ConfigApi's routes behind the
    same middlewares as the v2 API."""
    services = {name: BaseService.get_service(name) for name in ('auth_svc', 'data_svc', 'file_svc')}
    app = web.Application(middlewares=[authentication_required_middleware_factory(services['auth_svc']),
                                       json_request_validation_middleware])
    ConfigApi(services).add_routes(app)
    return await aiohttp_client(app)


class TestConfigApi:

    @pytest.mark.parametrize('team', ['red', 'blue'])
    @pytest.mark.parametrize('value', ['/', '/etc', 'relative/path'])
    async def test_update_main_config_refuses_exfil_dir(self, config_client, team, value):
        exfil_dir = BaseWorld.get_config('exfil_dir')
        try:
            resp = await config_client.patch('/config/main', headers=KEYS[team],
                                             json=dict(prop='exfil_dir', value=value))
            assert resp.status == HTTPStatus.FORBIDDEN
            assert (await resp.json())['details'] == dict(property='exfil_dir')
            assert BaseWorld.get_config('exfil_dir') == exfil_dir
        finally:
            BaseWorld.set_config('main', 'exfil_dir', exfil_dir)

    async def test_get_main_config_shows_exfil_dir(self, config_client):
        resp = await config_client.get('/config/main', headers=KEYS['red'])
        assert resp.status == HTTPStatus.OK
        assert (await resp.json())['exfil_dir'] == BaseWorld.get_config('exfil_dir')

    async def test_update_main_config_changes_an_allowed_property(self, config_client):
        prop = 'test.config_api.allowed'
        try:
            resp = await config_client.patch('/config/main', headers=KEYS['red'], json=dict(prop=prop, value='on'))
            assert resp.status == HTTPStatus.OK
            assert (await resp.json())[prop] == 'on'
            assert BaseWorld.get_config(prop) == 'on'
        finally:
            BaseWorld.get_config().pop(prop, None)

    async def test_every_other_setting_shown_can_be_saved(self, config_client, monkeypatch):
        """The settings page sends back each setting as text, one at a time."""
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', copy.deepcopy(BaseWorld.get_config()))
        shown = await (await config_client.get('/config/main', headers=KEYS['red'])).json()
        for prop in shown.keys() - {'plugins', 'exfil_dir'}:
            resp = await config_client.patch('/config/main', headers=KEYS['red'], json=dict(prop=prop, value='new'))
            assert resp.status == HTTPStatus.OK, prop
            assert (await resp.json()) == {**shown, prop: 'new'}
            BaseWorld.set_config('main', prop, shown[prop])

    @pytest.mark.parametrize('team', ['red', 'blue'])
    async def test_no_answer_holds_a_secret(self, api_v2_client, config_client, monkeypatch, shipped_secrets, team):
        """Puts a marker in every secret setting, then asks for the configuration and for every page and listing of
        the core server that takes no parameter."""
        markers = {name: f'marker-{number}-' for number, name in enumerate(shipped_secrets)
                   if name not in ('api_key_blue', 'api_key_red')}  # stored as hashes; the login needs them
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', {**BaseWorld.get_config(), **markers})
        paths = {route.resource.canonical for route in api_v2_client.app.router.routes()
                 if route.method == 'GET' and '{' not in route.resource.canonical} - {'/logout'}
        assert {'/api/v2/deploy_commands', '/advanced/configurations'} <= paths

        answers = {path: await api_v2_client.get(path, headers=KEYS[team], allow_redirects=False) for path in paths}
        answers['settings'] = await config_client.get('/config/main', headers=KEYS[team])
        answers['saved setting'] = await config_client.patch('/config/main', headers=KEYS[team],
                                                             json=dict(prop='reports_dir', value='/tmp'))
        answers['legacy agent configuration'] = await api_v2_client.post(
            '/api/rest', headers=KEYS[team], json=dict(index='agent_configuration', ability_id='none'))

        for name in ('/api/v2/deploy_commands', 'settings', 'saved setting', 'legacy agent configuration'):
            assert answers[name].status == HTTPStatus.OK, name
            assert 'app.contact.http' in await answers[name].text(), name
        assert not {name for name, answer in answers.items() if 'marker-' in await answer.text()}
