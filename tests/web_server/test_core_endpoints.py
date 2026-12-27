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

import os
from http import HTTPStatus
from pathlib import Path

import pytest
import yaml
from aiohttp import web

from app.api.rest_api import RestApi
from app.service.app_svc import AppService
from app.service.auth_svc import AuthService
from app.service.data_svc import DataService
from app.service.interfaces.i_login_handler import LoginHandlerInterface
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld


@pytest.fixture
async def aiohttp_client(aiohttp_client):

    async def initialize():
        with open(Path(__file__).parents[2] / 'conf' / 'default.yml', 'r') as fle:
            BaseWorld.apply_config('main', yaml.safe_load(fle), apply_hash=True)
        with open(Path(__file__).parents[2] / 'conf' / 'payloads.yml', 'r') as fle:
            BaseWorld.apply_config('payloads', yaml.safe_load(fle))
        with open(Path(__file__).parents[2] / 'conf' / 'agents.yml', 'r') as fle:
            BaseWorld.apply_config('agents', yaml.safe_load(fle))

        app_svc = AppService(web.Application())
        _ = DataService()
        auth_svc = AuthService()
        services = app_svc.get_services()
        os.chdir(str(Path(__file__).parents[2]))

        await app_svc.load_plugins(['sandcat', 'ssl'])
        _ = await RestApi(services).enable()
        await auth_svc.apply(app_svc.application, auth_svc.get_config('users'))
        await auth_svc.set_login_handlers(services)
        return app_svc.application

    app = await initialize()
    yield await aiohttp_client(app)


async def test_home(aiohttp_client):
    if not (len(os.listdir("plugins/magma/dist/assets")) > 0):
        pytest.xfail("Magma plugin not present, expecting failure")
    resp = await aiohttp_client.get('/')
    assert resp.status == HTTPStatus.OK
    assert resp.content_type == 'text/html'


async def test_login(aiohttp_client):
    resp = await aiohttp_client.post('/enter', allow_redirects=False, data=dict(username='admin', password='admin'))
    assert resp.status == HTTPStatus.FOUND
    assert resp.headers.get('Location') == '/'
    assert 'API_SESSION' in resp.cookies


async def test_custom_rejecting_login_handler(aiohttp_client):
    class RejectAllLoginHandler(LoginHandlerInterface):
        def __init__(self, services):
            super().__init__(services, 'Reject All Login Handler')

        async def handle_login(self, request, **kwargs):
            # Always reject login and return 401
            raise web.HTTPUnauthorized(text='Automatic rejection')

        async def handle_login_redirect(self, request, **kwargs):
            # Always reject and return 401
            raise web.HTTPUnauthorized(text='Automatic rejection')

    login_handler = RejectAllLoginHandler(BaseService.get_services())
    await BaseService.get_service('auth_svc').set_login_handlers(
        BaseService.get_services(),
        login_handler
    )

    resp = await aiohttp_client.post('/enter', allow_redirects=False, data=dict(username='admin', password='admin'))
    assert resp.status == HTTPStatus.UNAUTHORIZED
    assert await resp.text() == 'Automatic rejection'


async def test_custom_accepting_login_handler(aiohttp_client):
    class AcceptAllLoginHandler(LoginHandlerInterface):
        def __init__(self, services):
            super().__init__(services, 'Accept All Login Handler')

        async def handle_login(self, request, **kwargs):
            # Always accept login
            data = await request.post()
            username = data.get('username', 'default username')
            auth_svc = self.services.get('auth_svc')
            if not auth_svc:
                raise Exception('Auth service not available.')
            await auth_svc.handle_successful_login(request, username)

        async def handle_login_redirect(self, request, **kwargs):
            await self.handle_login(request, **kwargs)

    login_handler = AcceptAllLoginHandler(BaseService.get_services())
    await BaseService.get_service('auth_svc').set_login_handlers(
        BaseService.get_services(),
        login_handler
    )
    resp = await aiohttp_client.post('/enter', allow_redirects=False, data=dict(username='invalid', password='invalid'))
    assert resp.status == HTTPStatus.FOUND
    assert resp.headers.get('Location') == '/'
    assert 'API_SESSION' in resp.cookies
