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

"""A user's login counts for a change only when a page of this server sends it. The routes come from the running app, so a
new one is checked without a change here; a plugin with the route PLUGIN_ROUTE, which has the login check for plugins, is on too.
A program with an API key or without a page can send changes too."""

import logging
import re
from http import HTTPStatus
from unittest import mock

import aiohttp
import pytest
from aiohttp import web
from aiohttp_security import SessionIdentityPolicy

from app.service.auth_svc import COOKIE_SESSION, HEADER_API_KEY, LoginPolicy, check_authorization
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

LOGIN_FORM = dict(username='admin', password='admin')
READS = ('GET', 'HEAD', 'OPTIONS')
ANY_METHOD = ('POST', 'PUT', 'DELETE')  # those that a route for every method knows
OTHER_PAGE = 'http://other.example'
# Everybody may use these, so there is nothing that a login could add. The last one is the setting for an agent's address.
# /file/upload is for the files of agents; the payloads that it takes too have a test of their own.
OPEN = {('POST', '/enter'), ('POST', '/logout'), ('POST', '/beacon'), ('POST', '/file/upload'),
        *((method, path) for method in ANY_METHOD for path in ('/file/download', 'app.contact.html'))}
# The kinds of body that a page can send. Each call makes a new one.
BODIES = dict(json=lambda: dict(json=dict(index='agents')), text=lambda: dict(data='{"index": "agents"}'), form=lambda: dict(data=dict(index='agents')),
              files=lambda: dict(data=aiohttp.FormData(dict(index='agents'), default_to_multipart=True)))
PLUGIN_ROUTE = '/plugin/demo/things'
CHANGES = [('POST', '/api/rest', dict(index='agents')), ('POST', PLUGIN_ROUTE, dict(name='thing')),
           ('PATCH', '/api/v2/config/main', dict(prop='ability_refresh', value='60'))]


class Things:
    def __init__(self, services):
        self.auth_svc = services.get('auth_svc')

    @check_authorization
    async def change(self, request):
        return web.json_response(dict(done=True))


@pytest.fixture(autouse=True)
async def plugin(api_v2_client):
    app = web.Application()
    app.router.add_post(PLUGIN_ROUTE, Things(BaseService.get_services()).change)
    await BaseService.get_service('app_svc').plugin_routes.swap('demo', app)


def _all_requests(app, name='unknown'):
    for route in app.router.routes():
        path = re.sub(r'\{[^}]*\}', name, route.resource.canonical)
        for method in ANY_METHOD if route.method == '*' else (route.method,):
            yield method, path


def _changing_requests(app, name='unknown'):
    return ((method, path) for method, path in _all_requests(app, name) if method not in READS)


@pytest.fixture
def ask(api_v2_client):
    """Sends one request, by its path as somebody's browser or program does it. The client itself keeps no cookie."""
    async def _ask(method, path, login=None, **kwargs):
        api_v2_client.session.cookie_jar.clear()
        async with api_v2_client.request(method, path, allow_redirects=False, cookies=login, **kwargs) as resp:
            await resp.read()
        api_v2_client.session.cookie_jar.clear()
        return resp
    return _ask


@pytest.fixture
def log_in(ask):
    async def _log_in(**headers):
        resp = await ask('POST', '/enter', data=LOGIN_FORM, headers=headers)
        return {COOKIE_SESSION: resp.cookies[COOKIE_SESSION].value}
    return _log_in


@pytest.fixture
def any_body(api_v2_client, monkeypatch):
    """Every body is accepted, so that a request comes as far as the check of its login."""
    monkeypatch.setattr(type(api_v2_client.app['_apispec_parser']), 'parse', mock.AsyncMock(return_value={}))


@pytest.fixture
def own_page(api_v2_client):
    return str(api_v2_client.make_url('')).rstrip('/')


async def test_no_route_takes_a_change_from_another_page(api_v2_client, any_body, ask, log_in):
    """The answer is a refusal, or the same as without a login. A route that needs a login refuses every kind of body."""
    login, requests, answers = await log_in(), set(_changing_requests(api_v2_client.app)), {}
    is_open = {(method, BaseWorld.get_config().get(path, path)) for method, path in OPEN}
    for method, path in sorted(requests):
        for caller in (None, login):
            resp = await ask(method, path, caller, **BODIES['json'](), headers=dict(Origin=OTHER_PAGE))
            answers.setdefault((method, path), []).append(resp.status)
    others = {(method, path, kind): (await ask(method, path, login, **body(), headers=dict(Origin=OTHER_PAGE))).status
              for method, path in sorted(requests - is_open) for kind, body in BODIES.items() if kind != 'json'}

    assert len(requests) >= 59 and ('POST', PLUGIN_ROUTE) in requests
    assert {request: status for request, status in others.items() if status != HTTPStatus.FORBIDDEN} == {}
    not_refused = {request: statuses for request, statuses in answers.items() if statuses[1] != HTTPStatus.FORBIDDEN}
    assert {request: statuses for request, statuses in not_refused.items() if request not in is_open or statuses[0] != statuses[1]} == {}
    assert is_open <= set(not_refused)


@pytest.mark.parametrize('method, path, body', CHANGES, ids=[path for _, path, _ in CHANGES])
class TestWhereAChangeComesFrom:
    async def _statuses(self, ask, request, login, *headers):
        method, path, body = request
        return [(await ask(method, path, login, json=body, headers=sent)).status for sent in headers]

    async def test_own_pages_and_programs(self, ask, log_in, own_page, method, path, body):
        own_host = own_page.split('//')[1]
        good = [dict(), dict(Origin=own_page), dict(Origin='https://' + own_host.upper()), {'Sec-Fetch-Site': 'same-origin', 'Origin': 'https://caldera.example'},
                {'Sec-Fetch-Site': 'none'}, {HEADER_API_KEY: 'ADMIN123', 'Origin': OTHER_PAGE}]
        assert await self._statuses(ask, (method, path, body), await log_in(), *good) == [HTTPStatus.OK] * len(good)

    async def test_other_pages(self, ask, log_in, own_page, method, path, body):
        bad = [dict(Origin=OTHER_PAGE), dict(Origin='null'), dict(Origin=''), dict(Origin='http://[::1'), dict(Origin=own_page + '1'),
               dict(Origin=own_page + '.other.example'), {'Sec-Fetch-Site': 'same-site', 'Origin': 'http://127.0.0.1:1'},
               {'Sec-Fetch-Site': 'cross-site'}, {'Origin': OTHER_PAGE, 'X-Forwarded-Host': 'other.example'}, {'Origin': OTHER_PAGE, HEADER_API_KEY: 'wrong'}]
        assert await self._statuses(ask, (method, path, body), await log_in(Origin='null'), *bad) == [HTTPStatus.FORBIDDEN] * len(bad)

    @pytest.mark.parametrize('scheme', ['http', 'https'])
    async def test_behind_a_proxy(self, ask, log_in, method, path, body, scheme):
        """One that puts another name in Host needs no setting: the changes come from the page that the login came from."""
        behind = dict(Host='127.0.0.1:8888')
        login = await log_in(Origin=scheme + '://caldera.example', **behind)
        assert await self._statuses(ask, (method, path, body), login, dict(Origin=scheme + '://caldera.example', **behind),
                                    dict(Origin=OTHER_PAGE, **behind)) == [HTTPStatus.OK, HTTPStatus.FORBIDDEN]


async def test_a_payload_is_taken_from_own_pages_only(ask, log_in, own_page, monkeypatch):
    """The route for the files of agents takes payloads as well, and that part of it needs a login."""
    save = mock.AsyncMock(side_effect=lambda *_: web.Response())
    monkeypatch.setattr(BaseService.get_service('file_svc'), 'save_multipart_file_upload', save)
    login = await log_in()
    statuses = [(await ask('POST', '/file/upload', caller, headers=dict(Directory='payloads', Origin=origin))).status
                for caller, origin in ((login, OTHER_PAGE), (None, own_page), (login, own_page))]
    assert statuses[0] == HTTPStatus.FORBIDDEN and statuses[1] != HTTPStatus.OK and statuses[2] == HTTPStatus.OK
    assert save.await_count == 1


async def test_a_login_without_its_page_counts_for_no_route(api_v2_client, any_body, ask, log_in, monkeypatch):
    """Else its user could read everything, and learn only from a refused change that a new login is needed. The requests name
    another page, so that no change is made, whatever the login is worth."""
    with monkeypatch.context() as patch:
        patch.setattr(LoginPolicy, 'remember', SessionIdentityPolicy.remember)
        login = await log_in()
    requests = set(_all_requests(api_v2_client.app))
    answers = {request: [(await ask(*request, caller, headers=dict(Origin=OTHER_PAGE))).status for caller in (None, login)] for request in sorted(requests)}

    assert len(requests) >= 121
    assert {request: statuses for request, statuses in answers.items() if statuses[0] != statuses[1]} == {}


async def test_the_plugin_switch_works_behind_a_proxy(ask, log_in):
    """Its own rule about the page takes what the check of the login has found. No plugin has this name, so a good request gets 404."""
    behind, page = dict(Host='127.0.0.1:8888'), 'http://caldera.example'
    login = await log_in(Origin=page, **behind)
    statuses = [(await ask('PATCH', '/api/v2/plugins/unknown', login, json=dict(enabled=True), headers=dict(Origin=origin, **behind))).status
                for origin in (page, OTHER_PAGE)]
    assert statuses == [HTTPStatus.NOT_FOUND, HTTPStatus.FORBIDDEN]


async def test_the_refusal_says_what_to_do(ask, log_in):
    login = await log_in()
    for method, path, body in CHANGES:
        answer = await (await ask(method, path, login, json=body, headers=dict(Origin=OTHER_PAGE))).json()
        assert 'page of this server' in answer['error'] and '`Host`' in answer['details']['reasons'][0] and 'Log in again' in answer['details']['reasons'][1]


async def test_a_refusal_is_one_line_of_the_log(api_v2_client, any_body, ask, log_in, caplog):
    """Also with a line break in the address, and so is every other line about a request, with and without a login. The addresses
    with a name in them come from the routes of the server."""
    login, requests = await log_in(), {request for request in _all_requests(api_v2_client.app, 'a%0Ab') if 'a%0Ab' in request[1]}
    changes = {request for request in requests if request[0] not in READS}
    assert len(changes) >= 29 and len(requests - changes) >= 44
    caplog.set_level(logging.DEBUG)
    for method, path in sorted(requests):
        for caller in (login, None):
            caplog.clear()
            status = (await ask(method, path, caller, json={}, headers=dict(Origin=OTHER_PAGE))).status
            lines = [record.getMessage() for record in caplog.records]
            assert [line for line in lines if len(line.splitlines()) > 1] == [], (method, path)
            if caller and (method, path) in changes:
                assert status == HTTPStatus.FORBIDDEN and OTHER_PAGE in ''.join(lines), (method, path)


async def test_a_login_page_on_another_server_can_send_its_answer(ask, log_in):
    """Also when the browser still has a login. The new one counts from then on, for the page that it came from."""
    resp = await ask('POST', '/enter', await log_in(), data=LOGIN_FORM, headers=dict(Origin='https://login.example'))
    assert (resp.status, resp.headers['Location'], COOKIE_SESSION in resp.cookies) == (HTTPStatus.FOUND, '/', True)


async def test_a_logout_leaves_nothing_in_the_cookie(ask, log_in, own_page):
    resp = await ask('POST', '/logout', await log_in(Origin=own_page), headers=dict(Origin=own_page))
    assert resp.cookies[COOKIE_SESSION].value == ''


async def test_a_page_of_the_web_development_server_can_send_changes(ask, log_in):
    BaseService.get_service('auth_svc').ui_dev_address = 'http://localhost:3000'
    login = await log_in()
    for method, path, body in CHANGES:
        for origin, status in (('http://localhost:3000', HTTPStatus.OK), ('http://localhost:3001', HTTPStatus.FORBIDDEN)):
            resp = await ask(method, path, login, json=body, headers={'Origin': origin, 'Sec-Fetch-Site': 'same-site'})
            assert resp.status == status, (path, origin)
