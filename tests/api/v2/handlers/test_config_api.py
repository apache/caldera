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

"""Tests for the config handler (ConfigApi in app/api/v2/handlers/config_api.py) through its routes. PATCH
/api/v2/config/main changes a few settings, after a check of the new value, and answers 403 for every other one; GET
/api/v2/config/main still shows it. PATCH /api/v2/config/agents and the legacy index 'agents' change the lists of
abilities a new agent gets only as far as the user can see the abilities. No answer of the server holds a password, key
or token of the configuration.

The settings come from conf/default.yml and the lists of abilities from the schema of the request, so a new one is
tested without a change here. The tables below hold what these files cannot tell:

- FILE_ONLY: the settings that are shown, but changed in the configuration file only, and why.
- EXAMPLES: values that can be saved for a setting, with the value that is stored, and values that cannot.
"""
import copy

from http import HTTPStatus
from pathlib import Path

import marshmallow as ma
import pytest
import yaml
from aiohttp import web

from app.api.v2.handlers.config_api import ConfigApi
from app.api.v2.managers import config_api_manager
from app.api.v2.responses import json_request_validation_middleware
from app.api.v2.schemas.config_schemas import AgentConfigUpdateSchema
from app.api.v2.security import authentication_required_middleware_factory
from app.contacts.tunnels.tunnel_ssh import Tunnel
from app.objects.c_ability import Ability
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

KEYS = dict(red={'KEY': 'ADMIN123'}, blue={'KEY': 'BLUEADMIN123'})
ACCESS = dict(red=(BaseWorld.Access.RED, BaseWorld.Access.APP), blue=(BaseWorld.Access.BLUE, BaseWorld.Access.APP))

READ_AT_START = 'the server reads it at the start'
FOLDER = 'names a folder or file of the server'
FILE_ONLY = {
    'api_upload_max_size_mb': READ_AT_START,
    'app.contact.dns.domain': READ_AT_START,
    'app.contact.dns.socket': READ_AT_START,
    'app.contact.ftp.host': READ_AT_START,
    'app.contact.ftp.port': READ_AT_START,
    'app.contact.ftp.server.dir': FOLDER,
    'app.contact.ftp.user': READ_AT_START,
    'app.contact.html': READ_AT_START,
    'app.contact.slack.bot_id': READ_AT_START,
    'app.contact.slack.channel_id': READ_AT_START,
    'app.contact.tcp': READ_AT_START,
    'app.contact.tunnel.ssh.host_key_file': FOLDER,
    'app.contact.tunnel.ssh.socket': READ_AT_START,
    'app.contact.tunnel.ssh.user_name': READ_AT_START,
    'app.contact.udp': READ_AT_START,
    'app.contact.websocket': READ_AT_START,
    'client_max_size_mb': READ_AT_START,
    'exfil_dir': FOLDER,
    'plugins': 'a list, the property "plugin" adds to it',
    'reachable_host_traits': 'a list, and the API takes text',
    'reports_dir': FOLDER,
    'session_expiration_days': READ_AT_START,
}
EXAMPLES = {
    'ability_refresh': (
        {'1': 1, '60': 60, '999999999': 999999999},
        ['0', '-1', '1.5', 'often', '', '9' * 400]),
    'app.contact.http': (
        {address: address.strip() for address in (
            'http://10.10.10.10:8888', 'https://192.168.138.10:443', 'http://localhost:8888', 'HTTPS://server.example',
            'https://server.example/caldera/', 'http://caldera_server:8888', 'http://[::1]:8888', ' http://10.0.2.2:8888 ')},
        ['', '0.0.0.0:8888', 'ftp://server.example', 'http://', 'http://:8888', 'http://server:0', 'http://server:65536',
         'http://server:port', 'http://[::1', 'http://user@server', 'http://server?a=b',
         *('http://server/a%sb' % character for character in ' "\'$;`|\\\n')]),
    'objects.planners.default': (
        {'config-api-planner': 'config-api-planner'},
        ['', 'no-such-planner']),
}
ABILITY_LISTS = [name for name, field in AgentConfigUpdateSchema().fields.items()
                 if isinstance(field, ma.fields.List) and not field.dump_only]


def shipped_settings():
    with open(Path(__file__).parents[4] / 'conf' / 'default.yml') as config:
        return set(yaml.safe_load(config))


@pytest.fixture
async def config_client(aiohttp_client, api_v2_client, monkeypatch):
    """Takes the services api_v2_client sets up -> a client for an app that serves ConfigApi's routes behind the
    same middlewares as the v2 API. The configuration is a copy, so a test may change it."""
    for name in ('main', 'agents'):
        monkeypatch.setitem(BaseWorld._app_configuration, name, copy.deepcopy(BaseWorld.get_config(name=name)))
    services = {name: BaseService.get_service(name) for name in ('auth_svc', 'data_svc', 'file_svc')}
    await services['data_svc'].store(Planner(name='config-api-planner'))
    await services['data_svc'].store(Plugin(name='config-api-plugin'))
    app = web.Application(middlewares=[authentication_required_middleware_factory(services['auth_svc']),
                                       json_request_validation_middleware])
    ConfigApi(services).add_routes(app)
    await services['auth_svc'].apply(app, BaseWorld.get_config('users'))
    return await aiohttp_client(app)


@pytest.fixture
async def abilities(config_client):
    """Stores two abilities of every access -> their ids by access."""
    data_svc = BaseService.get_service('data_svc')
    ids = {access: ['%s-%s' % (access.name.lower(), number) for number in range(2)] for access in BaseWorld.Access}
    for access, ability_ids in ids.items():
        for ability_id in ability_ids:
            ability = await data_svc.store(Ability(ability_id=ability_id, name=ability_id))
            ability.access = access
    return ids


@pytest.fixture
def save_ability_list(config_client, api_v2_client):
    """Saves one list of abilities as a user of a team, through the v2 or the legacy API -> the answer."""
    async def _save(api, team, name, ability_ids):
        if api == 'v2':
            return await config_client.patch('/config/agents', headers=KEYS[team], json={name: ability_ids})
        settings = dict(dict.fromkeys(ABILITY_LISTS), sleep_min=30, sleep_max=60, watchdog=0, untrusted=90, implant_name='')
        settings[name] = ', '.join(ability_ids)
        return await api_v2_client.put('/api/rest', headers=KEYS[team], json=dict(settings, index='agents'))
    return _save


class TestConfigApi:

    def test_every_shipped_setting_is_classified(self):
        """A new setting of conf/default.yml has to be named in one of the three groups: hidden in SENSITIVE_CONFIG_PROPS,
        changed through the API in CHANGEABLE_CONFIG_PROPS (with EXAMPLES here), or shown only in FILE_ONLY here."""
        hidden = config_api_manager.SENSITIVE_CONFIG_PROPS
        changeable = config_api_manager.CHANGEABLE_CONFIG_PROPS
        assert sorted([*hidden, *changeable, *FILE_ONLY]) == sorted(shipped_settings())
        assert set(EXAMPLES) == changeable

    @pytest.mark.parametrize('team', KEYS)
    async def test_update_main_config_refuses_every_other_setting(self, config_client, team):
        before = copy.deepcopy(BaseWorld.get_config())
        shown = await (await config_client.get('/config/main', headers=KEYS[team])).json()
        others = (shipped_settings() - set(EXAMPLES)) | {'ldap', 'new.setting', 'objects.adversaries.default'}
        accepted = {}
        for prop in sorted(others):
            for value in ('new', '', str(before.get(prop))):
                resp = await config_client.patch('/config/main', headers=KEYS[team], json=dict(prop=prop, value=value))
                if resp.status == HTTPStatus.FORBIDDEN:
                    assert (await resp.json())['details'] == dict(property=prop)
                else:
                    accepted[prop] = resp.status
        assert accepted == {}
        assert BaseWorld.get_config() == before
        assert await (await config_client.get('/config/main', headers=KEYS[team])).json() == shown
        assert shown.keys() == shipped_settings() - config_api_manager.SENSITIVE_CONFIG_PROPS

    @pytest.mark.parametrize('prop', EXAMPLES)
    async def test_update_main_config_saves_a_value_the_server_can_use(self, config_client, prop):
        for value, stored in EXAMPLES[prop][0].items():
            resp = await config_client.patch('/config/main', headers=KEYS['red'], json=dict(prop=prop, value=value))
            assert resp.status == HTTPStatus.OK, value
            assert (await resp.json())[prop] == stored
            assert BaseWorld.get_config(prop) == stored

    @pytest.mark.parametrize('prop', EXAMPLES)
    async def test_update_main_config_refuses_a_value_the_server_cannot_use(self, config_client, prop):
        before = copy.deepcopy(BaseWorld.get_config())
        accepted = []
        for value in EXAMPLES[prop][1]:
            resp = await config_client.patch('/config/main', headers=KEYS['red'], json=dict(prop=prop, value=value))
            if resp.status != HTTPStatus.BAD_REQUEST:
                accepted.append(value)
        assert accepted == []
        assert BaseWorld.get_config() == before

    async def test_the_next_start_can_read_every_accepted_address(self, config_client):
        for address in EXAMPLES['app.contact.http'][0]:
            BaseWorld.set_config('main', 'app.contact.http', address.strip())
            assert all(0 < port < 65536 for port in Tunnel({})._read_contacts().ports), address

    async def test_update_main_config_adds_a_plugin_of_the_server(self, config_client):
        plugins = list(BaseWorld.get_config('plugins'))
        for _ in range(2):
            resp = await config_client.patch('/config/main', headers=KEYS['red'],
                                             json=dict(prop='plugin', value='config-api-plugin'))
            assert resp.status == HTTPStatus.OK
            assert (await resp.json())['plugins'] == [*plugins, 'config-api-plugin']
        for unknown in ('no-such-plugin', '../config-api-plugin', ''):
            resp = await config_client.patch('/config/main', headers=KEYS['red'], json=dict(prop='plugin', value=unknown))
            assert resp.status == HTTPStatus.BAD_REQUEST
        assert BaseWorld.get_config('plugins') == [*plugins, 'config-api-plugin']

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
                                                             json=dict(prop='ability_refresh', value='60'))
        answers['legacy agent configuration'] = await api_v2_client.post(
            '/api/rest', headers=KEYS[team], json=dict(index='agent_configuration', ability_id='none'))

        for name in ('/api/v2/deploy_commands', 'settings', 'saved setting', 'legacy agent configuration'):
            assert answers[name].status == HTTPStatus.OK, name
            assert 'app.contact.http' in await answers[name].text(), name
        assert not {name for name, answer in answers.items() if 'marker-' in await answer.text()}


@pytest.mark.parametrize('name', ABILITY_LISTS)
@pytest.mark.parametrize('team', KEYS)
@pytest.mark.parametrize('api', ['v2', 'legacy'])
class TestAgentAbilityLists:

    async def test_a_user_adds_only_abilities_they_can_see(self, abilities, save_ability_list, api, team, name):
        BaseWorld.set_config('agents', name, [])
        requested = [*(ability_id for ids in abilities.values() for ability_id in ids), 'no-such-ability']
        resp = await save_ability_list(api, team, name, requested)
        assert resp.status == HTTPStatus.OK
        assert (await resp.json())[name] == BaseWorld.get_config(name, 'agents')
        assert BaseWorld.get_config(name, 'agents') == [
            ability_id for access, ids in abilities.items() if access in ACCESS[team] for ability_id in ids]

    async def test_an_ability_the_user_cannot_see_stays(self, abilities, save_ability_list, api, team, name):
        stored = [ids[0] for ids in abilities.values()]
        unseen = [ids[0] for access, ids in abilities.items() if access not in ACCESS[team]]
        shared = abilities[BaseWorld.Access.APP][1]

        BaseWorld.set_config('agents', name, list(stored))
        await save_ability_list(api, team, name, [*stored, shared])  # the agents page sends the whole list
        assert BaseWorld.get_config(name, 'agents') == [*stored, shared]
        await save_ability_list(api, team, name, [shared])
        assert BaseWorld.get_config(name, 'agents') == [shared, *unseen]
        await save_ability_list(api, team, name, [])
        assert BaseWorld.get_config(name, 'agents') == unseen
        await save_ability_list(api, team, name, unseen * 2)
        assert BaseWorld.get_config(name, 'agents') == unseen

    async def test_an_ability_that_is_not_loaded_goes(self, abilities, save_ability_list, api, team, name):
        BaseWorld.set_config('agents', name, ['no-such-ability'])
        await save_ability_list(api, team, name, ['no-such-ability'])
        assert BaseWorld.get_config(name, 'agents') == []

    async def test_a_list_is_made_when_there_is_none(self, abilities, save_ability_list, api, team, name):
        BaseWorld.get_config(name='agents').pop(name, None)
        shared = abilities[BaseWorld.Access.APP]
        await save_ability_list(api, team, name, shared)
        assert BaseWorld.get_config(name, 'agents') == shared
