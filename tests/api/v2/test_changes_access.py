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

"""Who hears what from /api/v2/changes, for how long, and what a caller costs that waits there.

The kinds of access come from the app, and everything of a team holds the name of the team.
"""

import asyncio
import json
import time
from http import HTTPStatus
from unittest import mock

import pytest

from app.api.v2.managers import changes_api_manager
from app.api.v2.schemas.changes_schemas import KINDS
from app.objects.c_adversary import Adversary
from app.objects.c_source import Source
from app.service.auth_svc import COOKIE_SESSION, HEADER_API_KEY
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.api.v2.changes_page import KEYS, Page, until

CHANGES = '/api/v2/changes'
OWNERS = ['marker-%s' % access.name.lower() for access in BaseWorld.Access]


async def store_for_everybody(server):
    """An operation, an agent, a link, a profile and a fact source for each kind of access, in each place the name of the owner."""
    for access, owner in zip(BaseWorld.Access, OWNERS):
        parts = dict(adversary=Adversary(adversary_id=owner, name=owner), source=Source(id=owner, name=owner), planner=server.data_svc.ram['planners'][0])
        link = server.make_link(owner, owner)
        await server.add_operation(owner, parts, link.ability, link.executor, access=access)


async def log_in(server, team='red'):
    """-> The headers of a page of this server after the login."""
    server.client.session.cookie_jar.clear()
    answer = await server.client.post('/enter', data=dict(username=team, password=KEYS[team]), allow_redirects=False)
    cookie = answer.cookies[COOKIE_SESSION].value
    server.client.session.cookie_jar.clear()
    return {'Cookie': '%s=%s' % (COOKIE_SESSION, cookie), 'Origin': str(server.client.make_url('/')).rstrip('/')}


async def ask(server, headers, **fields):
    """-> The status and the answer, for a caller with these headers."""
    async with server.client.post(CHANGES, headers=headers, json=fields) as response:
        return response.status, await (response.json() if response.content_type == 'application/json' else response.text())


async def wait_for_changes(server, headers, **fields):
    """-> A request that waits: nothing has changed since its marker, and it is not the first one, which gets the ids at once."""
    status, answer = await ask(server, headers, **fields)
    status, answer = await ask(server, headers, since=answer['cursor'], **fields)
    assert status == HTTPStatus.OK
    waiting = asyncio.create_task(ask(server, headers, since=answer['cursor'], **fields))
    await asyncio.sleep(0.1)
    assert not waiting.done()
    return waiting


def count_waiting():
    """How many requests hold a place."""
    api = next(route.handler.__self__ for resource in BaseService.get_service('app_svc').application.router.resources()
               if 'app' in resource.get_info() for route in resource.get_info()['app'].router.routes()
               if route.resource.canonical.endswith('/changes'))
    return api._api_manager._waiting


class TestWhoHearsWhat:

    @pytest.mark.parametrize('team', [*KEYS, None])
    async def test_nobody_hears_of_more_than_the_lists_show(self, server, team):
        """In every answer, with each operation open, in turn after a change of everything of each owner."""
        await store_for_everybody(server)
        lists = [await server.request('GET', '/api/v2/' + kind, team) for kind in KINDS]
        visible = {owner for owner in OWNERS if owner in json.dumps(lists)}
        assert len(visible) == (2 if team else 0) and len(OWNERS) >= 4
        heard = set()
        for opened in (None, 'unknown', *OWNERS):
            status, first = await server.request('POST', CHANGES, team, json=dict(operation=opened))
            assert status == (HTTPStatus.OK if team else HTTPStatus.UNAUTHORIZED)
            since = first['cursor'] if team else None
            for changed in OWNERS:
                operation = server.get('operations', changed)
                for obj in (operation, *operation.agents, *operation.chain, operation.adversary, operation.source):
                    obj.mark_changed()
                status, answer = await server.request('POST', CHANGES, team, json=dict(operation=opened, since=since))
                found = {owner for owner in OWNERS if owner in json.dumps(answer)}
                assert found <= visible, (opened, changed)
                assert team is None or found >= visible & {changed}
                heard |= found
        assert heard == visible

    async def test_an_operation_that_somebody_may_not_see_is_as_one_that_does_not_exist(self, server):
        answers = [(await ask(server, {HEADER_API_KEY: KEYS['red']}, operation=name)) for name in ('blue', 'unknown')]
        since = answers[0][1]['cursor']
        answers = [(await ask(server, {HEADER_API_KEY: KEYS['red']}, operation=name, since=since)) for name in ('blue', 'unknown')]
        for _, answer in answers:
            del answer['cursor']
        assert answers[0] == answers[1] and answers[0][1]['ids']['operations'] == ['red']

    async def test_a_change_of_the_other_team_wakes_nobody(self, server):
        page = Page(server, 'red', operation='red')
        await page.load()
        started, waiting = time.monotonic(), asyncio.create_task(page.ask())
        await asyncio.sleep(0.1)
        server.get('operations', 'blue').state = 'paused'
        server.get('operations', 'blue').chain[0].status = 0
        server.data_svc.ram['agents'].remove(server.get('agents', 'blue'))
        answer = await waiting
        assert time.monotonic() - started >= 0.9
        assert 'blue' not in json.dumps(answer) and 'ids' not in answer

    async def test_an_object_that_changes_hands(self, start_server):
        """It leaves the pages of one team and comes to those of the other, without a request in between."""
        server = await start_server(live_updates_wait_seconds=60)
        await server.store_objects()
        pages = [Page(server, team, operation='red') for team in KEYS]
        for page in pages:
            await page.load()
        for access in (BaseWorld.Access.BLUE, BaseWorld.Access.APP, BaseWorld.Access.RED):
            for obj in (server.get('operations', 'red'), server.get('agents', 'red')):
                obj.access = access
            for page in pages:
                await page.follow()
                shown = await page.read()
                assert page.shown['operations'] == shown['operations'] and page.shown['agents'] == shown['agents']

    @pytest.mark.parametrize('headers', [
        {}, {'Cookie': '%s=x' % COOKIE_SESSION}, {HEADER_API_KEY: 'wrong'}, {HEADER_API_KEY: ''}], ids=str)
    async def test_nobody_without_a_login(self, server, headers):
        headers['Origin'] = str(server.client.make_url('/')).rstrip('/')
        status, answer = await ask(server, headers)
        assert status == HTTPStatus.UNAUTHORIZED and 'cursor' not in answer

    @pytest.mark.parametrize('origin', ['http://other.example', 'https://127.0.0.1', 'http://127.0.0.1:1', 'http://127.0.0.1.other.example', 'null', '', 'x'])
    async def test_only_pages_of_this_server(self, server, origin):
        """A request with a login names a page of this server."""
        headers = await log_in(server)
        status, answer = await ask(server, headers)
        assert status == HTTPStatus.OK and answer['cursor']
        status, answer = await ask(server, dict(headers, Origin=origin))
        assert status == HTTPStatus.FORBIDDEN and 'cursor' not in answer
        del headers['Origin']
        assert (await ask(server, headers))[0] == HTTPStatus.FORBIDDEN

    @pytest.mark.parametrize('content_type', ['text/plain', 'application/x-www-form-urlencoded', 'multipart/form-data', ''])
    async def test_the_body_has_to_be_json(self, server, content_type):
        headers = dict(await log_in(server), **{'Content-Type': content_type})
        async with server.client.post(CHANGES, headers=headers, data='{}') as response:
            assert response.status >= 400 and 'cursor' not in await response.text()


async def log_out(server, headers):
    answer = await server.client.post('/logout', headers=headers, allow_redirects=False)
    assert answer.status == HTTPStatus.FOUND


async def remove_user(server, headers):
    del server.auth_svc.user_map['red']


async def change_key(server, headers):
    BaseWorld.apply_config('main', dict(BaseWorld.get_config(), api_key_red='another'), apply_hash=True)


async def let_the_login_expire(server, headers):
    """It is good for a few seconds here."""


class TestEndOfTheLogin:

    @pytest.mark.parametrize('end', [log_out, remove_user, let_the_login_expire, change_key])
    async def test_a_request_that_waits_ends_with_the_login(self, start_server, end):
        seconds = 4 if end is let_the_login_expire else 86400
        server = await start_server(live_updates_wait_seconds=60, session_expiration_days=seconds / 86400)
        await server.store_objects()
        headers = {HEADER_API_KEY: KEYS['red']} if end is change_key else await log_in(server)
        waiting = await wait_for_changes(server, headers, operation='red')
        await end(server, headers)
        server.get('operations', 'red').name = 'changed'
        status, answer = await asyncio.wait_for(waiting, 20)
        if end is let_the_login_expire:
            assert status == HTTPStatus.OK
            status, answer = await asyncio.wait_for(ask(server, headers, since=answer['cursor'], operation='red'), 20)
        assert status == HTTPStatus.UNAUTHORIZED and 'changed' not in json.dumps(answer)
        await until(lambda: count_waiting() == 0)

    async def test_a_request_that_waits_has_the_rights_of_now(self, start_server):
        """The user goes to the other team, which nobody tells the request. From then on it hears only of what that team has."""
        server = await start_server(live_updates_wait_seconds=60)
        await server.store_objects()
        waiting = await wait_for_changes(server, await log_in(server), operation='red')
        users = server.auth_svc.user_map
        users['red'] = users['red']._replace(permissions=users['blue'].permissions)
        for team in KEYS:
            server.get('operations', team).name = 'changed ' + team
        status, answer = await asyncio.wait_for(waiting, 20)
        assert status == HTTPStatus.OK and 'changed blue' in json.dumps(answer) and 'red' not in json.dumps(answer)
        assert answer['access'] == [server.auth_svc.Access[name.upper()].name for name in users['blue'].permissions]

    async def test_another_login_of_the_same_user_goes_on(self, start_server):
        server = await start_server(live_updates_wait_seconds=60)
        await server.store_objects()
        first, second = await log_in(server), await log_in(server)
        assert first != second
        waiting = [await wait_for_changes(server, headers) for headers in (first, second, {HEADER_API_KEY: KEYS['red']})]
        await log_out(server, first)
        assert (await asyncio.wait_for(waiting[0], 20))[0] == HTTPStatus.UNAUTHORIZED
        await asyncio.sleep(0.1)
        assert not waiting[1].done() and not waiting[2].done()
        server.get('operations', 'red').name = 'changed'
        for request in waiting[1:]:
            status, answer = await asyncio.wait_for(request, 20)
            assert status == HTTPStatus.OK and 'changed' in json.dumps(answer)

    async def test_only_logouts_of_a_login_are_remembered_and_not_for_ever(self, server, monkeypatch):
        """So nobody can fill the memory of the server with them."""
        for cookie in ('', 'x', 'y' * 1000):
            await server.client.post('/logout', headers={'Cookie': '%s=%s' % (COOKIE_SESSION, cookie)}, allow_redirects=False)
        assert not server.auth_svc._logouts
        await log_out(server, await log_in(server))
        assert len(server.auth_svc._logouts) == 1
        monkeypatch.setattr('app.service.auth_svc.time.monotonic', lambda later=time.monotonic() + 3600: later)
        await log_out(server, await log_in(server, 'blue'))
        assert len(server.auth_svc._logouts) == 1


class TestPlaces:

    async def test_a_place_is_free_again_after_an_error(self, start_server, monkeypatch):
        server = await start_server(live_updates_wait_seconds=60)
        await server.store_objects()
        waiting = await wait_for_changes(server, {HEADER_API_KEY: KEYS['red']})
        assert count_waiting() == 1
        monkeypatch.setattr(changes_api_manager.ChangesApiManager, 'look', mock.Mock(side_effect=ValueError))
        assert (await asyncio.wait_for(waiting, 20))[0] == HTTPStatus.INTERNAL_SERVER_ERROR
        await until(lambda: count_waiting() == 0)

    async def test_only_as_many_wait_as_there_are_places(self, start_server):
        """Everybody else gets the changes too, but at once and with the advice to come back later. A place is free again
        as soon as its caller is gone."""
        server = await start_server(live_updates_wait_seconds=60, live_updates_max_waiting=2)
        await server.store_objects()
        headers = {HEADER_API_KEY: KEYS['red']}
        waiting = [await wait_for_changes(server, headers) for _ in range(2)]
        assert count_waiting() == 2
        since = (await ask(server, headers))[1]['cursor']
        status, answer = await ask(server, headers, since=since)
        assert status == HTTPStatus.OK and answer['pause'] == changes_api_manager.PAUSE_SECONDS and not answer['operations']
        waiting[0].cancel()
        await until(lambda: count_waiting() == 1)
        waiting.append(await wait_for_changes(server, headers))
        server.get('operations', 'red').name = 'changed'
        status, answer = await ask(server, headers, since=since)
        assert [operation['name'] for operation in answer['operations']] == ['changed']
        for request in waiting[1:]:
            assert 'changed' in json.dumps((await asyncio.wait_for(request, 20))[1])
        await until(lambda: count_waiting() == 0)

    @pytest.mark.parametrize('name, otherwise', [
        ('live_updates_max_waiting', changes_api_manager.DEFAULT_MAX_WAITING), ('live_updates_wait_seconds', changes_api_manager.DEFAULT_WAIT_SECONDS)])
    async def test_a_settings_file_without_a_usable_value(self, start_server, name, otherwise):
        """As the one of an older version. The values that count then are those that Caldera ships."""
        await start_server()
        for value in (None, '', 'many', '5', -1, 1.5, True, [], {}):
            BaseWorld.get_config(name='main')[name] = value
            assert changes_api_manager.ChangesApiManager(None, None)._get_setting(name, 0, otherwise) == otherwise
        del BaseWorld.get_config(name='main')[name]
        assert changes_api_manager.ChangesApiManager(None, None)._get_setting(name, 0, otherwise) == otherwise

    async def test_the_shipped_settings_are_the_defaults(self, start_server):
        server = await start_server()
        shipped = BaseWorld.strip_yml(server.root / 'conf' / 'default.yml')[0]
        assert shipped['live_updates_max_waiting'] == changes_api_manager.DEFAULT_MAX_WAITING
        assert shipped['live_updates_wait_seconds'] == changes_api_manager.DEFAULT_WAIT_SECONDS

    @pytest.mark.parametrize('is_gone', [True, False], ids=['is gone', 'reads nothing'])
    async def test_a_caller_that_does_not_read_holds_up_nobody(self, start_server, is_gone):
        """In every other place is a caller that is gone, or never reads its answer. A page still gets each change soon, and no
        place stays taken."""
        callers = changes_api_manager.DEFAULT_MAX_WAITING - 1
        server = await start_server(live_updates_wait_seconds=60)
        await server.store_objects()
        operation = server.get('operations', 'red')
        for number in range(100):
            operation.add_link(server.make_link('link-%d' % number, 'red'))
            operation.chain[-1].output = 'x' * 5000
        page = Page(server, 'red', operation='red')
        await page.load()
        body = json.dumps(dict(since=page.cursor, operation='red'))
        request = '\r\n'.join(['POST %s HTTP/1.1' % CHANGES, 'Host: x', 'KEY: ' + KEYS['red'], 'Content-Type: application/json',
                               'Content-Length: %d' % len(body), '', body]).encode()
        writers = []
        for _ in range(callers):
            _, writer = await asyncio.open_connection(server.client.host, server.client.port, limit=1)
            writer.write(request)
            writers.append(writer)
        await until(lambda: count_waiting() == callers)
        if is_gone:
            for writer in writers:
                writer.transport.abort()
        for number in range(5):
            started = time.monotonic()
            for link in operation.chain:
                link.status = number
            await page.follow()
            assert time.monotonic() - started < 10
            assert {link['status'] for link in page.shown['links'].values()} == {number}
        await until(lambda: count_waiting() == 0)
        for writer in writers:
            writer.transport.abort()
