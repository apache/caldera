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

"""A plugin guards its routes with check_authorization. Such a route runs only for a valid API key or a signed-in user.

For anybody else the login handler decides what the answer is, also one that an administrator has written: what it raises is the
response, and if it returns from the login redirect, the request is refused. The routes come from the running app, so those of core
that have the same guard are asked too.
"""

import re
from http import HTTPStatus

import pytest
from aiohttp import web

from app.service.auth_svc import COOKIE_SESSION, check_authorization
from app.service.interfaces.i_login_handler import LoginHandlerInterface
from app.utility.base_service import BaseService

KEYS = dict(red={'KEY': 'ADMIN123'}, blue={'KEY': 'BLUEADMIN123'})
USERS = dict(red='admin', blue='blue')
PASSWORD = 'admin'  # of both
LOGIN_PAGE = '<html><body>Sign in</body></html>'
GUARD_CODE = check_authorization(lambda self, request: None).__code__
REFUSED_STATUSES = (HTTPStatus.FOUND, HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN)
REFUSED_CALLERS = {
    'logged-out': dict(),
    'wrong-api-key': dict(headers={'KEY': 'not-the-key'}),
    'empty-api-key': dict(headers={'KEY': ''}),
    'made-up-session': dict(cookies={COOKIE_SESSION: 'not-a-session'}),
}
# The routes of the plugin: pages, every method at one address, and addresses of its own beside those of core.
ROUTES = [('GET', '/plugin/demo/things'), ('POST', '/plugin/demo/things'), ('*', '/plugin/demo/thing/{name}'),
          ('POST', '/api/demo'), ('GET', '/api/demo/things')]


class Pages:
    def __init__(self, services):
        self.auth_svc = services.get('auth_svc')
        self.ran = []

    @check_authorization
    async def answer(self, request):
        self.ran.append(request.path)
        return web.json_response([access.name for access in await self.auth_svc.get_permissions(request)])


class OwnLoginHandler(LoginHandlerInterface):
    """Raises or returns, as the login redirect, what the function `make` gives."""

    def __init__(self, services, make):
        super().__init__(services, 'Own Login Handler')
        self.make = make

    async def handle_login(self, request, **kwargs):
        raise web.HTTPUnauthorized(text='login refused')

    async def handle_login_redirect(self, request, **kwargs):
        answer = self.make()
        if isinstance(answer, Exception):
            raise answer
        return answer


def _login_page():
    return web.Response(text=LOGIN_PAGE, content_type='text/html')


@pytest.fixture
async def pages(api_v2_client):
    """The plugin is on."""
    services, app = BaseService.get_services(), web.Application()
    pages = Pages(services)
    for method, path in ROUTES:
        app.router.add_route(method, path, pages.answer)
    await services['app_svc'].plugin_routes.swap('demo', app)
    return pages


async def _use_login_handler(make):
    services = BaseService.get_services()
    await services['auth_svc'].set_login_handlers(services, OwnLoginHandler(services, make))


async def _request(client, method, path, **kwargs):
    client.session.cookie_jar.clear()
    async with client.request(method, path, allow_redirects=False, **kwargs) as resp:
        await resp.read()
    client.session.cookie_jar.clear()
    return resp


async def _session_of(client, username, password=PASSWORD):
    login = await _request(client, 'POST', '/enter', data=dict(username=username, password=password))
    return {name: morsel.value for name, morsel in login.cookies.items()}


def _guarded_requests(app, any_method=('GET', 'POST', 'PUT', 'DELETE')):
    """Method and path of every route whose handler is guarded by check_authorization."""
    found = set()
    for route in app.router.routes():
        if getattr(route.handler, '__code__', None) is GUARD_CODE:
            path = re.sub(r'\{[^}]*\}', 'agents', route.resource.canonical)
            found.update((method, path) for method in (any_method if route.method == '*' else [route.method]))
    assert len({path for _, path in found}) >= len({path for _, path in ROUTES})
    return sorted(found)


@pytest.mark.parametrize('make', [_login_page, lambda: None], ids=['page', 'none'])
async def test_a_returned_login_redirect_leaves_the_request_refused(api_v2_client, pages, make):
    await _use_login_handler(make)

    for method, path in _guarded_requests(api_v2_client.app):
        resp = await _request(api_v2_client, method, path, json=dict(index='agents'))
        assert resp.status == HTTPStatus.UNAUTHORIZED, f'{method} {path}'
        assert LOGIN_PAGE not in await resp.text()

    assert pages.ran == []


@pytest.mark.parametrize('make, status, address', [
    (lambda: web.HTTPUnauthorized(text=LOGIN_PAGE), HTTPStatus.UNAUTHORIZED, None),
    (lambda: web.HTTPForbidden(text=LOGIN_PAGE), HTTPStatus.FORBIDDEN, None),
    (lambda: web.HTTPOk(text=LOGIN_PAGE), HTTPStatus.OK, None),
    (lambda: web.HTTPFound('https://login.example', text=LOGIN_PAGE), HTTPStatus.FOUND, 'https://login.example'),
], ids=['unauthorized', 'forbidden', 'page', 'redirect'])
async def test_what_a_login_handler_raises_is_the_answer(api_v2_client, pages, make, status, address):
    await _use_login_handler(make)

    for method, path in _guarded_requests(api_v2_client.app):
        resp = await _request(api_v2_client, method, path, json=dict(index='agents'))
        assert (resp.status, resp.headers.get('Location'), await resp.text()) == (status, address, LOGIN_PAGE), f'{method} {path}'

    assert pages.ran == []


@pytest.mark.parametrize('broken_handler', [False, True], ids=['default-handler', 'broken-handler'])
@pytest.mark.parametrize('caller', REFUSED_CALLERS.values(), ids=REFUSED_CALLERS)
async def test_a_caller_without_login_gets_to_the_login_page(api_v2_client, pages, caller, broken_handler):
    """Also when the login handler fails: the default one takes its place."""
    if broken_handler:
        await _use_login_handler(lambda: RuntimeError('broken'))

    for method, path in _guarded_requests(api_v2_client.app):
        resp = await _request(api_v2_client, method, path, json=dict(index='agents'), **caller)
        assert (resp.status, resp.headers.get('Location')) == (HTTPStatus.FOUND, '/login'), f'{method} {path}'

    assert pages.ran == []


async def test_a_wrong_password_gives_no_access(api_v2_client, pages):
    cookies = await _session_of(api_v2_client, USERS['red'], 'not-the-password')

    for method, path in _guarded_requests(api_v2_client.app):
        resp = await _request(api_v2_client, method, path, json=dict(index='agents'), cookies=cookies)
        assert (resp.status, resp.headers.get('Location')) == (HTTPStatus.FOUND, '/login'), f'{method} {path}'

    assert pages.ran == []


@pytest.mark.parametrize('own_handler', [False, True], ids=['default-handler', 'returning-handler'])
@pytest.mark.parametrize('with_key', [True, False], ids=['key', 'session'])
@pytest.mark.parametrize('team', KEYS)
async def test_a_caller_with_login_gets_the_answer(api_v2_client, pages, team, with_key, own_handler):
    caller = dict(headers=KEYS[team]) if with_key else dict(cookies=await _session_of(api_v2_client, USERS[team]))
    if own_handler:
        await _use_login_handler(_login_page)

    for method, path in _guarded_requests(api_v2_client.app, any_method=['POST']):
        resp = await _request(api_v2_client, method, path, json=dict(index='agents'), **caller)
        assert resp.status not in REFUSED_STATUSES, f'{method} {path}'
        if path in pages.ran:
            assert (resp.status, await resp.json()) == (HTTPStatus.OK, [team.upper(), 'APP'])

    assert len(pages.ran) == len(ROUTES)
