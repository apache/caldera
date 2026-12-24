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

import glob
import os
import shutil
import uuid
import pytest

from argon2 import PasswordHasher
from http import HTTPStatus
from unittest.mock import patch

from app.api.v2.managers.ability_api_manager import AbilityApiManager
from app.objects.c_ability import Ability
from app.objects.secondclass.c_executor import Executor, ExecutorSchema
from app.objects.secondclass.c_requirement import Requirement, RequirementSchema
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

A = BaseWorld.Access
RED_KEY = {'KEY': 'ADMIN123'}
APP_GROUPS = ['app', 'APP', 'App']


@pytest.fixture
def new_ability_payload():
    test_executor_linux = Executor(name='sh', platform='linux', command='whoami')
    yield {
        'name': 'new test ability',
        'ability_id': '456',
        'tactic': 'collection',
        'technique_name': 'collection',
        'technique_id': '1',
        'executors': [ExecutorSchema().dump(test_executor_linux)],
        'access': {},
        'additional_info': {},
        'buckets': ['collection'],
        'description': '',
        'privilege': '',
        'repeatable': False,
        'requirements': [],
        'singleton': False,
        'plugin': '',
        'delete_payload': True,
    }

    # Ability cleanup
    if os.path.exists('data/abilities/collection/456.yml'):
        try:
            os.remove('data/abilities/collection/456.yml')
        except OSError:
            pass


@pytest.fixture
def updated_ability_payload(test_ability):
    ability_data = test_ability.schema.dump(test_ability)
    ability_data.update(dict(name='an updated test ability', tactic='defense-evasion', plugin=''))
    return ability_data


@pytest.fixture
def replaced_ability_payload(test_ability):
    ability_data = test_ability.schema.dump(test_ability)
    test_executor_linux = Executor(name='sh', platform='linux', command='whoami')
    test_requirement = Requirement(module='plugins.stockpile.app.requirements.paw_provenance',
                                   relationship_match=[{'source': 'host.user.name'}])
    ability_data.update(dict(name='replaced test ability', tactic='collection', technique_name='discovery',
                             technique_id='2', executors=[ExecutorSchema().dump(test_executor_linux)], plugin='',
                             requirements=[RequirementSchema().dump(test_requirement)]))
    return ability_data


@pytest.fixture
def test_ability(event_loop, api_v2_client, executor):
    executor_linux = executor(name='sh', platform='linux')
    ability = Ability(ability_id='123', name='Test Ability', executors=[executor_linux],
                      technique_name='collection', technique_id='1', description='', privilege='', tactic='discovery',
                      plugin='testplugin')
    event_loop.run_until_complete(BaseService.get_service('data_svc').store(ability))
    yield ability

    # cleanup
    for path in glob.glob('data/abilities/*/123.yml'):
        os.remove(path)


async def _login(client, username, permissions=None, group=None):
    """Adds a user (from a group, or with the permissions given) and logs it in -> its session cookies."""
    auth_svc = BaseService.get_service('auth_svc')
    password = 'pw-' + username
    if permissions is None:
        await auth_svc.create_user(username, PasswordHasher().hash(password), group)
    else:
        auth_svc.user_map[username] = auth_svc.User(username, PasswordHasher().hash(password), permissions)
    resp = await client.post('/enter', allow_redirects=False, data=dict(username=username, password=password))
    assert resp.status == HTTPStatus.FOUND and resp.cookies
    client.session.cookie_jar.clear()
    return {name: morsel.value for name, morsel in resp.cookies.items()}


@pytest.fixture
async def abilities_by_access(api_v2_client):
    """Stores abilities in memory, two of them APP -> {'app-other' | APP | RED | BLUE: ability_id}."""
    data_svc = BaseService.get_service('data_svc')
    stored = {}
    for key, access in (('app-other', A.APP), (A.APP, A.APP), (A.RED, A.RED), (A.BLUE, A.BLUE)):
        ability_id = 'perm-%s-%s' % (access.name.lower(), uuid.uuid4().hex[:8])
        ability = Ability(ability_id=ability_id, name='n-' + ability_id, tactic='collection', plugin='testplugin',
                          executors=[Executor(name='sh', platform='linux', command='whoami')])
        ability.access = access
        await data_svc.store(ability)
        stored[key] = ability_id
    yield stored
    for ability_id in stored.values():
        await data_svc.remove('abilities', dict(ability_id=ability_id))
        for path in glob.glob(os.path.join('data', 'abilities', '**', '%s.yml' % ability_id), recursive=True):
            os.remove(path)


async def _request(client, method, path, **kwargs):
    client.session.cookie_jar.clear()
    resp = await client.request(method, path, allow_redirects=False, **kwargs)
    client.session.cookie_jar.clear()
    return resp


async def _names(ability_ids):
    """-> {ability_id: (name, access)} for the abilities still stored."""
    data_svc = BaseService.get_service('data_svc')
    found = {}
    for ability_id in ability_ids:
        for ability in await data_svc.locate('abilities', match=dict(ability_id=ability_id)):
            found[ability_id] = (ability.name, ability.access)
    return found


class TestAbilitiesApi:
    async def test_get_abilities(self, api_v2_client, api_cookies, test_ability):
        resp = await api_v2_client.get('/api/v2/abilities', cookies=api_cookies)
        abilities_list = await resp.json()
        assert len(abilities_list) == 1
        ability_dict = abilities_list[0]
        assert ability_dict == test_ability.schema.dump(test_ability)

    async def test_unauthorized_get_abilities(self, api_v2_client, test_ability):
        resp = await api_v2_client.get('/api/v2/abilities')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_ability_by_id(self, api_v2_client, api_cookies, test_ability):
        resp = await api_v2_client.get('/api/v2/abilities/123', cookies=api_cookies)
        ability_dict = await resp.json()
        assert ability_dict == test_ability.schema.dump(test_ability)

    async def test_unauthorized_get_ability_by_id(self, api_v2_client, test_ability):
        resp = await api_v2_client.get('/api/v2/abilities/123')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_nonexistent_ability_by_id(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/abilities/999', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_create_ability(self, api_v2_client, api_cookies, mocker, async_return, new_ability_payload):
        resp = await api_v2_client.post('/api/v2/abilities', cookies=api_cookies, json=new_ability_payload)
        assert resp.status == HTTPStatus.OK
        ability_data = await resp.json()
        assert ability_data == new_ability_payload
        ability_exists = await BaseService.get_service('data_svc').locate('abilities', {'ability_id': '456'})
        assert ability_exists

    async def test_unauthorized_create_ability(self, api_v2_client, new_ability_payload):
        resp = await api_v2_client.post('/api/v2/abilities', json=new_ability_payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_create_duplicate_ability(self, api_v2_client, api_cookies, mocker, async_return, test_ability):
        payload = test_ability.schema.dump(test_ability)
        resp = await api_v2_client.post('/api/v2/abilities', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.BAD_REQUEST

    async def test_create_invalid_ability(self, api_v2_client, api_cookies, mocker, async_return, test_ability):
        payload = dict(name='new test ability', ability_id='123', technique_name='collection',
                       technique_id='1', executors=[])
        resp = await api_v2_client.post('/api/v2/abilities', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.BAD_REQUEST

    @pytest.mark.parametrize('method, path', [('post', '/api/v2/abilities'), ('put', '/api/v2/abilities/4.6')])
    async def test_new_ability_needs_a_plain_id(self, api_v2_client, api_cookies, new_ability_payload, method, path):
        resp = await api_v2_client.request(method, path, cookies=api_cookies, json=dict(new_ability_payload, ability_id='4.6'))
        assert resp.status == HTTPStatus.BAD_REQUEST
        assert 'Invalid ability ID 4.6' in (await resp.json())['error']
        assert not await BaseService.get_service('data_svc').locate('abilities', {'ability_id': '4.6'})

    @pytest.mark.parametrize('field, value', [('ability_id', '456\n'), ('tactic', 'collection\n')],
                             ids=['id', 'tactic'])
    async def test_create_ability_refuses_a_value_that_ends_in_a_newline(self, api_v2_client, api_cookies,
                                                                         new_ability_payload, field, value):
        """An ability's id and tactic name its file and folder: a create whose id or tactic ends in a newline
        answers 400 and writes no file."""
        new_ability_payload[field] = value
        paths = ['data/abilities/collection/456\n.yml', 'data/abilities/collection\n/456.yml']
        try:
            resp = await api_v2_client.post('/api/v2/abilities', cookies=api_cookies, json=new_ability_payload)
            assert resp.status == HTTPStatus.BAD_REQUEST
            assert not any(os.path.exists(path) for path in paths)
        finally:
            for path in paths:
                if os.path.exists(path):
                    os.remove(path)
            if os.path.isdir('data/abilities/collection\n'):
                os.rmdir('data/abilities/collection\n')
            for ability_id in ('456', '456\n'):
                await BaseService.get_service('data_svc').remove('abilities', {'ability_id': ability_id})

    async def test_update_ability(self, api_v2_client, api_cookies, test_ability, updated_ability_payload):
        resp = await api_v2_client.patch('/api/v2/abilities/123', cookies=api_cookies, json=updated_ability_payload)
        assert resp.status == HTTPStatus.OK
        ability = (await BaseService.get_service('data_svc').locate('abilities', {'ability_id': '123'}))[0]
        assert ability.schema.dump(ability) == updated_ability_payload

    async def test_update_ability_keeps_custom_fields(self, api_v2_client, api_cookies, test_ability):
        """A field an ability does not know goes into its additional_info, as when it is created."""
        for update, expected in (({'first': 'a'}, {'first': 'a'}),
                                 ({'second': 'b', 'description': 'changed'}, {'first': 'a', 'second': 'b'}),
                                 ({'first': 'c'}, {'first': 'c', 'second': 'b'}),
                                 ({'additional_info': {'third': 'd'}}, {'third': 'd'})):
            resp = await api_v2_client.patch('/api/v2/abilities/123', cookies=api_cookies, json=update)
            assert resp.status == HTTPStatus.OK
            assert (await resp.json())['additional_info'] == expected

    @pytest.mark.parametrize('update', [
        {'platforms': {'linux': {'sh': {'command': 'id'}}}},
        {'technique': {'attack_id': 'T2', 'name': 'other'}},
    ])
    async def test_update_ability_leaves_out_fields_of_the_older_format(self, api_v2_client, api_cookies, test_ability, update):
        before = test_ability.schema.dump(test_ability)
        resp = await api_v2_client.patch('/api/v2/abilities/123', cookies=api_cookies, json=dict(update, description='changed'))
        assert resp.status == HTTPStatus.OK
        assert await resp.json() == dict(before, description='changed', plugin='')

    async def test_update_ability_file_folder(self, api_v2_client, api_cookies, test_ability):
        """The folder is named after the stored tactic, which is lower case, not after the tactic of the request."""
        with patch.object(AbilityApiManager, '_create_ability_filepath', autospec=True,
                          side_effect=AbilityApiManager._create_ability_filepath) as create_filepath:
            resp = await api_v2_client.patch('/api/v2/abilities/123', cookies=api_cookies,
                                             json=dict(tactic='Collection'))
        assert resp.status == HTTPStatus.OK
        assert [call.args[1:] for call in create_filepath.call_args_list] == [('collection', '123')]

    async def test_update_ability_in_a_folder_with_capitals(self, api_v2_client, api_cookies, test_ability):
        """On a disk that ignores case, the folder of the lower case tactic is the same folder."""
        folder = 'data/abilities/Mixed-Case'
        os.makedirs(folder)
        try:
            with open(os.path.join(folder, '123.yml'), 'w') as f:
                f.write('[]')
            resp = await api_v2_client.patch('/api/v2/abilities/123', cookies=api_cookies,
                                             json=dict(tactic='Mixed-Case', description='saved'))
            assert resp.status == HTTPStatus.OK
            path, = glob.glob('data/abilities/*/123.yml')
            with open(path) as f:
                assert 'description: saved' in f.read()
        finally:
            shutil.rmtree(folder)
            shutil.rmtree(folder.lower(), ignore_errors=True)

    @pytest.mark.parametrize('method', ['patch', 'put'])
    @pytest.mark.parametrize('update', [
        {'requirements': 'text'},
        {'requirements': ['text']},
        {'additional_info': 'text'},
        {'tags': 5},
        {'executors': [{'name': 'sh', 'platform': 'linux', 'timeout': 'text'}]},
    ])
    async def test_ability_stays_when_its_update_cannot_be_loaded(self, api_v2_client, api_cookies, test_ability, method, update):
        url = '/api/v2/abilities/123'
        assert (await api_v2_client.patch(url, cookies=api_cookies, json={'description': 'saved'})).status == HTTPStatus.OK
        path, = glob.glob('data/abilities/*/123.yml')
        with open(path) as f:
            saved = f.read()
        before = await (await api_v2_client.get(url, cookies=api_cookies)).json()
        for tactic in (before['tactic'], 'collection'):
            resp = await api_v2_client.request(method, url, cookies=api_cookies, json={**before, **update, 'tactic': tactic})
            assert HTTPStatus.BAD_REQUEST <= resp.status < HTTPStatus.INTERNAL_SERVER_ERROR
            assert await (await api_v2_client.get(url, cookies=api_cookies)).json() == before
            assert glob.glob('data/abilities/*/123.yml') == [path]
            with open(path) as f:
                assert f.read() == saved

    async def test_replace_ability_with_required_fields_only(self, api_v2_client, api_cookies, test_ability):
        body = dict(name='replaced', tactic='collection', executors=[dict(name='sh', platform='linux', command='id')])
        resp = await api_v2_client.put('/api/v2/abilities/123', cookies=api_cookies, json=body)
        assert resp.status == HTTPStatus.OK
        ability = await resp.json()
        assert (ability['name'], ability['tactic'], ability['technique_id']) == ('replaced', 'collection', '')
        assert [os.path.dirname(path) for path in glob.glob('data/abilities/*/123.yml')] == ['data/abilities/collection']

    async def test_unauthorized_update_ability(self, api_v2_client, test_ability, updated_ability_payload):
        resp = await api_v2_client.patch('/api/v2/abilities/123', json=updated_ability_payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_update_nonexistent_ability(self, api_v2_client, api_cookies, updated_ability_payload):
        resp = await api_v2_client.patch('/api/v2/abilities/999', cookies=api_cookies, json=updated_ability_payload)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_replace_ability(self, api_v2_client, api_cookies, test_ability, replaced_ability_payload):
        resp = await api_v2_client.put('/api/v2/abilities/123', cookies=api_cookies, json=replaced_ability_payload)
        assert resp.status == HTTPStatus.OK
        ability = await resp.json()
        assert ability == replaced_ability_payload

    async def test_unauthorized_replace_ability(self, api_v2_client, test_ability, replaced_ability_payload):
        resp = await api_v2_client.put('/api/v2/abilities/123', json=replaced_ability_payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_replace_nonexistent_ability(self, api_v2_client, api_cookies, new_ability_payload):
        resp = await api_v2_client.put('/api/v2/abilities/456', cookies=api_cookies, json=new_ability_payload)
        assert resp.status == HTTPStatus.OK
        ability = await resp.json()
        assert ability == new_ability_payload

    async def test_invalid_replace_ability(self, api_v2_client, api_cookies, test_ability):
        payload = dict(name='replaced test ability', tactic='collection', technique_name='discovery', technique_id='2',
                       executors=[])
        resp = await api_v2_client.put('/api/v2/abilities/123', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.BAD_REQUEST

    @pytest.mark.parametrize('group', APP_GROUPS)
    async def test_app_user_requests_for_another_access_change_nothing(self, api_v2_client, abilities_by_access,
                                                                       group):
        abilities = abilities_by_access
        cookies = await _login(api_v2_client, 'perm-%s' % group, group=group)
        before = await _names(abilities.values())
        for other in (A.RED, A.BLUE):
            path = '/api/v2/abilities/%s' % abilities[other]
            assert (await _request(api_v2_client, 'GET', path, cookies=cookies)).status == HTTPStatus.FORBIDDEN
            assert (await _request(api_v2_client, 'DELETE', path, cookies=cookies)).status == HTTPStatus.NOT_FOUND
            update = dict(name='changed', tactic='collection')
            resp = await _request(api_v2_client, 'PATCH', path, cookies=cookies, json=update)
            assert resp.status == HTTPStatus.NOT_FOUND
        assert await _names(abilities.values()) == before

    @pytest.mark.parametrize('group', APP_GROUPS)
    async def test_app_user_requests_act_on_the_named_ability(self, api_v2_client, abilities_by_access, group):
        abilities = abilities_by_access
        cookies = await _login(api_v2_client, 'perm-%s' % group, group=group)
        resp = await _request(api_v2_client, 'DELETE', '/api/v2/abilities/perm-unknown-id', cookies=cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

        path = '/api/v2/abilities/%s' % abilities[A.APP]
        update = dict(name='renamed-by-owner', tactic='collection')
        resp = await _request(api_v2_client, 'PATCH', path, cookies=cookies, json=update)
        assert resp.status == HTTPStatus.OK
        names = await _names(abilities.values())
        assert names[abilities[A.APP]][0] == 'renamed-by-owner'
        assert names[abilities['app-other']][0] == 'n-' + abilities['app-other']

        resp = await _request(api_v2_client, 'DELETE', path, cookies=cookies)
        assert resp.status == HTTPStatus.NO_CONTENT
        assert set(await _names(abilities.values())) == {abilities['app-other'], abilities[A.RED], abilities[A.BLUE]}

        resp = await _request(api_v2_client, 'DELETE', '/api/v2/abilities/%s' % abilities[A.RED], headers=RED_KEY)
        assert resp.status == HTTPStatus.NO_CONTENT
        assert set(await _names(abilities.values())) == {abilities['app-other'], abilities[A.BLUE]}

    @pytest.mark.parametrize('permissions', [('app', 'app'), ('APP', 'app'), ('App', 'app')])
    async def test_delete_by_a_user_with_repeated_app_permissions_is_scoped(self, api_v2_client, abilities_by_access,
                                                                            permissions):
        abilities = abilities_by_access
        cookies = await _login(api_v2_client, 'perm-stored', permissions=permissions)
        before = await _names(abilities.values())
        resp = await _request(api_v2_client, 'DELETE', '/api/v2/abilities/%s' % abilities[A.RED], cookies=cookies)
        assert resp.status == HTTPStatus.NOT_FOUND
        assert await _names(abilities.values()) == before
