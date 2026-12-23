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

import copy
import os
from http import HTTPStatus
from unittest import mock

import pytest
from aiohttp import web
from aiohttp_security import remember

from app.api.v2 import security
from app.service.auth_svc import AuthService, COOKIE_SESSION
from app.service.interfaces.i_login_handler import LoginHandlerInterface
from app.utility.base_world import BaseWorld

COOKIE_PATH = os.path.join('data', 'cookie_storage')
VALID_LOGIN = dict(username='reduser', password='redpass')


class FailingLoginHandler(LoginHandlerInterface):
    """A custom login handler that fails with an unexpected error, optionally after storing an identity."""

    def __init__(self, services, stored_identity=None):
        super().__init__(services, 'Failing Login Handler')
        self.stored_identity = stored_identity

    async def handle_login(self, request, **kwargs):
        if self.stored_identity:
            await remember(request, web.Response(), self.stored_identity)
        raise RuntimeError('login backend unavailable')

    async def handle_login_redirect(self, request, **kwargs):
        raise RuntimeError('login backend unavailable')


class RefusingLoginHandler(LoginHandlerInterface):
    """A custom login handler that refuses every login with an HTTP exception."""

    def __init__(self, services):
        super().__init__(services, 'Refusing Login Handler')

    async def handle_login(self, request, **kwargs):
        raise web.HTTPUnauthorized(text='refused by custom handler')

    async def handle_login_redirect(self, request, **kwargs):
        raise web.HTTPUnauthorized(text='refused by custom handler')


@pytest.fixture
def base_world():
    saved_config = copy.deepcopy(BaseWorld._app_configuration)
    BaseWorld.clear_config()
    if os.path.exists(COOKIE_PATH):
        os.remove(COOKIE_PATH)
    BaseWorld.apply_config(
        name='main',
        config={
            'crypt_salt': 'REPLACE_WITH_RANDOM_VALUE',
            'encryption_key': 'ADMIN123',
            'users': {'red': {'reduser': 'redpass'}}
        },
        apply_hash=True
    )
    yield BaseWorld
    BaseWorld._app_configuration.clear()
    BaseWorld._app_configuration.update(saved_config)
    if os.path.exists(COOKIE_PATH):
        os.remove(COOKIE_PATH)


@pytest.fixture
async def auth_svc(base_world):
    return AuthService()


@pytest.fixture
async def login_client(auth_svc, base_world, aiohttp_client):
    """A web app with a login endpoint and an endpoint that needs a signed-in session."""

    @security.authentication_exempt
    async def enter(request):
        return await auth_svc.login_user(request)

    async def private(request):
        return web.Response(text='private')

    app = web.Application()
    app.router.add_post('/enter', enter)
    app.router.add_get('/private', private)
    await auth_svc.apply(app, base_world.get_config('users'))
    app.middlewares.append(security.authentication_required_middleware_factory(auth_svc))

    async def client_with_handler(custom_handler=None):
        await auth_svc.set_login_handlers(auth_svc.get_services(), custom_handler)
        return await aiohttp_client(app)

    return client_with_handler


async def test_failing_custom_handler_refuses_login(auth_svc, login_client):
    client = await login_client(FailingLoginHandler(auth_svc.get_services()))
    default_handler = auth_svc.default_login_handler
    with mock.patch.object(default_handler, 'handle_login', wraps=default_handler.handle_login) as default_login:
        resp = await client.post('/enter', allow_redirects=False, data=VALID_LOGIN)

    assert resp.status == HTTPStatus.SERVICE_UNAVAILABLE
    assert COOKIE_SESSION not in resp.cookies
    default_login.assert_not_called()
    resp = await client.get('/private')
    assert resp.status == HTTPStatus.UNAUTHORIZED


async def test_failing_custom_handler_does_not_keep_stored_identity(auth_svc, login_client):
    client = await login_client(FailingLoginHandler(auth_svc.get_services(), stored_identity='reduser'))
    resp = await client.post('/enter', allow_redirects=False, data=VALID_LOGIN)

    assert resp.status == HTTPStatus.SERVICE_UNAVAILABLE
    resp = await client.get('/private')
    assert resp.status == HTTPStatus.UNAUTHORIZED


async def test_custom_handler_http_exception_passes_through(auth_svc, login_client):
    client = await login_client(RefusingLoginHandler(auth_svc.get_services()))
    default_handler = auth_svc.default_login_handler
    with mock.patch.object(default_handler, 'handle_login', wraps=default_handler.handle_login) as default_login:
        resp = await client.post('/enter', allow_redirects=False, data=VALID_LOGIN)

    assert resp.status == HTTPStatus.UNAUTHORIZED
    assert await resp.text() == 'refused by custom handler'
    default_login.assert_not_called()


async def test_default_handler_login(login_client):
    client = await login_client()
    resp = await client.post('/enter', allow_redirects=False, data=VALID_LOGIN)

    assert resp.status == HTTPStatus.FOUND
    assert resp.headers.get('Location') == '/'
    assert COOKIE_SESSION in resp.cookies
    resp = await client.get('/private')
    assert resp.status == HTTPStatus.OK


async def test_default_handler_wrong_password(login_client, caplog):
    client = await login_client()
    with caplog.at_level('INFO'):
        resp = await client.post('/enter', allow_redirects=False, data=dict(username='reduser', password='wrong'))

    assert resp.status == HTTPStatus.FOUND
    assert "Failed login attempt for 'reduser' from 127.0.0.1" in caplog.messages
    resp = await client.get('/private')
    assert resp.status == HTTPStatus.UNAUTHORIZED


async def test_default_handler_error_is_raised(auth_svc, login_client):
    client = await login_client()
    with mock.patch.object(auth_svc.default_login_handler, 'handle_login', side_effect=RuntimeError('boom')):
        resp = await client.post('/enter', allow_redirects=False, data=VALID_LOGIN)

    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR
    resp = await client.get('/private')
    assert resp.status == HTTPStatus.UNAUTHORIZED


async def test_failing_custom_handler_redirect_falls_back_to_login_page(auth_svc, base_world):
    await auth_svc.set_login_handlers(auth_svc.get_services(), FailingLoginHandler(auth_svc.get_services()))

    with pytest.raises(web.HTTPFound) as redirect:
        await auth_svc.login_redirect(mock.Mock(), use_template=False)
    assert redirect.value.location == '/login'
