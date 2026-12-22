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

"""The endpoints guarded by check_authorization (/api/rest, /api/{index}, the campaign and advanced pages) and the
payload upload need a valid API key or a signed-in session. Without one, the login handler's login redirect is
the response; a login handler that returns from the redirect instead of raising leaves the request refused."""

import os
import re
from http import HTTPStatus
from unittest import mock

import pytest
from aiohttp import FormData, web

from app.service.auth_svc import COOKIE_SESSION, check_authorization
from app.service.interfaces.i_login_handler import LoginHandlerInterface
from app.utility.base_service import BaseService

RED_KEY = {'KEY': 'ADMIN123'}
BLUE_KEY = {'KEY': 'BLUEADMIN123'}
LOGIN_PAGE = '<html><body>Sign in</body></html>'
UPLOAD_NAME = 'legacy-endpoint-login-test-upload.bin'
GUARDED_REQUESTS = [
    ('POST', '/api/rest', dict(json=dict(index='agents'))),
    ('GET', '/api/agents', dict()),
    ('GET', '/advanced/sources', dict()),
    ('GET', '/campaign/agents', dict()),
]
GUARD_CODE = check_authorization(lambda self, request: None).__code__
REFUSED_STATUSES = (HTTPStatus.FOUND, HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN)
REFUSED_CALLERS = {
    'logged-out': dict(),
    'wrong-api-key': dict(headers={'KEY': 'not-the-key'}),
    'empty-api-key': dict(headers={'KEY': ''}),
    'made-up-session': dict(cookies={COOKIE_SESSION: 'not-a-session'}),
}


class ReturningLoginHandler(LoginHandlerInterface):
    """A custom login handler whose login redirect returns a value (a page, or None) instead of raising."""

    def __init__(self, services, redirect_result):
        super().__init__(services, 'Returning Login Handler')
        self.redirect_result = redirect_result

    async def handle_login(self, request, **kwargs):
        raise web.HTTPUnauthorized(text='login refused')

    async def handle_login_redirect(self, request, **kwargs):
        return self.redirect_result


def _login_page():
    return web.Response(text=LOGIN_PAGE, content_type='text/html')


async def _use_login_handler(redirect_result):
    services = BaseService.get_services()
    await BaseService.get_service('auth_svc').set_login_handlers(services, ReturningLoginHandler(services,
                                                                                                 redirect_result))


async def _request(client, method, path, **kwargs):
    client.session.cookie_jar.clear()
    resp = await client.request(method, path, allow_redirects=False, **kwargs)
    client.session.cookie_jar.clear()
    return resp


@pytest.fixture
def get_permissions_spy(api_v2_client):
    """Every guarded handler reads the caller's permissions first, so an un-awaited spy means it never ran."""
    auth_svc = BaseService.get_service('auth_svc')
    with mock.patch.object(auth_svc, 'get_permissions', wraps=auth_svc.get_permissions) as spy:
        yield spy


@pytest.mark.parametrize('redirect_result', [_login_page(), None], ids=['page', 'none'])
@pytest.mark.parametrize('method, path, kwargs', GUARDED_REQUESTS, ids=[r[1] for r in GUARDED_REQUESTS])
async def test_returned_login_redirect_refuses_request(api_v2_client, get_permissions_spy, redirect_result,
                                                       method, path, kwargs):
    await _use_login_handler(redirect_result)

    resp = await _request(api_v2_client, method, path, **kwargs)

    assert resp.status == HTTPStatus.UNAUTHORIZED
    assert LOGIN_PAGE not in await resp.text()
    get_permissions_spy.assert_not_awaited()


async def test_returned_login_redirect_refuses_payload_upload(api_v2_client):
    await _use_login_handler(_login_page())
    target = os.path.join('data', 'payloads', UPLOAD_NAME)
    data = FormData()
    data.add_field('data', b'payload bytes', filename=UPLOAD_NAME)
    try:
        resp = await _request(api_v2_client, 'POST', '/file/upload', data=data,
                              headers={'Directory': 'data/payloads/'})

        assert resp.status == HTTPStatus.UNAUTHORIZED
        assert not os.path.exists(target)
    finally:
        if os.path.exists(target):
            os.remove(target)


@pytest.mark.parametrize('method, path, kwargs', GUARDED_REQUESTS, ids=[r[1] for r in GUARDED_REQUESTS])
async def test_default_login_handler_redirects_to_login(api_v2_client, get_permissions_spy, method, path, kwargs):
    resp = await _request(api_v2_client, method, path, **kwargs)

    assert resp.status == HTTPStatus.FOUND
    assert resp.headers.get('Location') == '/login'
    get_permissions_spy.assert_not_awaited()


@pytest.mark.parametrize('custom_handler', [False, True], ids=['default-handler', 'returning-handler'])
async def test_api_key_request_passes(api_v2_client, get_permissions_spy, custom_handler):
    if custom_handler:
        await _use_login_handler(_login_page())

    resp = await _request(api_v2_client, 'POST', '/api/rest', json=dict(index='agents'), headers=RED_KEY)

    assert resp.status == HTTPStatus.OK
    get_permissions_spy.assert_awaited()


@pytest.mark.parametrize('custom_handler', [False, True], ids=['default-handler', 'returning-handler'])
async def test_signed_in_request_passes(api_v2_client, get_permissions_spy, custom_handler):
    login = await _request(api_v2_client, 'POST', '/enter', data=dict(username='admin', password='admin'))
    assert login.status == HTTPStatus.FOUND
    cookies = {name: morsel.value for name, morsel in login.cookies.items()}
    assert cookies
    if custom_handler:
        await _use_login_handler(_login_page())

    resp = await _request(api_v2_client, 'GET', '/api/agents', cookies=cookies)

    assert resp.status == HTTPStatus.OK
    get_permissions_spy.assert_awaited()


def _guarded_requests(app, any_method):
    """Method and path of every route whose handler is guarded by check_authorization, found in the running app."""
    for route in app.router.routes():
        if getattr(route.handler, '__code__', None) is GUARD_CODE:
            path = re.sub(r'\{[^}]*\}', 'agents', route.resource.canonical)
            for method in any_method if route.method == '*' else [route.method]:
                yield method, path


async def _session_of(client, username, password):
    login = await _request(client, 'POST', '/enter', data=dict(username=username, password=password))
    return {name: morsel.value for name, morsel in login.cookies.items()}


@pytest.mark.parametrize('caller', REFUSED_CALLERS.values(), ids=REFUSED_CALLERS)
async def test_every_guarded_route_refuses_a_caller_without_login(api_v2_client, get_permissions_spy, caller):
    requests = set(_guarded_requests(api_v2_client.app, any_method=['GET', 'POST', 'PUT', 'DELETE']))
    assert requests >= {(method, path) for method, path, _ in GUARDED_REQUESTS}

    for method, path in sorted(requests):
        resp = await _request(api_v2_client, method, path, json=dict(index='agents'), **caller)
        assert (resp.status, resp.headers.get('Location')) == (HTTPStatus.FOUND, '/login'), f'{method} {path}'

    get_permissions_spy.assert_not_awaited()


async def test_wrong_password_gives_no_access_to_guarded_routes(api_v2_client):
    cookies = await _session_of(api_v2_client, 'admin', 'not-the-password')

    for method, path in set(_guarded_requests(api_v2_client.app, any_method=['POST'])):
        resp = await _request(api_v2_client, method, path, json=dict(index='agents'), cookies=cookies)
        assert (resp.status, resp.headers.get('Location')) == (HTTPStatus.FOUND, '/login'), f'{method} {path}'


@pytest.mark.parametrize('login', [RED_KEY, BLUE_KEY, 'admin', 'blue'], ids=['red-key', 'blue-key', 'red', 'blue'])
async def test_every_guarded_route_runs_for_a_caller_with_login(api_v2_client, login):
    caller = dict(headers=login) if isinstance(login, dict) else \
        dict(cookies=await _session_of(api_v2_client, login, 'admin'))

    for method, path in set(_guarded_requests(api_v2_client.app, any_method=['POST'])):
        resp = await _request(api_v2_client, method, path, json=dict(index='agents'), **caller)
        assert resp.status not in REFUSED_STATUSES, f'{method} {path}'
