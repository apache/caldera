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

import io
import pytest
import os
import re
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from app.api.v2 import security
from app.api.v2.responses import JsonHttpForbidden
from app.service.auth_svc import AuthService, HEADER_API_KEY, CONFIG_API_KEY_RED, COOKIE_SESSION
from app.utility.base_world import BaseWorld
from tests.api.v2.changes_page import NAME
from tests.wrong_kinds import make_example


@pytest.fixture
def base_world():
    cookie_path = os.path.join('data', 'cookie_storage')
    BaseWorld.clear_config()
    if os.path.exists(cookie_path):
        os.remove(cookie_path)

    BaseWorld.apply_config(
        name='main',
        config={
            CONFIG_API_KEY_RED: 'abc123',
            'crypt_salt': 'REPLACE_WITH_RANDOM_VALUE',
            'encryption_key': 'ADMIN123',
            'users': {
                'red': {'reduser': 'redpass'},
                'blue': {'blueuser': 'bluepass'}
            }
        },
        apply_hash=True
    )

    yield BaseWorld
    BaseWorld.clear_config()
    if os.path.exists(cookie_path):
        os.remove(cookie_path)


@pytest.fixture
def simple_webapp(event_loop, base_world):
    async def index(request):
        return web.Response(status=200, text='hello!')

    @security.authentication_exempt
    async def public(request):
        return web.Response(status=200, text='public')

    async def private(request):
        return web.Response(status=200, text='private')

    @security.authentication_exempt
    async def login(request):
        await auth_svc.login_user(request)  # Note: auth_svc defined in context function

    app = web.Application()
    app.router.add_get('/', index)
    app.router.add_post('/login', login)
    app.router.add_get('/public', public)
    app.router.add_get('/private', private)

    auth_svc = AuthService()

    event_loop.run_until_complete(
        auth_svc.apply(
            app=app,
            users=base_world.get_config('users')
        )
    )
    event_loop.run_until_complete(auth_svc.set_login_handlers(auth_svc.get_services()))

    # The authentication_required middleware needs to run after the session middleware.
    # AuthService.apply(...) adds session middleware to the app, so we can append the
    # the auth middleware after. Not doing this will cause a 500 in regards to the
    # session middleware not being set up correctly.
    app.middlewares.append(security.authentication_required_middleware_factory(auth_svc))

    return app


def test_function_is_authentication_exempt():
    def fake_handler(request):
        return None

    assert security.is_handler_authentication_exempt(fake_handler) is False
    assert security.is_handler_authentication_exempt(security.authentication_exempt(fake_handler)) is True


def test_unbound_method_is_authentication_exempt():
    class Api:
        @security.authentication_exempt
        def handler(self, request):
            return None

    api = Api()
    assert security.is_handler_authentication_exempt(api.handler)


def test_bound_method_is_authentication_exempt():
    class Api:
        def handler(self, request):
            return None

    api = Api()
    assert security.is_handler_authentication_exempt(api.handler) is False
    assert security.is_handler_authentication_exempt(security.authentication_exempt(api.handler)) is True


async def test_authentication_required_middleware_authenticated_endpoint_returns_401(simple_webapp, aiohttp_client):
    client = await aiohttp_client(simple_webapp)
    resp = await client.get('/private')
    assert resp.status == 401


async def test_authentication_required_middleware_exempt_endpoint(simple_webapp, aiohttp_client):
    client = await aiohttp_client(simple_webapp)
    resp = await client.get('/public')
    assert resp.status == 200


async def test_authentication_required_middleware_authenticated_endpoint_accepts_valid_api_key(simple_webapp, aiohttp_client):
    client = await aiohttp_client(simple_webapp)
    resp = await client.get('/private', headers={HEADER_API_KEY: 'abc123'})
    assert resp.status == 200


async def test_authentication_required_middleware_authenticated_endpoint_rejects_invalid_api_key(simple_webapp, aiohttp_client):
    client = await aiohttp_client(simple_webapp)
    resp = await client.get('/private', headers={HEADER_API_KEY: 'THIS WONT WORK'})
    assert resp.status == 401


async def test_authentication_required_middleware_authenticated_endpoint_accepts_session_cookie(simple_webapp, aiohttp_client):
    client = await aiohttp_client(simple_webapp)

    login_response = await client.post(
        '/login',
        data={'username': 'reduser', 'password': 'redpass'},
        allow_redirects=False  # I just didn't like that it followed the redirect for / and wanted the test to perform it manually.
    )

    assert login_response.status == 302
    assert COOKIE_SESSION in login_response.cookies

    # Internally the test client keeps track of the session and will forward any relavent cookies.
    index_response = await client.get('/private')
    assert index_response.status == 200


async def test_authentication_exempt_bound_method_returns_200(base_world, aiohttp_client):
    class Api:
        async def public(self, request):
            return web.Response(status=200, text='hello!')

    api = Api()
    app = web.Application()
    app.router.add_get('/public', security.authentication_exempt(api.public))

    auth_svc = AuthService()
    await auth_svc.apply(
        app=app,
        users=base_world.get_config('users')
    )

    app.middlewares.append(security.authentication_required_middleware_factory(auth_svc))

    client = await aiohttp_client(app)
    resp = await client.get('/public')
    assert resp.status == 200


@pytest.mark.parametrize('same_site, headers', [
    (True, {'Origin': 'http://caldera:8888'}),
    (True, {'Origin': 'https://CALDERA:8888'}),
    (True, {HEADER_API_KEY: 'abc123'}),
    (False, {}),
    (False, {'Origin': 'null'}),
    (False, {'Origin': ''}),
    (False, {'Origin': 'http://caldera:8889'}),
    (False, {'Origin': 'http://caldera:8888.example.org'}),
    (False, {'Origin': 'http://[::1'}),
    (False, {'Origin': 'http://caldera:8888]'}),
    (False, {'Origin': 'http://[caldera:8888]', HEADER_API_KEY: 'abc123'}),
    (False, {'Origin': 'http://example.org', HEADER_API_KEY: 'abc123'}),
    (False, {'Origin': 'http://caldera:8888', 'Content-Type': 'text/plain'})
])
def test_require_same_site(same_site, headers):
    request = make_mocked_request('POST', '/', headers={'Host': 'caldera:8888', 'Content-Type': 'application/json', **headers})
    if same_site:
        security.require_same_site(request)
    else:
        with pytest.raises(JsonHttpForbidden):
            security.require_same_site(request)


async def test_every_address_needs_a_login(server):
    """Also one that comes later. The body is right, so nothing refuses the request before the login is checked."""
    v2, = [resource.get_info()['app'] for resource in server.client.app.router.resources() if resource.canonical == '/api/v2']
    routes = {(route.method, route.resource.canonical): getattr(route.handler, '__schemas__', []) for route in v2.router.routes()
              if route.method != 'HEAD'}
    assert len(routes) >= 92
    not_refused = {}
    for (method, path), schemas in routes.items():
        body, content = {s['location']: s['schema'] for s in schemas}, {}
        for headers in ({}, {HEADER_API_KEY: 'wrong'}, {'Cookie': '%s=made-up' % COOKIE_SESSION}):
            if 'json' in body:
                content = dict(json=make_example(body['json']))
            elif 'form' in body:
                content = dict(data={name: io.BytesIO() for name in body['form'].fields})
            async with server.client.request(method.replace('*', 'GET'), re.sub(r'{\w+}', NAME, path), headers=headers, **content) as response:
                if response.status != 401:
                    not_refused[method, path] = response.status
    assert not_refused == {}
