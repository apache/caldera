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
/api/v2/config/main changes every setting that it shows after a check of the new value, but not the folders and files of
the server: those are shown, and answered with 403. A changed setting is kept over a restart. PATCH /api/v2/config/agents
and the legacy index 'agents' change the lists of abilities a new agent gets only as far as the user can see the abilities.
No answer of the server holds a password, key or token of the configuration.

The settings come from conf/default.yml and the lists of abilities from the schema of the request, so a new one is
tested without a change here. The tables below hold what these files cannot tell:

- FILE_ONLY: the settings that are shown, but changed in the configuration file only, and why.
- EXAMPLES: values that can be saved for a setting, with the value that is stored, and values that cannot.
- NOT_PLAIN: characters that no setting takes.
"""
import copy
import re
import socket

from http import HTTPStatus
from pathlib import Path
from unittest import mock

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
from app.utility.base_world import SECONDS, BaseWorld
from app.utility.config_util import is_plain_name

KEYS = dict(red={'KEY': 'ADMIN123'}, blue={'KEY': 'BLUEADMIN123'})
ACCESS = dict(red=(BaseWorld.Access.RED, BaseWorld.Access.APP), blue=(BaseWorld.Access.BLUE, BaseWorld.Access.APP))

FOLDER_OR_FILE = 'names a folder or file that the server reads or writes'
BEHIND_A_PROXY = 'has to fit the limits of a proxy before the server'
FILE_ONLY = {
    'app.contact.ftp.server.dir': FOLDER_OR_FILE,
    'app.contact.tunnel.ssh.host_key_file': FOLDER_OR_FILE,
    'exfil_dir': FOLDER_OR_FILE,
    'live_updates_max_waiting': BEHIND_A_PROXY,
    'live_updates_wait_seconds': BEHIND_A_PROXY,
    'plugins': 'changed through its own address, /api/v2/plugins',
    'reports_dir': FOLDER_OR_FILE,
}


def same(*values):
    return {value: value for value in values}


def host_and_port(port):
    return same('0.0.0.0:1', 'localhost:65535', 'caldera_server.example:17010', f'10.0.2.2:{port}'), NO_HOST_AND_PORT


MEGABYTES = ({'1': 1, '25': 25, '1024': 1024}, ['', '0', '-1', '1.5', '1025', '01', 'many', '9' * 400])
NO_HOST_AND_PORT = ['', '17010', ':17010', '0.0.0.0', '0.0.0.0:', '0.0.0.0:0', '0.0.0.0:65536', '0.0.0.0:017010', '0.0.0.0:tcp',
                    '0.0.0.256:17010', '10.0.2:17010', '[::1]:17010', '::1:17010', 'http://0.0.0.0:17010', '-a:17010', 'a..b:17010']
PLAIN_NAME = (same('caldera_user', 'C012AB3CD', 'a-b.c', 'a' * 128), ['', '.', '-a', 'a' * 129, 'a/b', '../a', 'ä'])
EXAMPLES = {
    'ability_refresh': ({'1': 1, '60': 60, ' 86400 ': 86400}, ['', '0', '-1', '1.5', '86401', 'often', '9' * 400]),
    'api_upload_max_size_mb': MEGABYTES,
    'app.contact.dns.domain': (
        same('mycaldera.caldera', 'c2', 'a-b.example.org'),
        ['', '.', 'a.', '.a', 'a..b', '-a', '10.0.0.1', 'a/b', 'a:53', 'a' * 64, 'a.' * 127 + 'a']),
    'app.contact.dns.socket': host_and_port(17001),
    'app.contact.ftp.host': (
        same('0.0.0.0', '127.0.0.1', '::', 'fe80::1', 'localhost', 'caldera_server.example'),
        ['', '0.0.0.256', '1.2.3', ':::', 'fe80::1%a', '[::1]', '0.0.0.0:21', 'ftp://a']),
    'app.contact.ftp.port': ({'1': 1, '2121': 2121, '65535': 65535}, ['', '0', '-1', '65536', '021', 'ftp', '0.0.0.0:2121']),
    'app.contact.ftp.user': PLAIN_NAME,
    'app.contact.html': (
        same('/weather', '/a/b.html', '/~a/-b', '/apis'),
        ['', '/', 'weather', '//', '//a', '/a/', '/a//b', '/..', '/a/../b', '/{a}', '/{tail:.*}', '/a?b=c', '/a%20b', '/' + 'http://a']),
    'app.contact.http': (
        {address: address.strip() for address in (
            'http://10.10.10.10:8888', 'https://192.168.138.10:443', 'http://localhost:8888', 'HTTPS://server.example',
            'https://server.example/caldera/', 'http://caldera_server:8888', 'http://[::1]:8888', ' http://10.0.2.2:8888 ')},
        ['', '0.0.0.0:8888', 'ftp://server.example', 'http://', 'http://:8888', 'http://server:0', 'http://server:65536',
         'http://server:port', 'http://[::1', 'http://user@server', 'http://server?a=b']),
    'app.contact.slack.bot_id': PLAIN_NAME,
    'app.contact.slack.channel_id': PLAIN_NAME,
    'app.contact.tcp': host_and_port(17002),
    'app.contact.tunnel.ssh.socket': host_and_port(17003),
    'app.contact.tunnel.ssh.user_name': PLAIN_NAME,
    'app.contact.udp': host_and_port(17004),
    'app.contact.websocket': (  # port 7012 is the one that the running server has open
        same('0.0.0.0:7012', '127.0.0.1:7012'),
        [*NO_HOST_AND_PORT, '192.0.2.1:7012', '255.255.255.255:7012', 'caldera_server.example:7012', 'localhost:7012']),
    'client_max_size_mb': MEGABYTES,
    'objects.planners.default': (same('config-api-planner'), ['', 'no-such-planner']),
    'reachable_host_traits': (
        {'remote.host.fqdn': ['remote.host.fqdn'], 'host.name, remote.host.ip,': ['host.name', 'remote.host.ip'], '': [], ' , ': []},
        ['a b', 'a, b c', '../a', '-a', "['a', 'b']"]),
    'session_expiration_days': ({'0.5': 0.5, '1': 1, '365': 365},
                                ['', '0', '0.0', '0.01', '-1', '.5', '365.1', '366', '1e1', 'nan', 'never']),
}
NOT_PLAIN = ' "\'$;&`|<>(){}\\\n\0'
# A value of every kind that JSON knows, a few of them more than once. Each setting can use some of them and no others.
VALUES = [None, True, -1, 5, 5.5, '', '5', '-1', 'a b', 'name', '9' * 5000, [], [5], ['name'], [['name']], {}, {'name': 5}]
USABLE = {ma.fields.Integer: lambda value: type(value) is int and value >= 0,
          ma.fields.String: is_plain_name,
          ma.fields.List: lambda value: type(value) is list and all(type(entry) is str for entry in value)}
NOT_LEGACY = {'architecture'}  # the legacy API does not have this setting
AGENT_TEXTS = [name for name, field in AgentConfigUpdateSchema().fields.items() if isinstance(field, ma.fields.String) and not field.dump_only]
ABILITY_LISTS = [name for name, field in AgentConfigUpdateSchema().fields.items()
                 if isinstance(field, ma.fields.List) and not field.dump_only]
AGENT_SETTINGS = [(api, name) for api in ('v2', 'legacy') for name, field in AgentConfigUpdateSchema().fields.items()
                  if not field.dump_only and (api == 'v2' or name not in NOT_LEGACY)]
AGENT_TIMES = [name for name in AgentConfigUpdateSchema().fields if name in SECONDS]
LEGACY_NAMES = {'untrusted_timer': 'untrusted'}
LEGACY_AGENT_SETTINGS = dict(dict.fromkeys(ABILITY_LISTS), implant_name='', **{LEGACY_NAMES.get(name, name): SECONDS[name][1] for name in AGENT_TIMES})


def shipped_config():
    with open(Path(__file__).parents[4] / 'conf' / 'default.yml') as config:
        return yaml.safe_load(config)


def shipped_settings():
    return set(shipped_config())


@pytest.fixture
async def config_client(aiohttp_client, api_v2_client, monkeypatch):
    """Takes the services api_v2_client sets up -> a client for an app that serves ConfigApi's routes behind the
    same middlewares as the v2 API. The configuration is a copy, so a test may change it."""
    for name in ('main', 'agents'):
        monkeypatch.setitem(BaseWorld._app_configuration, name, copy.deepcopy(BaseWorld.get_config(name=name)))
    services = {name: BaseService.get_service(name) for name in ('auth_svc', 'data_svc', 'file_svc')}
    await services['data_svc'].store(Planner(name='config-api-planner'))
    await services['data_svc'].store(Plugin(name='config-api-plugin'))
    app = web.Application()
    ConfigApi(services).add_routes(app)
    await services['auth_svc'].apply(app, BaseWorld.get_config('users'))
    app.middlewares.extend([authentication_required_middleware_factory(services['auth_svc']), json_request_validation_middleware])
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
def save_agent_setting(config_client, api_v2_client):
    """Saves one setting of new agents as a user of a team, through the v2 or the legacy API -> the answer."""
    async def _save(api, team, name, value):
        if api == 'v2':
            return await config_client.patch('/config/agents', headers=KEYS[team], json={name: value})
        settings = dict(LEGACY_AGENT_SETTINGS, **{name: value})
        return await api_v2_client.put('/api/rest', headers=KEYS[team], json=dict(settings, index='agents'))
    return _save


@pytest.fixture
def save_ability_list(save_agent_setting):
    async def _save(api, team, name, ability_ids):
        return await save_agent_setting(api, team, name, ability_ids if api == 'v2' else ', '.join(ability_ids))
    return _save


@pytest.fixture
def save_agent_time(config_client, api_v2_client):
    """Saves one setting that is a number of seconds, through the v2 or the legacy API -> the answer."""
    async def _save(api, name, value):
        if api == 'v2':
            return await config_client.patch('/config/agents', headers=KEYS['red'], json={name: value})
        settings = dict(LEGACY_AGENT_SETTINGS, **{LEGACY_NAMES.get(name, name): value})
        return await api_v2_client.put('/api/rest', headers=KEYS['red'], json=dict(settings, index='agents'))
    return _save


class TestConfigApi:

    def test_every_shipped_setting_is_classified(self):
        """A new setting of conf/default.yml has to be named in one of the three groups: hidden in SENSITIVE_CONFIG_PROPS,
        changed through the API in CHANGEABLE_CONFIG_PROPS (with EXAMPLES here), or shown only in FILE_ONLY here."""
        hidden = config_api_manager.SENSITIVE_CONFIG_PROPS
        changeable = config_api_manager.CHANGEABLE_CONFIG_PROPS
        assert sorted([*hidden, *changeable, *FILE_ONLY]) == sorted(shipped_settings())
        assert set(EXAMPLES) == set(changeable)

    def test_no_setting_for_a_folder_or_file_is_changeable(self):
        named_so = {name for name in shipped_settings() if re.search('(^|[._])(dir|file|folder|path)$', name)}
        assert named_so == {name for name, reason in FILE_ONLY.items() if reason == FOLDER_OR_FILE}
        assert named_so.isdisjoint(config_api_manager.CHANGEABLE_CONFIG_PROPS)

    async def test_documentation_names_what_can_be_changed(self, api_v2_client, api_cookies):
        """The documentation offers the settings that the API changes and no others, and the address that it names exists."""
        paths = (await (await api_v2_client.get('/api/docs/swagger.json', cookies=api_cookies)).json())['paths']
        text = paths['/api/v2/config/main']['patch']['description']
        offered = re.search(r'"prop" is one of these settings: (.*?)\. [A-Z]', text)
        assert offered and set(offered.group(1).split(', ')) == set(EXAMPLES)
        named = re.findall(r'([A-Z]+) (/api/v2/[^ ]*[^ .])', text)
        assert named and all(method.lower() in paths.get(path, ()) for method, path in named)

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

    async def test_update_main_config_refuses_a_setting_that_the_configuration_does_not_have(self, config_client):
        for prop, (accepted, _) in EXAMPLES.items():
            del BaseWorld.get_config()[prop]
            resp = await config_client.patch('/config/main', headers=KEYS['red'], json=dict(prop=prop, value=list(accepted)[0]))
            assert resp.status == HTTPStatus.FORBIDDEN, prop
            assert prop not in BaseWorld.get_config()

    @pytest.mark.parametrize('prop', EXAMPLES)
    async def test_update_main_config_saves_a_value_the_server_can_use(self, config_client, prop):
        """The value has the type of the shipped one, and the configuration file can hold it."""
        for value, stored in EXAMPLES[prop][0].items():
            resp = await config_client.patch('/config/main', headers=KEYS['blue'], json=dict(prop=prop, value=value))
            assert resp.status == HTTPStatus.OK, value
            assert (await resp.json())[prop] == stored
            assert BaseWorld.get_config(prop) == stored
            assert isinstance(stored, (type(shipped_config()[prop]), float))
            assert yaml.safe_load(yaml.dump(BaseWorld.get_config())) == BaseWorld.get_config()

    @pytest.mark.parametrize('prop', EXAMPLES)
    async def test_update_main_config_refuses_a_value_the_server_cannot_use(self, config_client, prop):
        before = copy.deepcopy(BaseWorld.get_config())
        accepted, refused = EXAMPLES[prop]
        example = next(value for value in accepted if len(value.strip()) > 1 or value.isdigit()).strip()
        not_plain = [example[:1] + character + example[1:] + '1' for character in NOT_PLAIN]
        saved = []
        for value in [*refused, *not_plain]:
            resp = await config_client.patch('/config/main', headers=KEYS['red'], json=dict(prop=prop, value=value))
            if resp.status != HTTPStatus.BAD_REQUEST:
                saved.append(value)
        assert saved == []
        assert BaseWorld.get_config() == before

    @pytest.mark.parametrize('listening', config_api_manager.LISTENING_CONFIG_PROPS)
    async def test_update_main_config_refuses_a_port_of_another_part_of_the_server(self, config_client, listening):
        ports = {prop: str(BaseWorld.get_config(prop)).split(':')[-1] for prop in listening}
        for prop in set(listening) & set(EXAMPLES):
            for other, port in ports.items():
                value = port if prop.endswith('port') else '0.0.0.0:' + port
                resp = await config_client.patch('/config/main', headers=KEYS['red'], json=dict(prop=prop, value=value))
                assert resp.status == (HTTPStatus.OK if other == prop else HTTPStatus.BAD_REQUEST), (prop, other)

    async def test_every_setting_with_a_port_is_checked_against_the_others(self, config_client):
        with_port = {prop for prop, value in shipped_config().items() if prop.endswith('port') or str(value).split(':')[-1].isdigit()
                     and ':' in str(value)}
        listening = {prop for props in config_api_manager.LISTENING_CONFIG_PROPS for prop in props}
        assert listening == with_port - {'app.contact.http'}  # an address for agents, the server does not listen there

    async def test_update_main_config_refuses_the_paths_of_the_server(self, config_client, api_v2_client):
        paths = {route.resource.canonical for route in api_v2_client.app.router.routes()} - {BaseWorld.get_config('app.contact.html')}
        paths = {path for path in paths if '{' not in path}
        assert {'/', '/enter', '/beacon', '/api/rest', '/file/download'} <= paths
        paths |= {'/login', '/settings', '/docs/index.html'}  # pages of the web interface, which the server only passes on
        saved = []
        for path in paths:
            resp = await config_client.patch('/config/main', headers=KEYS['red'], json=dict(prop='app.contact.html', value=path))
            if resp.status != HTTPStatus.BAD_REQUEST:
                saved.append(path)
        assert saved == []

    async def test_the_next_start_can_read_every_accepted_address(self, config_client):
        for address in EXAMPLES['app.contact.http'][0]:
            BaseWorld.set_config('main', 'app.contact.http', address.strip())
            assert all(0 < port < 65536 for port in Tunnel({})._read_contacts().ports), address

    async def test_the_address_for_events_is_one_where_the_server_can_listen(self, config_client, unused_tcp_port):
        with socket.create_server(('127.0.0.1', 0)) as other_program:
            used_port = other_program.getsockname()[1]
            for port, status in ((unused_tcp_port, HTTPStatus.OK), (used_port, HTTPStatus.BAD_REQUEST)):
                resp = await config_client.patch('/config/main', headers=KEYS['red'],
                                                 json=dict(prop='app.contact.websocket', value=f'127.0.0.1:{port}'))
                assert resp.status == status
        assert BaseWorld.get_config('app.contact.websocket') == f'127.0.0.1:{unused_tcp_port}'

    @pytest.mark.parametrize('team', KEYS)
    async def test_a_user_of_each_team_changes_every_setting_and_a_restart_keeps_it(self, config_client, monkeypatch, tmp_path, team):
        expected = copy.deepcopy(BaseWorld.get_config())
        for prop, (accepted, _) in EXAMPLES.items():
            value, expected[prop] = list(accepted.items())[-1]
            resp = await config_client.patch('/config/main', headers=KEYS[team], json=dict(prop=prop, value=value))
            assert resp.status == HTTPStatus.OK, prop
        monkeypatch.chdir(tmp_path)
        Path('conf').mkdir()
        await BaseService.get_service('app_svc')._save_configurations(main_config_file='local')
        BaseWorld.apply_config('main', BaseWorld.strip_yml('conf/local.yml')[0], apply_hash=True)
        assert BaseWorld.get_config() == expected

    async def test_a_request_without_a_key_changes_nothing(self, config_client):
        before = copy.deepcopy(BaseWorld.get_config())
        for prop, (accepted, _) in EXAMPLES.items():
            for headers in ({}, {'KEY': 'wrong'}):
                resp = await config_client.patch('/config/main', headers=headers, json=dict(prop=prop, value=list(accepted)[0]))
                assert resp.status == HTTPStatus.UNAUTHORIZED, prop
        assert BaseWorld.get_config() == before

    @pytest.mark.parametrize('method', ['PUT', 'POST', 'DELETE'])
    async def test_the_legacy_api_changes_no_main_setting(self, api_v2_client, config_client, method):
        before = copy.deepcopy(BaseWorld.get_config())
        for index in ('configuration', 'config', 'main', 'settings'):
            resp = await api_v2_client.request(method, '/api/rest', headers=KEYS['red'],
                                               json=dict(index=index, prop='app.contact.http', value='http://10.0.2.2:8888'))
            assert resp.status == HTTPStatus.BAD_REQUEST, index
        assert BaseWorld.get_config() == before

    @pytest.mark.parametrize('team', KEYS)
    async def test_the_list_of_plugins_is_not_changed_here(self, config_client, team):
        """Plugins are switched through /api/v2/plugins, which checks who asks and whether the plugin is in use."""
        plugins = list(BaseWorld.get_config('plugins'))
        for prop in ('plugin', 'plugins'):
            for value in ('config-api-plugin', plugins[0], 'no-such-plugin', ''):
                resp = await config_client.patch('/config/main', headers=KEYS[team], json=dict(prop=prop, value=value))
                assert resp.status == HTTPStatus.FORBIDDEN, (prop, value)
        assert BaseWorld.get_config('plugins') == plugins

    @pytest.mark.parametrize('team', ['red', 'blue'])
    async def test_no_answer_holds_a_secret(self, api_v2_client, config_client, monkeypatch, shipped_secrets, team):
        """Puts a marker in every secret setting, then asks for the configuration and for every page and listing of
        the core server that takes no parameter."""
        markers = {name: f'marker-{number}-' for number, name in enumerate(shipped_secrets)
                   if name not in ('api_key_blue', 'api_key_red')}  # stored as hashes; the login needs them
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', {**BaseWorld.get_config(), **markers})
        paths = {route.resource.canonical for route in api_v2_client.app.router.routes()
                 if route.method == 'GET' and '{' not in route.resource.canonical} - {'/logout'}
        assert {'/api/v2/deploy_commands', '/file/download_exfil'} <= paths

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


@pytest.fixture
def agent_settings(abilities):
    """Two good values for each setting of new agents -> two sets of settings, as the agents page shows and sends them."""
    good = {ma.fields.Integer: lambda number: 10 + number, ma.fields.String: 'name-{}'.format,
            ma.fields.List: lambda number: abilities[BaseWorld.Access.APP][:1 + number]}
    fields = {name: type(field) for name, field in AgentConfigUpdateSchema().fields.items() if not field.dump_only}
    assert len(fields) >= 8
    return [{name: good[kind](number) for name, kind in fields.items()} for number in range(2)]


@pytest.fixture
def save_agent_settings(config_client, api_v2_client):
    """Takes what the server has and what a user sends -> the status of the answer and what the server has then. A list is sent
    in the form that the API takes, but not one that is given by its name."""
    async def _save(api, saved, sent, **as_it_is):
        BaseWorld.get_config(name='agents').update(saved)
        if api == 'v2':
            resp = await config_client.patch('/config/agents', headers=KEYS['red'], json=dict(sent, **as_it_is))
        else:
            sent = {name: ', '.join(value) if name in ABILITY_LISTS else value for name, value in sent.items() if name not in NOT_LEGACY}
            sent.update(as_it_is)
            sent['untrusted'] = sent.pop('untrusted_timer')
            resp = await api_v2_client.put('/api/rest', headers=KEYS['red'], json=dict(sent, index='agents'))
        return resp.status, {name: BaseWorld.get_config(name, 'agents') for name in saved}
    return _save


class TestAllAgentSettings:
    """The agents page sends every setting of new agents at once, also those that the user has not changed."""

    @pytest.mark.parametrize('api, name', [(api, name) for api, name in AGENT_SETTINGS if name in AGENT_TEXTS])
    async def test_a_text_that_was_saved_before_stays_until_it_is_changed(self, agent_settings, save_agent_settings, api, name):
        """It does not stop the other changes, and it does not come back."""
        for text in ('my agent', *PLAIN_NAME[1]):
            saved, new = dict(agent_settings[0], **{name: text}), agent_settings[1]
            for changed in saved.keys() - {name} - (NOT_LEGACY if api == 'legacy' else set()):
                sent = dict(saved, **{changed: new[changed]})
                assert await save_agent_settings(api, saved, sent) == (HTTPStatus.OK, sent), (text, changed)
            if text:  # the legacy API leaves the setting as it is when there is no text
                assert await save_agent_settings(api, new, saved) == (HTTPStatus.BAD_REQUEST, new), text

    @pytest.mark.parametrize('api, name', AGENT_SETTINGS)
    async def test_a_value_of_any_kind_saves_every_setting_or_none(self, agent_settings, save_agent_settings, api, name):
        """And what it saves is of the kind that the setting has."""
        saved, new = agent_settings
        is_usable, refused = USABLE[type(AgentConfigUpdateSchema().fields[name])], 0
        for value in VALUES:
            status, now = await save_agent_settings(api, saved, new, **{name: value})
            if status == HTTPStatus.OK:
                assert is_usable(now[name]), value
                assert now == dict(new, **{name: now[name]}, **({other: saved[other] for other in NOT_LEGACY} if api == 'legacy' else {})), value
            else:
                assert (status in (HTTPStatus.BAD_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY), now) == (True, saved), (value, status)
                refused += 1
        assert refused >= 8

    @pytest.mark.parametrize('api', ['v2', 'legacy'])
    async def test_an_error_on_the_way_saves_nothing(self, agent_settings, save_agent_settings, monkeypatch, api):
        monkeypatch.setattr(BaseService.get_service('data_svc'), 'locate', mock.AsyncMock(side_effect=OSError))
        saved, new = agent_settings
        assert await save_agent_settings(api, saved, new) == (HTTPStatus.INTERNAL_SERVER_ERROR, saved)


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

    @pytest.mark.parametrize('stored', [None, '', 'often', 5, True], ids=repr)
    async def test_a_list_is_made_when_there_is_none(self, abilities, save_ability_list, api, team, name, stored):
        BaseWorld.get_config(name='agents')[name] = stored
        shared = abilities[BaseWorld.Access.APP]
        assert (await save_ability_list(api, team, name, shared)).status == HTTPStatus.OK
        assert BaseWorld.get_config(name, 'agents') == shared


@pytest.mark.parametrize('name', AGENT_TEXTS)
@pytest.mark.parametrize('api', ['v2', 'legacy'])
class TestAgentTexts:
    """The texts among the settings of new agents become a part of commands, so they have plain characters only."""

    async def test_a_plain_name_is_saved(self, save_agent_setting, api, name):
        for value in (*PLAIN_NAME[0], 'x86_64', 'arm64'):
            resp = await save_agent_setting(api, 'red', name, value)
            if api == 'legacy' and resp.status == HTTPStatus.BAD_REQUEST:
                return  # the legacy API does not have this setting
            assert (resp.status, BaseWorld.get_config(name, 'agents')) == (HTTPStatus.OK, value)

    async def test_any_other_text_is_refused(self, save_agent_setting, api, name):
        assert len(AGENT_TEXTS) >= 2
        before = copy.deepcopy(BaseWorld.get_config(name='agents'))
        for value in (*filter(None, PLAIN_NAME[1]), '..', *('a%sb' % character for character in NOT_PLAIN)):
            resp = await save_agent_setting(api, 'red', name, value)
            assert (resp.status, BaseWorld.get_config(name='agents')) == (HTTPStatus.BAD_REQUEST, before), value


@pytest.mark.parametrize('name', AGENT_TIMES)
@pytest.mark.parametrize('api', ['v2', 'legacy'])
class TestAgentTimes:

    @pytest.mark.parametrize('value', ['', ' ', 'often', '-1', -1, ['5'], {'5': 5}], ids=repr)
    async def test_a_time_that_the_server_cannot_use_is_refused(self, save_agent_time, api, name, value):
        before = copy.deepcopy(BaseWorld.get_config(name='agents'))
        assert 400 <= (await save_agent_time(api, name, value)).status < 500
        assert BaseWorld.get_config(name='agents') == before

    @pytest.mark.parametrize('value', [0, 7, '7'], ids=repr)
    async def test_a_time_is_stored_as_the_number_that_the_server_uses(self, save_agent_time, api, name, value):
        assert (await save_agent_time(api, name, value)).status == HTTPStatus.OK
        assert BaseWorld.get_config(name, 'agents') == BaseWorld.get_seconds(name, 'agents') == int(value)
