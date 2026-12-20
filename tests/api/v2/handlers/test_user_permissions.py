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

# Tests for the permissions a user is created with (AuthService.create_user) and the access read from them
# (AuthService.get_permissions): each access value is held once, the group's first. Users of the groups 'app', 'APP'
# and 'App' have the access APP, and their v2 requests for one ability are scoped by it: an ability of another access
# answers 403 to a read and 404 to an update or a delete, and their own update and delete act on the named ability.
import glob
import os
import uuid
from http import HTTPStatus

import pytest
from argon2 import PasswordHasher

from app.objects.c_ability import Ability
from app.objects.secondclass.c_executor import Executor
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

A = BaseWorld.Access
RED_KEY = {'KEY': 'ADMIN123'}
APP_GROUPS = ['app', 'APP', 'App']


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
async def abilities(api_v2_client):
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


@pytest.mark.parametrize('group, permissions', [('app', ('app',)), ('APP', ('app',)), ('App', ('app',)),
                                                ('red', ('red', 'app')), ('blue', ('blue', 'app'))])
async def test_create_user_holds_each_access_value_once(api_v2_client, group, permissions):
    auth_svc = BaseService.get_service('auth_svc')
    await auth_svc.create_user('perm-user', None, group)
    assert auth_svc.user_map.pop('perm-user').permissions == permissions


@pytest.mark.parametrize('group', APP_GROUPS)
async def test_v2_requests_for_another_access_change_nothing(api_v2_client, abilities, group):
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
async def test_v2_requests_by_the_owner_act_on_the_named_ability(api_v2_client, abilities, group):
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
async def test_get_permissions_reads_each_access_value_once(api_v2_client, abilities, permissions):
    cookies = await _login(api_v2_client, 'perm-stored', permissions=permissions)
    before = await _names(abilities.values())
    resp = await _request(api_v2_client, 'DELETE', '/api/v2/abilities/%s' % abilities[A.RED], cookies=cookies)
    assert resp.status == HTTPStatus.NOT_FOUND
    assert await _names(abilities.values()) == before
